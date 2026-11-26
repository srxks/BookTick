"""The JSON API the website calls (frontend/: React + Vite, on Vercel), under /v1.

It goes through the same functions as the Gradio page (handlers.py, access.py, views.py), so the
rules (whose watchers you see, limits, ntfy keys, duplicates, release warnings) and the wording
are the same in both. A result that explains itself comes as `message`: a small HTML snippet the
server writes and escapes (views.callout), with its `tone` (ok, info, warn, err or hot).
Everything else is plain JSON, ready to show: the backend decides the words, the website lays
them out.

Who's asking: the browser's own random key (32 hex characters) in the X-BookTick-Key header,
kept in the browser's storage as on the page. Only a hash of it is ever stored (access.py). The
admin key, once unlocked, comes in X-BookTick-Admin. Saved bot tokens, webhooks and ntfy keys
never come back: the edit form shows "(saved)" in their place, as on the page.

Calls come straight from people's browsers, so their own internet address is what the
per-network limits see. Cross-site checks (CORS) are answered by Gradio's own layer before any
route runs: on the Space it lets any site's page call, as it already did for the alert buttons'
routes; on a laptop, pages on localhost. So what keeps someone's watchers theirs is their key,
which only the website's own page can read from that browser, never the site a call comes from.
Gradio already answers /api/{name} on this server, hence /v1.
"""
import json
import re
import time
import traceback
from datetime import datetime

from fastapi import APIRouter, Body, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from . import access, district, engine, feedback, handlers, release, seatmap, tracker, traffic, views
from .config import ADMIN_KEY, MAX_ALERTS, SEATS_MIN_CHOICES, SEATS_MIN_DEFAULT, SEATS_MIN_MAX, TIME_SLOTS
from .core import (ago, date_is_past, fmt_clock, formats_label, logs_for, now_ist, plural, seats_min, seats_min_label,
                   shorten, state, task_cinemas, task_dates, task_dates_label, tasks_lock, to_int, today_ist)
from .guide import GUIDE_HTML
from .names import name_for
from .rows import summary as rows_summary

# --- Answers ---------------------------------------------------------------------------
class Route(APIRoute):
    """Every answer is JSON, errors included, and an error never shows a traceback."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def route(request):
            try:
                response = await handler(request)
            except RequestValidationError:
                response = fail(400, "That request wasn't understood.")
            except Exception:
                traceback.print_exc()
                response = fail(500, "Something went wrong on BookTick's side. Try again in a moment.")
            return response
        return route


router = APIRouter(prefix="/v1", route_class=Route)


def fail(status, message):
    return JSONResponse({"error": message}, status_code=status)


def who(request):
    """The caller's session, as the page's: {"owner": hash of their key or None, "admin": bool}."""
    return access.session_from_identity(json.dumps({"key": request.headers.get("x-booktick-key", ""),
                                                    "admin": request.headers.get("x-booktick-admin", "")}))


NO_KEY = "This browser's BookTick key is missing. Reload the page."
TONE = re.compile(r'class="bt-callout (\w+)"')


def message(html):
    """{"tone", "message"} for a result written as callouts: the first one's tone is the result's."""
    found = TONE.search(html or "")
    return {"tone": found.group(1) if found else "info", "message": html or ""}


def link(url):
    """A plain web link, or None (only those go into the website's links)."""
    url = str(url or "").strip()
    return url if re.match(r"^https?://", url, re.I) else None


# --- The form, as JSON ----------------------------------------------------------------
def form_args(body):
    """The website's form as the handlers read the Gradio page's fields."""
    body = body if isinstance(body, dict) else {}
    ntfy, telegram = body.get("ntfy") or {}, body.get("telegram") or {}
    return dict(
        user_name=str(body.get("name") or ""),
        cinema_value=json.dumps([str(c) for c in body.get("cinemas") or []]),
        cin_url=str(body.get("cinemaLink") or ""),
        movie_names=json.dumps([str(m) for m in body.get("movies") or []]),
        formats=json.dumps([str(f) for f in body.get("formats") or []]),
        slots=[str(s) for s in body.get("slots") or []],
        date_val=str(body.get("dates") or ""),
        max_alerts_val=body.get("maxAlerts"),
        seats_min_val=body.get("seatsMin"),
        ntfy_top=str(ntfy.get("topic") or ""),
        ntfy_tok=str(ntfy.get("key") or ""),
        tg_tok=str(telegram.get("token") or ""),
        tg_chat=str(telegram.get("chat") or ""),
        disc_url=str(body.get("discord") or ""),
        rows_val=str(body.get("rows") or ""),
    )


def form_json(values, task):
    """A watcher's settings as the website's form holds them (from handlers.watcher_form_values)."""
    return {
        "city": values["city"], "cinemas": json.loads(values["cinema_value"]), "cinemaLink": "",
        "movies": json.loads(values["movie_value"]), "formats": json.loads(values["formats_value"]),
        "slots": values["slots"], "dates": values["date"], "maxAlerts": values["max_alerts"],
        "seatsMin": values["seats_min"], "name": values["name"],
        "ntfy": {"topic": values["ntfy"], "key": values["ntfy_token"]},
        "telegram": {"token": values["tg_token"], "chat": values["tg_chat"]},
        "discord": values["discord"], "rows": values["rows"],
        "cinemaNames": {c["url"]: engine.cinema_label(c) for c in task_cinemas(task)},
    }


@router.get("/form")
def form_choices():
    """What the form offers: show times, the alert count, seats released choices, the defaults."""
    return {"slots": [{"key": key, "label": label} for key, label, _, _ in TIME_SLOTS],
            "maxAlerts": MAX_ALERTS, "seatsMinMax": SEATS_MIN_MAX, "seatsMinDefault": SEATS_MIN_DEFAULT,
            "today": today_ist()}


# --- Who you are, and how BookTick is doing ----------------------------------------------
@router.get("/me")
def me(request: Request):
    session = who(request)
    if not session["owner"]:
        return fail(401, NO_KEY)
    if not session["admin"]:  # the admin's own visits aren't traffic
        traffic.visit(session["owner"], request.headers.get("user-agent", ""))
        traffic.seen(session["owner"])
    return {"admin": session["admin"], "adminRejected": session.get("admin_rejected", False),
            "adminConfigured": bool(ADMIN_KEY), "name": name_for(session["owner"])}


@router.get("/status")
def status(request: Request):
    session = who(request)
    tasks = [t for _, t in access.visible_tasks(session)] if session["owner"] else []
    health = engine.health()
    last = state["last_check_time"]
    return {
        "running": not state["paused"], "blockedFor": health["blocked_for"], "pages": health.get("pages") or 0,
        "interval": state["interval_sec"], "admin": session["admin"],
        "watching": sum(1 for t in tasks if t.get("status") == "Active"), "watchers": len(tasks),
        "alerts": sum(to_int(t.get("alert_count")) or 0 for t in tasks),
        "lastCheck": fmt_clock(last) if last else None, "lastCheckAgo": ago(last.timestamp()) if last else None,
    }


# --- Cities, cinemas and movies --------------------------------------------------------
@router.get("/cities")
def cities():
    return {"cities": [{"key": key, "label": label} for label, key in district.city_choices()]}


@router.get("/cities/{city}")
def city(city: str):
    """A city's cinemas (link, name, area, the movies each shows), its formats, and the movie picker."""
    try:
        city = district.valid_city(city)
        directory = district.city_directory(city)
    except ValueError as e:
        return fail(404, str(e))
    except Exception as e:
        return fail(502, f"Couldn't load cinemas in {district.city_label(city)}: {shorten(e, 120)}. "
                         "You can paste a cinema link instead.")
    catalog = json.loads(handlers.cinema_catalog(city, directory))
    return dict(catalog, movies=json.loads(views.movie_catalog(directory["movies"])))


@router.post("/cinema-link")
def cinema_link(body: dict = Body(default={})):
    """A pasted cinema link: the cinema to add to the ones picked."""
    url = str((body or {}).get("url") or "")
    clean = district.clean_cinema_url(url)
    if not clean or not district.cinema_id_from_url(clean):
        return {"ok": False, "message": "That doesn't look like a cinema's link from district.in."}
    clean = clean.split("?")[0]
    name = district.known_cinema_name(clean) or district.cinema_name_from_url(clean)
    return {"ok": True, "cinema": {"u": clean, "n": name}}


@router.post("/preview")
def preview(body: dict = Body(default={})):
    """What's listed right now for the form's picks, drawn by the server (views.preview_html)."""
    a = form_args(body)
    return {"html": handlers.preview_shows(a["cinema_value"], a["cin_url"], a["movie_names"], a["formats"], a["slots"],
                                           a["date_val"])}


@router.post("/rows")
def rows(body: dict = Body(default={})):
    """Each screen at the one cinema picked, with its rows to pick from (handlers.load_rows)."""
    a = form_args(body)
    return {"html": handlers.load_rows(a["cinema_value"], a["cin_url"], a["formats"], a["date_val"], a["rows_val"])}


# --- Watchers ------------------------------------------------------------------------------
@router.post("/test-alert")
def test_alert(request: Request, body: dict = Body(default={})):
    """A test alert to the form's channels (a watcher being edited stands in for its saved ones)."""
    session = who(request)
    if (body or {}).get("editing"):
        session["editing"] = str(body["editing"])
    a = form_args(body)
    return message(handlers.test_user_notification(session, a["user_name"], a["cinema_value"], a["cin_url"],
                                                    a["ntfy_top"], a["tg_tok"], a["tg_chat"], a["disc_url"],
                                                    a["ntfy_tok"]))


@router.post("/watchers")
def create_watchers(request: Request, body: dict = Body(default={})):
    """Start watching: one watcher per movie picked (handlers.add_new_watcher)."""
    session = who(request)
    if not session["owner"]:
        return fail(401, NO_KEY)
    a = form_args(body)
    result, _, _ = handlers.add_new_watcher(
        session, a["user_name"], a["cinema_value"], a["cin_url"], a["movie_names"], a["formats"], a["slots"],
        a["date_val"], a["max_alerts_val"], a["seats_min_val"], a["ntfy_top"], a["tg_tok"], a["tg_chat"],
        a["disc_url"], request, a["ntfy_tok"], a["rows_val"])
    return message(result)


def manageable(session, task_id):
    with tasks_lock:
        task = state["tasks"].get(task_id)
        task = dict(task) if task else None
    if not access.can_manage(session, task) or tracker.is_tracker(task):
        return None
    return task


@router.get("/watchers/{task_id}")
def watcher_form(task_id: str, request: Request):
    """A watcher's settings for its Edit form (saved tokens and webhooks as "(saved)")."""
    session = who(request)
    task = manageable(session, task_id)
    if task is None:
        return fail(404, "That watcher no longer exists.")
    return {"id": task_id, "title": views.watcher_title(task),
            "form": form_json(handlers.watcher_form_values(task, None), task)}


@router.put("/watchers/{task_id}")
def save_watcher(task_id: str, request: Request, body: dict = Body(default={})):
    """Save changes to a watcher (handlers.edit_watcher)."""
    session = who(request)
    if not session["owner"]:
        return fail(401, NO_KEY)
    a = form_args(body)
    result = handlers.edit_watcher(
        task_id, session, a["user_name"], a["cinema_value"], a["cin_url"], a["movie_names"], a["formats"], a["slots"],
        a["date_val"], a["max_alerts_val"], a["seats_min_val"], a["ntfy_top"], a["tg_tok"], a["tg_chat"],
        a["disc_url"], None, request, a["ntfy_tok"], a["rows_val"])
    return message(result[0])


CARD_ACTIONS = ("pause", "rearm", "delete", "test", "seats", "ntfyswap", "ntfyresume", "priority")


@router.post("/watchers/{task_id}/{action}")
def watcher_action(task_id: str, action: str, request: Request, body: dict = Body(default={})):
    """A button on a watcher's card: pause (or resume), rearm, delete, test, seats (value: the seats
    released number), ntfyswap / ntfyresume (value: the ntfy key the page just made), priority."""
    if action not in CARD_ACTIONS:
        return fail(404, "There's no such button.")
    session = who(request)
    if not session["owner"]:
        return fail(401, NO_KEY)
    value = str((body or {}).get("value") or "")
    ok, text = handlers.apply_card_action(f"{action}-{value}:{task_id}" if value else f"{action}:{task_id}", session)
    return {"ok": ok, "message": text}


@router.delete("/watchers/{task_id}")
def delete_watcher(task_id: str, request: Request):
    return watcher_action(task_id, "delete", request, {})


@router.post("/feedback")
def answer_feedback(request: Request, body: dict = Body(default={})):
    """"Has BookTick been helpful?": yes or no."""
    session = who(request)
    answer = str((body or {}).get("answer") or "")
    if not session["owner"]:
        return fail(401, NO_KEY)
    if answer not in ("yes", "no"):
        return fail(400, "Answer yes or no.")
    ok, text = handlers.apply_card_action(f"feedback-{answer}:me", session)
    return {"ok": ok, "message": text}


@router.get("/watchers")
def watchers(request: Request):
    """This browser's watchers (every watcher, for the admin), newest first, ready to show."""
    session = who(request)
    if not session["owner"]:
        return fail(401, NO_KEY)
    if not session["admin"]:
        traffic.seen(session["owner"])  # this browser still has BookTick open
    items = sorted(access.visible_tasks(session), key=lambda i: i[1].get("created_ts", 0), reverse=True)
    with tasks_lock:
        ask = bool(feedback.should_ask(feedback.people(state["tasks"]).get(session["owner"]) or []))
    return {"watchers": [watcher_view(tid, t, session) for tid, t in items],
            "paused": state["paused"], "slowDown": bool(engine.health()["blocked_for"]),
            "askHelpful": ask, "helpfulQuestion": feedback.TITLE}


# --- A watcher's card, as data (views.full_watcher_card draws the same for the page) --------------
def clock_at(ts):
    when = datetime.fromtimestamp(float(ts), now_ist().tzinfo)
    return ("" if when.date() == now_ist().date() else when.strftime("%a %d %b · ")) + fmt_clock(when)


def alert_list(t, sent):
    log = [r for r in (t.get("alert_log") or []) if isinstance(r, dict) and r.get("ts")]
    out = []
    for r in reversed(log):
        what = views.ALERT_NAMES.get(r.get("kind"), "Alert")
        if r.get("kind") == "spread" and r.get("cinemas") == 1:
            what = "New cinema open"
        if r.get("kind") in ("closed", "cinema_closed") and r.get("reason"):
            what += " (sold out)" if r["reason"] == "sold_out" else " (off sale)"
        out.append({"time": clock_at(r["ts"]), "what": what, "place": shorten(r.get("place") or "", 60),
                    "url": link(r.get("link")), "shows": to_int(r.get("shows")) or 0, "failed": r.get("ok") is False})
    return out, sent > len(log)


def cinema_list(task_id, t, live):
    """With several cinemas (or a city-wide watcher's own), each with where bookings stand."""
    cinemas = task_cinemas(t)
    if len(cinemas) < 2 and not (t.get("scope") == "city" and cinemas):
        return []
    statuses = engine.cinema_statuses(task_id) if live else [(engine.cinema_label(c), c["url"], None, 0) for c in cinemas]
    out = []
    for name, url, state_key, shows in statuses:
        tone, text = views.CINEMA_STATES.get(state_key, ("", lambda n: ""))
        out.append({"name": shorten(name, 48), "url": link(url), "tone": tone, "state": text(shows) if state_key else ""})
    return out


def city_open_list(task_id, t):
    rows = engine.city_open(task_id)
    first_seen = min((at for _, _, _, at in rows if at), default=0)
    return [{"name": shorten(views.cinema_short(name, t.get("city")), 60), "url": link(url),
             "shows": plural(shows, "show"), "since": clock_at(at) if at > first_seen else ""}
            for name, url, shows, at in rows]


def last_check(t, status, many):
    if status == "Expired":
        return {"tone": "", "icon": "calendar", "title": "Its dates have passed",
                "sub": "It will be removed automatically after a week."}
    if t.get("last_checked") and many:
        return {"tone": "", "icon": "clock", "title": f"Checked {t['last_checked']} IST",
                "sub": f"{plural(len(task_cinemas(t)), 'cinema')} · {ago(t.get('last_checked_ts')) or 'just now'}"}
    if t.get("last_checked"):
        result = str(t.get("last_result") or "Checked")
        tone = "hot" if result.startswith("🔥") else "warn" if result.startswith("⚠") else ""
        rel = ago(t.get("last_checked_ts"))
        return {"tone": tone, "icon": {"hot": "zap", "warn": "alert"}.get(tone, "clock"),
                "title": result.lstrip("🔥⚠️ ").strip() or "Checked",
                "sub": f"Checked {t['last_checked']} IST" + (f" · {rel}" if rel else "")}
    return {"tone": "", "icon": "clock",
            "title": "Waiting for the first check…" if status == "Active" else "Not checked yet",
            "sub": f"Added {t.get('created_at', '')}"}


def channel_list(t, detailed):
    broken = t.get("channel_problems") or {}
    where = {"ntfy": t.get("ntfy_topic") or "", "Telegram": f"chat {t.get('telegram_chat_id') or ''}",
             "Discord": f"webhook …{str(t.get('discord_webhook') or '')[-4:]}"}
    return [{"name": n, "where": where[n] if detailed else "", "broken": n in broken} for n in views.channel_names(t)]


def problem_list(t):
    broken = dict(t.get("channel_problems") or {})
    if t.get("ntfy_key_dead") and t.get("ntfy_topic"):
        broken["ntfy"] = {"why": "its connection expired. Opening BookTick on the phone or browser you set it up "
                                 "on reconnects it by itself"}
    return [{"channel": c, "why": p.get("why") or "it was refused"} for c, p in broken.items()]


def seats_choices(n):
    choices = list(SEATS_MIN_CHOICES)
    if n not in {v for _, v in choices}:
        choices = sorted(choices + [(seats_min_label(n), n)], key=lambda c: (c[1] == 0, c[1]))
    return [{"label": label, "value": v} for label, v in choices]


def watcher_view(task_id, t, session):
    """Everything a watcher's card shows. One that can't be read gets a plain stand-in, so it never
    takes the whole list down."""
    try:
        return full_view(task_id, t, session)
    except Exception:
        traceback.print_exc()
        return {"id": task_id, "title": views.watcher_title(t), "status": str(t.get("status") or ""), "broken": True}


def full_view(task_id, t, session):
    status = t.get("status", "")
    label, tone, group = views.STATUS_META.get(status, (status or "Unknown", "paused", "finished"))
    mine = bool(t.get("owner")) and t.get("owner") == session.get("owner")
    live = status in ("Active", "Paused")
    sent = to_int(t.get("alert_count")) or 0
    if status == "Done" and t.get("booked"):
        label = "Booked"

    tags = [{"icon": "film", "text": formats_label(t)}, {"icon": "calendar", "text": task_dates_label(t)}]
    slots = views.slots_label(t.get("time_slots"))
    if slots:
        tags.append({"icon": "clock", "text": slots})
    far = release.gap(t) if live else None
    if far:
        tags.append({"icon": "calendar", "tone": "warn", "title": (release.warning(t) or ("", ""))[1],
                     "text": f"{'Releases' if far[2] == 'before' else 'Released'} {release.day_text(far[0])}"})
    if t.get("rows"):
        tags.append({"icon": "seat", "title": "Seats released alerts only count seats in these rows",
                     "text": "R" + rows_summary(t["rows"], t.get("rows_span"))[1:]})
    if status != "Expired" and date_is_past(task_dates(t)[-1]):
        tags.append({"tone": "warn", "text": "Date has passed"})

    phase, phase_tone = views.PHASES.get(t.get("phase") or "waiting", views.PHASES["waiting"])
    many = len(task_cinemas(t)) > 1 and t.get("scope") != "city"
    if many and t.get("phase") == "open":
        phase = f"Open at {len(t.get('open_places') or [])} of {len(task_cinemas(t))} cinemas"
    elif t.get("scope") == "city" and t.get("phase") == "open" and live:
        open_at = len(engine.city_open(task_id)) + len(t.get("open_places") or [])
        phase = f"Open at {plural(open_at, 'cinema')}" if open_at else phase
    if status == "Done":
        phase, phase_tone = ("Stopped after you booked" if t.get("booked") else "Finished"), ""

    actions = []
    if status == "Active":
        actions.append("pause")
    elif status == "Paused":
        actions.append("ntfyresume" if t.get("paused_for") == "ntfy_token" else "resume")
    elif status == "Done":
        actions.append("rearm")
    actions.append("edit")
    if live and sent > 0:
        actions.append("rearm")
    if status != "Expired":
        actions.append("test")
    actions.append("delete")

    if t.get("scope") == "city":
        place = {"kind": "city", "text": f"Any cinema in {district.city_label(t.get('city'))}", "url": None}
    else:
        cinemas = task_cinemas(t)
        first = cinemas[0] if cinemas else {"url": t.get("cinema_url") or "", "name": t.get("cinema_name")}
        place = {"kind": "cinema", "text": shorten(engine.cinema_label(first), 52), "url": link(first.get("url"))}

    image_id = t.get("seatmap_id")
    alerts, older = alert_list(t, sent)
    owner = t.get("user_label") or "Watcher"
    return {
        "id": task_id, "status": status, "statusLabel": label, "statusTone": tone, "group": group,
        "title": views.watcher_title(t), "movie": t.get("movie_filter") or "",
        "poster": link(district.poster_for(t.get("movie_filter"))) if t.get("movie_filter") else None,
        "owner": owner, "notYours": bool(session.get("admin")) and t.get("owner") != session.get("owner"),
        "place": place, "cinemas": cinema_list(task_id, t, live),
        "cinemasNote": ("" if not task_cinemas(t) or (len(task_cinemas(t)) < 2 and t.get("scope") != "city") else
                        f"{plural(len(task_cinemas(t)), 'cinema')} · you hear as each one opens" if t.get("scope") != "city"
                        else f"Plus its own alert when {'this cinema opens' if len(task_cinemas(t)) == 1 else 'each of these opens'}"),
        "cityOpen": city_open_list(task_id, t) if live and t.get("scope") == "city" else [],
        "tags": tags, "phase": phase, "phaseTone": phase_tone, "sent": sent, "alerts": alerts, "olderAlerts": older,
        "seatmap": ({"path": f"/seatmap/{image_id}.png", "at": t.get("seatmap_at") or ""}
                    if image_id and seatmap.image(image_id) else None),
        "last": last_check(t, status, many),
        "pausedForNtfy": status == "Paused" and t.get("paused_for") == "ntfy_token",
        "channels": channel_list(t, bool(session.get("admin") or mine)),
        "problems": problem_list(t) if live else [],
        "seatsMin": {"value": seats_min(t), "choices": seats_choices(seats_min(t))} if status != "Expired" else None,
        "ntfyLow": mine and live and bool(t.get("ntfy_key_dead") or views.ntfy_low(t)),
        "mine": mine, "actions": actions,
        "deleteConfirm": f"BookTick stops watching for “{views.watcher_title(t)}” ({owner}). This can't be undone.",
        "adminMeta": ({"added": t.get("created_at") or "", "priority": bool(t.get("priority")),
                       "canPrioritize": bool(t.get("owner"))} if session.get("admin") else None),
    }


# --- Activity, the guide, and the admin ----------------------------------------------------
@router.get("/logs")
def logs(request: Request):
    session = who(request)
    if not session["owner"]:
        return fail(401, NO_KEY)
    out = []
    for e in logs_for(session["owner"], session["admin"])[:300]:
        msg = e["msg"]
        tone = "sub" if msg.startswith("   ") else next((t for key, t in views.LOG_TONES if key in msg), "")
        out.append({"t": e["t"], "msg": msg.strip(), "tone": tone})
    return {"lines": out}


@router.get("/guide")
def guide():
    return {"html": GUIDE_HTML}


ADMIN_ACTIONS = ("engine", "seatmaps", "priodelay", "feedbackagain")


@router.post("/admin/check")
def admin_check(request: Request):
    """Does the admin key in X-BookTick-Admin work? (The website keeps it only when it does.)"""
    session = who(request)
    if not session["admin"]:
        time.sleep(1)  # slows down guessing, as on the page
    return {"ok": session["admin"], "configured": bool(ADMIN_KEY)}


@router.post("/admin/{action}")
def admin_action(action: str, request: Request, body: dict = Body(default={})):
    """The admin's switches: engine (pause or resume checking for everyone), seatmaps, priodelay
    (value: seconds), feedbackagain."""
    session = who(request)
    if not session["admin"]:
        return fail(403, "Only the admin can do that.")
    if action not in ADMIN_ACTIONS:
        return fail(404, "There's no such switch.")
    value = str((body or {}).get("value") or "")
    ok, text = handlers.apply_card_action(f"{action}-{value}:" if value else f"{action}:", session)
    return {"ok": ok, "message": text}


def register(app):
    """Serve the API from the app Gradio runs (alongside the page, the alert buttons and the seat maps)."""
    app.include_router(router)
