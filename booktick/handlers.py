"""What the page's buttons and fields do.

`session` is a per-tab gr.State: {"owner": hash of this browser's key, "admin": bool,
"sent": hashes of what the live regions last showed}. It lives on the server, so a visitor
can't change it, and every handler checks it before showing or changing a watcher.
"""
import hashlib
import json
import re
import time
import uuid
from datetime import timedelta

import gradio as gr

from . import access, district, duplicates, engine, tracker, traffic
from . import feedback, health, keys, release, rows as seat_rows, settings
from . import channels as alert_channels  # "channels" is also the form's channels, in many functions
from .actions import new_token
from .names import name_for
from .alerts import describe_results, ntfy_account, ntfy_alone, sample_shows, send_task_notification
from .config import (DEFAULT_CITY, DEFAULT_URL, MAX_ALERTS, MAX_CINEMA_DAYS, MAX_CINEMAS_PER_WATCHER, MAX_INTERVAL,
                     MAX_RANGE_DAYS,
                     MAX_TRACKED_SHOWS, MIN_INTERVAL,
                     PREVIEW_CACHE, SEATS_MIN_DEFAULT, SEATS_MIN_MAX, TIME_SLOTS, TRACK_DAYS_AHEAD)
from .core import (add_log, date_label, dates_label, format_label, format_matches, formats_label, json_list, log_lock,
                   movie_list,
                   movie_text, now_ist,
                   parse_dates, plural, seats_min, seats_min_label, shorten, state, task_cinemas, task_dates,
                   task_formats, to_date, to_int, task_dates_label, tasks_lock, today_ist, wake_engine)
from .storage import save_tasks
from .views import (admin_status_html, callout, city_formats, engine_note_html, esc, hint, icon,
                    logs_html, movie_catalog, rows_picker_html, show_groups, status_html, trackers_html, traffic_html,
                    watcher_title, watchers_html)

SLOT_CHOICES = [(label, key) for key, label, _, _ in TIME_SLOTS]
CITY_PREFIX = "city:"


def keep():
    """Leave a component as it is (and send nothing to the browser for it)."""
    return gr.update()


def toast(ok, text):
    """Pop-up message. Gradio renders toasts as HTML, so the text is escaped here."""
    (gr.Info if ok else gr.Warning)(esc(shorten(text, 240)))


def clean_channels(ntfy, tg_token, tg_chat, discord, ntfy_token=""):
    """Validate alert settings. Returns (channels, error)."""
    ntfy = re.sub(r"^(https?://)?ntfy\.sh/", "", (ntfy or "").strip()).strip("/")
    tg_token, tg_chat, discord = (tg_token or "").strip(), (tg_chat or "").strip(), (discord or "").strip()
    ntfy_token = (ntfy_token or "").strip()
    if ntfy and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", ntfy):
        return None, "ntfy topic names can only use letters, numbers, <code>-</code> and <code>_</code>."
    if ntfy_token and not re.fullmatch(r"tk_[A-Za-z0-9]{8,64}", ntfy_token):
        return None, "ntfy wasn't set up properly. Reload the page and try again."
    if ntfy_token and not ntfy:
        return None, "Add the ntfy topic your phone is subscribed to, as well as the key."
    if bool(tg_token) != bool(tg_chat):
        return None, "Telegram needs both the bot token and your chat ID."
    if discord and not discord.startswith("https://"):
        return None, "The Discord webhook URL should start with <code>https://</code>."
    if not (ntfy or tg_token or discord):
        return None, "Add at least one way to alert you: ntfy, Telegram or Discord."
    return {"ntfy_topic": ntfy, "telegram_token": tg_token, "telegram_chat_id": tg_chat, "discord_webhook": discord,
            "ntfy_token": ntfy_token}, None


NTFY_ALONE = ("ntfy couldn't be set up from this page (the page sets it up when you save). Reload the page and "
              "try again, or use Telegram or Discord instead.")
_checked_keys = set()  # ntfy keys ntfy has said yes to: each is checked once, not on every save


def ntfy_token_problem(channels):
    """Why these channels won't do for a watcher: ntfy without the person's own key (the page
    makes one, static/ntfy_connect.js), or a key ntfy doesn't accept. None if fine."""
    if channels.get("ntfy_topic") and not channels.get("ntfy_token"):
        return NTFY_ALONE
    key = channels.get("ntfy_token")
    if key and key not in _checked_keys:
        try:
            ntfy_account(key)
            _checked_keys.add(key)
        except ValueError:
            return ntfy_rekey()
        except Exception:
            return None  # ntfy didn't answer: it's checked again next time
    return None


# A key ntfy no longer accepts (keys made before 25 Nov expired after 3 days): static/ntfy_connect.js
# sees the marker, makes a fresh key that never expires, and taps the same button again.
NTFY_REKEY = ('<span data-bt-ntfy-rekey="{at}" hidden></span>Your ntfy connection had expired. Setting up a '
              'fresh one and trying again…')  # {at}: each answer differs, so the page redraws it


def ntfy_rekey():
    return NTFY_REKEY.replace("{at}", str(time.time()))


def ntfy_account_note(token):
    """'Signed in to ntfy as arun · 240 of 250 alerts left today', for a test alert."""
    try:
        info = ntfy_account(token)
    except ValueError:
        return "ntfy didn't accept the key. Reload the page and try again."
    except Exception:
        return "Couldn't check ntfy just now."
    note = "ntfy is set up"
    if info.get("left") is not None and info.get("limit"):
        note += f" · {info['left']} of {info['limit']} alerts left today"
    return note + "."


# ---------------------------------------------------------------------------
# Live regions: send HTML only when it changed since this tab last got it
# ---------------------------------------------------------------------------
def fresh(session, region, html):
    digest = hashlib.blake2b(html.encode("utf-8"), digest_size=12).hexdigest()
    sent = session.setdefault("sent", {})
    if sent.get(region) == digest:
        return keep()
    sent[region] = digest
    return html


def live_views(session, force=False):
    """(status, watchers, log, trackers) for this tab, as updates."""
    if force:
        session["sent"] = {}
    return (fresh(session, "status", status_html(session)), fresh(session, "watchers", watchers_html(session)),
            fresh(session, "log", logs_html(session)), fresh(session, "trackers", trackers_html(session)))


def poll_status(session):
    """Every few seconds from each open tab: what changed, the Settings engine card (with how much
    of their ntfy is left), and for the admin the Traffic panel."""
    if not session or not session.get("owner"):
        return session, keep(), keep(), keep(), keep(), keep(), keep()
    if session.get("admin"):
        panel = fresh(session, "traffic", traffic_html())
    else:
        traffic.seen(session["owner"])  # this browser still has BookTick open
        panel = keep()
    engine_card = fresh(session, "engine", engine_note_html(session))
    return (session,) + live_views(session) + (panel, engine_card)


# ---------------------------------------------------------------------------
# Page load and admin
# ---------------------------------------------------------------------------
def admin_controls(session):
    """Visibility of the admin-only pieces, in the order app.py lists them."""
    admin = bool(session.get("admin"))
    return (gr.update(visible=admin),                                   # engine controls
            gr.update(visible=not admin and bool(access.ADMIN_KEY)),    # unlock form
            gr.update(visible=admin),                                   # sign-out button
            gr.update(visible=admin),                                   # clear log button
            gr.update(visible=admin),                                   # traffic panel
            gr.update(visible=admin),                                   # Seat tracker tab
            gr.update(visible=admin))                                   # your health alerts


def engine_button(session=None):
    if state["paused"]:
        return gr.update(value="Resume checking", variant="primary")
    return gr.update(value="Pause all checking", variant="secondary")


def on_page_load(identity, request: gr.Request = None):
    session = access.session_from_identity(identity)
    if not session["owner"]:  # the page script didn't run: watchers last for this tab only
        session["owner"] = access.digest(uuid.uuid4().hex, "owner")
    forget_admin = "-" if session.pop("admin_rejected", False) else keep()
    if not session["admin"]:  # the admin's own visits aren't traffic
        headers = getattr(request, "headers", None) or {}
        traffic.visit(session["owner"], headers.get("user-agent", ""))
        traffic.seen(session["owner"])
    # The name and ntfy topic this browser used last (or its own made-up name), for both forms.
    saved_name, saved_topic = access.saved_defaults(identity)
    name = saved_name or name_for(session["owner"])
    return ((session, forget_admin, today_ist(), gr.update(value=state["interval_sec"]),
             engine_note_html(session), engine_button(), admin_status_html(session))
            + admin_controls(session) + live_views(session, force=True) + (name, name, saved_topic, saved_topic))


def admin_login(key, session):
    session = dict(session or {})
    if access.check_admin(key):
        session["admin"] = True
        traffic.forget(session.get("owner"))  # this browser is the admin's: not a visitor
        add_log("🔑 An admin signed in.", owners=())
        return ((session, key.strip(), "", admin_status_html(session), engine_note_html(session))
                + admin_controls(session) + live_views(session, force=True))
    time.sleep(1)  # slows down guessing
    message = (callout("err", "That key didn't work", "Check the <code>ADMIN_KEY</code> secret on the Space.")
               if access.ADMIN_KEY else admin_status_html(session))
    return (session, keep(), "", message, keep()) + admin_controls(session) + (keep(), keep(), keep(), keep())


def admin_logout(session):
    session = dict(session or {}, admin=False)
    return ((session, "-", admin_status_html(session, hint("Signed out of admin on this browser.")),
             engine_note_html(session)) + admin_controls(session) + live_views(session, force=True))


# ---------------------------------------------------------------------------
# Picking cinemas. The page script draws the picker (BookTick.cinemas in app.js); these send
# it the cinemas to pick from, and read what was picked: a JSON list of cinema links, or
# ["city:<city>"] for anywhere in the city.
# ---------------------------------------------------------------------------
def cinema_catalog(city, directory):
    """The cinema picker's list, as JSON: the city, and each cinema's link, name, area and movies."""
    cinemas = []
    for c in (directory or {}).get("cinemas") or []:
        name, _, area = district.cinema_label(c, city).partition(", ")
        cinemas.append({"u": c["url"], "n": name, "a": area, "m": c["movies"]})
    return json.dumps({"city": city, "label": district.city_label(city), "cinemas": cinemas,
                       "formats": city_formats(directory)}, separators=(",", ":"), ensure_ascii=False)


def on_city_change(city):
    """New city: its cinemas and movies (the picker clears the cinemas picked in the last one)."""
    try:
        directory = district.city_directory(city)
    except Exception as e:
        info = callout("err", f"Couldn't load cinemas in {esc(district.city_label(city))}",
                       f"{esc(str(e))}. You can paste a cinema link below instead.")
        return cinema_catalog(city, None), movie_catalog([]), info, gr.update(open=True)
    return cinema_catalog(city, directory), movie_catalog(directory["movies"]), "", keep()


def on_link_input(url, city):
    """A pasted cinema link: add it to the cinemas picked (the picker does that), then clear the box."""
    clean = district.clean_cinema_url(url)
    if not clean or not district.cinema_id_from_url(clean):
        return keep(), (hint("That doesn't look like a cinema's link from district.in.") if str(url or "").strip() else ""), keep()
    clean = clean.split("?")[0]
    name = district.known_cinema_name(clean) or district.cinema_name_from_url(clean)
    add = json.dumps({"u": clean, "n": name, "t": time.time()})
    return add, hint(f"Added <b>{esc(name)}</b> to your cinemas."), ""


def load_directory(city):
    """On page load: the city list, that city's cinemas, and the movie picker."""
    city = city or DEFAULT_CITY
    cities = gr.update(choices=district.city_choices(), value=city)
    try:
        directory = district.city_directory(city)
    except Exception as e:
        info = callout("warn", "Couldn't load the cinema list right now", f"{esc(str(e))}. The link below still works.")
        return cities, cinema_catalog(city, None), movie_catalog([]), info
    return cities, cinema_catalog(city, directory), movie_catalog(directory["movies"]), ""


def watch_targets(cinema_value, cin_url=""):
    """Where to watch: (city or None, [cinema links], why not or None).

    `cinema_value` is the picker's JSON list; a link still in the paste box counts too. A city
    and cinemas together means anywhere in the city, with its own alert as each of those opens.
    Raises ValueError for a city BookTick doesn't know.
    """
    raw = str(cinema_value or "").strip()
    try:
        picks = json.loads(raw) if raw.startswith("[") else [raw]
    except ValueError:
        picks = []
    picks = [str(p) for p in picks if p] + ([cin_url] if district.clean_cinema_url(cin_url) else [])
    city = next((p[len(CITY_PREFIX):] for p in picks if p.startswith(CITY_PREFIX)), None)
    city = district.valid_city(city) if city else None
    links, seen = [], set()
    for p in picks:
        link = district.clean_cinema_url(p)
        cid = district.cinema_id_from_url(link)
        if link and cid and cid not in seen:
            seen.add(cid)
            links.append(link.split("?")[0])
    if not links and not city:
        return None, [], "Pick a cinema (or anywhere in the city), or paste a cinema's link from district.in."
    if len(links) > MAX_CINEMAS_PER_WATCHER:
        return None, [], f"A watcher can follow up to {MAX_CINEMAS_PER_WATCHER} cinemas. Remove a few, or pick anywhere in the city."
    return city, links, None


def picked_formats(value):
    """The format picker's JSON list (or a list), as the chips spell them; [] for any format."""
    return list(dict.fromkeys(format_label(f) for f in json_list(value, limit=8) if format_label(f)))


def cinema_name(link):
    """District's full name for a cinema (it's stored whole; pages show engine.cinema_label)."""
    return district.known_cinema_name(link) or district.cinema_name_from_url(link)


# ---------------------------------------------------------------------------
# Preview
# ---------------------------------------------------------------------------
def page_shows(kind, url):
    """Shows on a page, reused for a few seconds so repeated previews don't refetch it."""
    return district.cached(f"page:{url}", PREVIEW_CACHE, lambda: district.fetch_shows(kind, url))


def preview_shows(cinema_value, cin_url, movie_names, formats, slots, date_val):
    movies = movie_text(movie_names)
    try:
        city, links, why = watch_targets(cinema_value, cin_url)
    except ValueError as e:
        return callout("err", "Which city?", esc(str(e)))
    if why:
        return callout("err", "Which cinema?", esc(why))
    dates = parse_dates(date_val)
    if not dates:
        return callout("err", "Pick show dates", f"Choose a day, or up to {MAX_RANGE_DAYS} days in a row.")
    date = dates[0]
    task = {"movie_filter": movies, "formats": picked_formats(formats), "time_slots": slots or []}
    range_note = (f" · BookTick watches all of {dates_label(*dates)}" if dates[1] != dates[0] else "")

    if city:
        return city_preview(city, task, date, range_note)  # the city's listings have your cinemas' shows too
    shows, places, failed = [], [], []
    for link in links:
        try:
            place, found = page_shows("cinema", district.query_url(link, date))
            places.append(place)
            shows += found
        except Exception:
            failed.append(cinema_name(link))
    if not places:
        return callout("err", "Couldn't load those cinemas", "District didn't answer. Try again in a moment.")
    note = callout("warn", "Some cinemas didn't load", esc(", ".join(failed))) if failed else ""
    if len(places) == 1:
        return note + preview_html(places[0], shows, task, date, range_note, by="title")
    return note + preview_html(f"Your {len(places)} cinemas", shows, task, date, range_note, by="cinema")


def city_preview(city, task, date, range_note):
    keywords = engine.split_keywords(task["movie_filter"])
    if not keywords:
        return callout("err", "Which movie?", "Type the movie to watch across the city. Part of its name is enough.")
    try:
        directory = district.city_directory(city)
    except Exception as e:
        return callout("err", f"Couldn't load cinemas in {esc(district.city_label(city))}", esc(str(e)))
    movies = district.matching_movies(directory["movies"], keywords)
    place = f"Cinemas in {district.city_label(city)}"
    if not movies:
        title = (f'<div><div class="bt-eyebrow">{icon("city")}Whole city</div><h3>{esc(place)}</h3>'
                 f'<p>{esc(dates_label(date))}{esc(range_note)}</p></div>')
        note = callout("info", f"{esc(task['movie_filter'])} isn't showing in {esc(district.city_label(city))} yet",
                       "That's normal before bookings open. A watcher will notice the moment any cinema lists it.")
        return f'<div class="bt-preview"><div class="bt-preview-head">{title}</div>{note}</div>'
    shows = []
    for movie in movies[:3]:
        try:
            shows += page_shows("city", district.city_movie_url(movie["url"], city, date))[1]
        except Exception as e:
            return callout("err", "Couldn't load District's listings", esc(str(e)))
    return preview_html(place, shows, task, date, range_note, by="cinema", eyebrow=("city", "Whole city"))


def preview_html(place, shows, task, date, range_note, by, eyebrow=("pin", "Showtimes")):
    listed = [s for s in shows if engine.on_date(s, date)]
    title = (f'<div><div class="bt-eyebrow">{icon(eyebrow[0])}{eyebrow[1]}</div><h3>{esc(place)}</h3>'
             f'<p>{esc(dates_label(date))} · {plural(len(listed), "show")} listed{esc(range_note)}</p></div>')
    if not listed:
        note = callout("info", f"No shows are listed for {esc(dates_label(date))} yet",
                       "That's normal before bookings open. A watcher will keep checking.")
        return f'<div class="bt-preview"><div class="bt-preview-head">{title}</div>{note}</div>'

    matched = [s for s in listed if engine.wanted(task, s, date)]
    matched_ids = {id(s) for s in matched}
    bookable = [s for s in matched if engine.seats_open(s)]
    others = [s for s in listed if id(s) not in matched_ids]

    head = (f'<div class="bt-preview-head">{title}<div class="bt-preview-stats">'
            f'<span><b>{len(matched)}</b>match</span><span><b>{len(bookable)}</b>with seats</span></div></div>')
    if bookable:
        note = callout("hot", "Tickets are already open for this", "A watcher would alert you on its very first check.")
    elif matched:
        note = callout("warn", "Every matching show is sold out right now", "A watcher will alert you if seats free up.")
    else:
        movies = "".join(f'<span class="bt-tag">{esc(t)}</span>' for t in sorted({s["title"] for s in listed}))
        formats = "".join(f'<span class="bt-tag">{esc(str(f))}</span>' for f in sorted({str(s["format"]) for s in listed}))
        note = callout("info", "Nothing matches your filters yet",
                       f'<div class="bt-kv"><b>Movies</b><div class="bt-tags">{movies}</div></div>'
                       f'<div class="bt-kv"><b>Formats</b><div class="bt-tags">{formats}</div></div>')

    limit = 8 if by == "cinema" else None
    body = ""
    if matched:
        body += show_groups(matched, matched_ids, '<span class="bt-pill">Matches your filters</span>', by=by, limit=limit)
    if others:
        label = "Other shows" if by == "cinema" else "Other shows at this cinema"
        body += (f'<details class="bt-others"{"" if matched else " open"}><summary>'
                 f'{label} <span class="bt-count">{len(others)}</span></summary>'
                 f'{show_groups(others, matched_ids, by=by, limit=limit)}</details>')
    return f'<div class="bt-preview">{head}{note}{body}</div>'


# ---------------------------------------------------------------------------
# Test alerts and new watchers
# ---------------------------------------------------------------------------
def test_user_notification(session, user_name, cinema_value, cin_url, ntfy_top, tg_tok, tg_chat, disc_url,
                           ntfy_tok=""):
    editing = (session or {}).get("editing")
    if editing:  # the watcher being edited: its saved tokens and webhook stand behind "(saved)"
        with tasks_lock:
            task = dict(state["tasks"].get(editing) or {})
        if access.can_manage(session, task):
            tg_tok, disc_url = kept_secret(tg_tok, task, "telegram_token"), kept_secret(disc_url, task, "discord_webhook")
            ntfy_tok = kept_secret(ntfy_tok, task, "ntfy_token")
    channels, error = clean_channels(ntfy_top, tg_tok, tg_chat, disc_url, ntfy_tok)
    if error:
        return callout("err", "Can't send a test yet", error)
    if channels.get("ntfy_token") and "data-bt-ntfy-rekey" in (ntfy_token_problem(channels) or ""):
        # Refused before anything is sent (or counted against the test limit): the page makes a fresh key.
        return callout("warn", "ntfy isn't set up", ntfy_rekey())
    wait = access.claim_test(channels, (session or {}).get("admin"))
    if wait:
        return callout("warn", "Hold on a moment", esc(wait))
    # Its key was just checked with ntfy (ntfy_token_problem above), so the test uses it.
    task = dict(channels, user_label=(user_name or "").strip() or "Test", ntfy_key_kept=bool(channels.get("ntfy_token")))
    try:
        city, links, _ = watch_targets(cinema_value, cin_url)
    except ValueError:
        city, links = None, []
    link = links[0] if links and not city else None
    place = (f"Cinemas in {district.city_label(city)}" if city
             else district.short_cinema_name(cinema_name(link)) if link else "Sample Cinema")
    results = send_task_notification(task, sample_shows(link, place), place, test=True)
    if any(c == "ntfy" and not ok and alert_channels.classify("ntfy", d) and alert_channels.classify("ntfy", d)[0] == "key"
           for c, ok, d in results):
        return callout("warn", "ntfy isn't set up", ntfy_rekey())  # the page makes a fresh key and tests again
    details = describe_results(results)
    if channels.get("ntfy_token"):
        details += f" {ntfy_account_note(channels['ntfy_token'])}"
    elif channels.get("ntfy_topic") and not channels.get("ntfy_token"):
        details += " Connect your free ntfy account (ntfy tab) so alerts still reach you on busy days."
    if all(ok for _, ok, _ in results):
        return callout("ok", "Test alert sent. Check your phone.", esc(details))
    return callout("warn", "Some alerts didn't go through", esc(details))


def load_rows(cinema_value, cin_url, formats, date_val, rows_val):
    """The form's Show rows button: each screen at the one cinema picked (only those showing the
    formats picked, so an IMAX watcher sees the IMAX screen), drawn small with its rows to pick from.
    Their seats are read from one show on sale on each screen (rows.py): a few seconds per screen."""
    try:
        city, links, why = watch_targets(cinema_value, cin_url)
    except ValueError as e:
        return callout("err", "Which city?", esc(str(e)))
    if why:
        return callout("err", "Which cinema?", esc(why))
    if city or len(links) != 1:
        return callout("info", "Rows work with one cinema",
                       "Every cinema's screens are laid out differently, so pick just the one cinema you want rows at, "
                       "then tap <b>Show rows</b> again.")
    link = links[0]
    cinema_id = district.cinema_id_from_url(link)
    dates = parse_dates(date_val)
    today = today_ist()
    days = [d for d in dict.fromkeys([dates[0] if dates else today, today, str(to_date(today) + timedelta(days=1))])
            if d >= today]
    shows, place = [], cinema_name(link)
    for day in days:  # the watcher's day may not be on sale yet: any day's shows show the screens
        try:
            place, found = page_shows("cinema", district.query_url(link, day))
        except Exception:
            continue
        shows += [s for s in found if "/seat-layout/" in s.get("url", "")]
        if shows:
            break
    fmts = picked_formats(formats)
    every = seat_rows.screens(shows, lambda s: True)
    found = seat_rows.screens(shows, lambda s: not fmts or any(format_matches(f, x) for f in fmts for x in s["shows"]))
    name = district.short_cinema_name(place)
    if not every:
        return callout("info", f"Nothing on sale at {esc(name)} right now",
                       "Its screens are read from a show that's on sale, and there isn't one today or tomorrow. "
                       "Try again once it lists shows, or leave rows empty: then any seats count.")
    if not found:
        return callout("info", f"No {esc(', '.join(fmts))} screen at {esc(name)} right now",
                       f"Its screens today: {esc(', '.join(s['screen'].title() for s in every))}. Pick another format, "
                       "or leave rows empty.")
    picked, picked_at, span = seat_rows.form_value(rows_val)
    return rows_picker_html(name, cinema_id, seat_rows.screens_preview(cinema_id, found),
                            span if picked and picked_at == cinema_id else None)


def read_watcher_form(session, cinema_value, cin_url, movie_names, formats, slots, date_val, max_alerts_val,
                      seats_min_val, ntfy_top, tg_tok, tg_chat, disc_url, ntfy_tok="", rows_val=""):
    """The watcher form, checked: (settings, [movies], None), or (None, None, (title, body)) when
    something needs fixing. The settings are everything but the movie and the name."""
    movies = movie_list(movie_names)
    try:
        city, links, why = watch_targets(cinema_value, cin_url)
    except ValueError as e:
        return None, None, ("Which city?", esc(str(e)))
    if why:
        return None, None, ("Which cinema?", esc(why))
    if city and not movies:
        return None, None, ("Which movie?", "Pick the movie to watch across the city.")
    dates = parse_dates(date_val)
    if not dates:
        return None, None, ("Pick show dates", f"Choose a day, or up to {MAX_RANGE_DAYS} days in a row.")
    if dates[1] < today_ist():
        return None, None, ("Pick a date from today on", "That date has already passed.")
    first_day = max(dates[0], today_ist())
    if links and not session.get("admin"):
        days = (to_date(dates[1]) - to_date(first_day)).days + 1
        if len(links) * days > MAX_CINEMA_DAYS:
            return None, None, ("That's a lot to keep checking",
                                f"{plural(len(links), 'cinema')} × {plural(days, 'day')} is {len(links) * days} "
                                f"cinema-days, and a watcher can check up to {MAX_CINEMA_DAYS}. Pick fewer cinemas or days.")
    channels, error = clean_channels(ntfy_top, tg_tok, tg_chat, disc_url, ntfy_tok)
    if error:
        return None, None, ("Where should we alert you?", error)
    problem = ntfy_token_problem(channels)
    if problem:
        return None, None, ("ntfy isn't set up", problem)
    picked, picked_at, span = seat_rows.form_value(rows_val)
    if picked:
        if city or len(links) != 1:
            return None, None, ("Rows work with one cinema", "Rows are picked per screen at one cinema. Pick just that "
                                                             "cinema, or tap <b>Clear rows</b>.")
        if picked_at != district.cinema_id_from_url(links[0]):
            return None, None, ("Pick the rows again", "Those rows are from another cinema. Tap <b>Show rows</b> to pick "
                                                       "rows at this one, or <b>Clear rows</b>.")
        if seats_min_choice(seats_min_val) == 0:
            return None, None, ("Seats released alerts are off", "Rows pick which seats count for seats released "
                                "alerts, and those are set to 0. Set them to the seats you need, or tap <b>Clear rows</b>.")
    settings = dict(
        channels,
        scope="city" if city else "cinema",
        city=city,
        cinemas=[{"url": link, "name": cinema_name(link)} for link in links],
        target_date=first_day,
        target_date_to=dates[1],
        formats=picked_formats(formats),
        time_slots=[s for s in (slots or []) if s in dict(SLOT_CHOICES).values()],
        max_alerts=max(1, min(MAX_ALERTS, to_int(max_alerts_val) or MAX_ALERTS)),
        seats_min=seats_min_choice(seats_min_val),
        rows=picked,
        rows_cinema=picked_at if picked else "",
        rows_span=span if picked and span else [],
    )
    return settings, movies, None


def topic_taken(topic):
    """Why someone else's ntfy topic won't do (duplicates.topic_clash)."""
    suggestion = f"{re.sub(r'[^A-Za-z0-9_-]', '', topic or 'my_tickets')[:50]}_{uuid.uuid4().int % 9000 + 1000}"
    return (f"Someone else already uses the ntfy topic <b>{esc(topic)}</b> for a different watcher, so you'd get "
            f"their alerts and they'd get yours. Pick a topic of your own, like <code>{esc(suggestion)}</code>, "
            "subscribe to it in the ntfy app, and enter it here.")


def already_watching(twins):
    """The New watcher form's answer when each movie picked has a watcher like it already."""
    see = f'<button type="button" class="bt-link" data-bt-goto="watchers">See {"it" if len(twins) == 1 else "them"} in Watchers{icon("arrow")}</button>'
    first = twins[0]
    movies = ", ".join(f"<b>{esc(t.get('movie_filter') or 'any movie')}</b>" for t in twins)
    body = (f"Your {movies} watcher{'s' if len(twins) > 1 else ''} already look{'' if len(twins) > 1 else 's'} for "
            f"these shows at <b>{esc(engine.task_place(first))}</b>, <b>{esc(task_dates_label(first))}</b>. "
            "A second one would send every alert twice. To get alerts on another app too, tap <b>Edit</b> on "
            f"{'it' if len(twins) == 1 else 'one'} and add it there. {see}")
    return callout("info", "You're already watching this" if len(twins) == 1 else "You're already watching these",
                   body), keep(), keep()


def add_new_watcher(session, user_name, cinema_value, cin_url, movie_names, formats, slots, date_val, max_alerts_val,
                    seats_min_val, ntfy_top, tg_tok, tg_chat, disc_url, request: gr.Request, ntfy_tok="", rows_val=""):
    """One watcher per movie picked, each following the same cinemas, formats and dates."""
    session = session or {}
    fail = lambda title, body: (callout("err", title, body), keep(), keep())  # noqa: E731
    if not session.get("owner"):
        return fail("Reload the page", "BookTick couldn't tell which watchers are yours. Reload and try again.")
    settings, movies, error = read_watcher_form(session, cinema_value, cin_url, movie_names, formats, slots, date_val,
                                                max_alerts_val, seats_min_val, ntfy_top, tg_tok, tg_chat, disc_url,
                                                ntfy_tok, rows_val)
    if error:
        return fail(*error)
    network = access.network_id(request)
    name = shorten((user_name or "").strip() or name_for(session["owner"]), 40)
    city, cinemas = settings["city"], settings["cinemas"]
    now = time.time()
    created = []
    for i, movie in enumerate(movies or [""]):
        task = dict(
            settings,
            id="w_" + uuid.uuid4().hex[:10],
            owner=session["owner"],
            network=network,
            user_label=name,
            cinemas=[dict(c) for c in cinemas],
            movie_filter=movie,
            alert_count=0,
            status="Active",
            phase="waiting",  # waiting for bookings to open; then open, closed, open again…
            reminders_left=0,
            action_token=new_token(),  # lets the buttons in its alerts stop it or keep it going
            created_at=now_ist().strftime("%d-%b %H:%M"),
            created_ts=now + i / 1000,  # keeps them in the order picked
        )
        created.append(task)
    with tasks_lock:  # checked and added in one go, so tapping Start twice can't make two
        if any(duplicates.topic_clash(task, state["tasks"].values()) for task in created):  # someone else's topic
            return fail("Pick your own ntfy topic", topic_taken(settings["ntfy_topic"]))
        twins, fresh_ones = [], []
        for task in created:
            twin = duplicates.twin_of(task, list(state["tasks"].values()) + fresh_ones)
            if twin:
                twins.append(twin)
            else:
                fresh_ones.append(task)
        if not fresh_ones:
            return already_watching(twins)
        limit = access.watcher_limit_error(session, network, count=len(fresh_ones))
        if limit:
            return fail("Can't add another watcher yet" if len(fresh_ones) < 2 else "Can't add that many watchers",
                        esc(limit))
        first = any(t.get("priority") for t in state["tasks"].values() if t.get("owner") == session["owner"])
        for task in fresh_ones:
            if first:
                task["priority"] = True  # a priority person's new watchers alert first too
            state["tasks"][task["id"]] = task
        save_tasks()
    created = fresh_ones
    wake_engine.set()

    first = created[0]
    where_text, how = engine.task_place(first), formats_label(first)
    if city and cinemas:
        each = f"{cinemas[0]['name']} opens" if len(cinemas) == 1 else f"each of your {len(cinemas)} cinemas opens"
        where_text = f"any cinema in {district.city_label(city)}, with its own alert when {each}"
    for task in created:
        add_log(f"➕ [{name}] watching for {task['movie_filter'] or 'any movie'} ({how}) at {where_text}, "
                f"{task_dates_label(task)}.", (task["owner"],))
    see = f'<button type="button" class="bt-link" data-bt-goto="watchers">See {"it" if len(created) == 1 else "them"} in Watchers{icon("arrow")}</button>'
    if len(created) == 1:
        movie = first["movie_filter"] or "any movie"
        msg = callout("ok", f"{esc(name)}'s watcher is live",
                      f"Watching for <b>{esc(movie)}</b> ({esc(how)}) at <b>{esc(where_text)}</b>, "
                      f"<b>{esc(task_dates_label(first))}</b>. The first check runs now. {see}")
    else:
        titles = ", ".join(f"<b>{esc(t['movie_filter'])}</b>" for t in created)
        msg = callout("ok", f"{len(created)} watchers are live, one for each movie",
                      f"{titles}: each watches ({esc(how)}) at <b>{esc(where_text)}</b>, "
                      f"<b>{esc(task_dates_label(first))}</b>. Booking one stops only that one. {see}")
    far = next((release.warning(t) for t in created if release.warning(t)), None)
    if far:
        msg += callout("warn", esc(far[0]), esc(far[1]))
    if twins:
        skipped = ", ".join(f"<b>{esc(t.get('movie_filter') or 'any movie')}</b>" for t in twins)
        msg += callout("info", "Already watching " + ("that one" if len(twins) == 1 else "some of those"),
                       f"{skipped}: you already have a watcher for {'it' if len(twins) == 1 else 'each'} with these "
                       "settings, so no second one was made.")
    session.setdefault("sent", {}).pop("watchers", None)
    session["sent"].pop("status", None)
    return msg, fresh(session, "watchers", watchers_html(session)), fresh(session, "status", status_html(session))


# ---------------------------------------------------------------------------
# Editing a watcher. Its card's Edit button loads it into the New watcher form (what the form
# held is put aside, and comes back afterwards); Save changes then updates it in place.
# ---------------------------------------------------------------------------
SAVED = "(saved)"  # the form's stand-in for a bot token or webhook kept from before: those never go back to the page
# What a watcher looks for. Changing any of these starts it over (as if re-armed).
FRESH_KEYS = ("page_seats", "told_cinemas", "told_quiet_until", "city_open", "seat_base", "seen_open", "closed_cinemas",
              "cinema_alert_ts", "open_places", "page_last_start", "expected_pages", "also_open_ts", "last_spread_ts",
              "last_new_ts", "last_more_ts", "settle_until")
# The form's fields, in the order app.py lists them (FORM_FIELDS there): what's put aside, and what's filled in.
FORM_KEYS = ("city", "cinema_value", "cin_url", "movie_value", "formats_value", "slots", "date", "max_alerts", "seats_min",
             "name", "ntfy", "tg_token", "tg_chat", "discord", "ntfy_token", "rows")
FORM_OUTPUTS = len(FORM_KEYS) + 3  # filling it in also sends the city's cinemas, its movies and a note


def kept_secret(value, task, key):
    """The bot token or webhook to save: the watcher's own when the form still shows the stand-in."""
    value = (value or "").strip()
    return (task or {}).get(key) or "" if value.startswith(SAVED) else value


def watcher_city(task, fallback):
    """The city to show a watcher's cinemas from: its own, or the one its first cinema is in."""
    if task.get("scope") == "city" and task.get("city"):
        return task["city"]
    cinemas = task_cinemas(task)
    return (district.city_of_cinema(cinemas[0]["url"]) if cinemas else None) or fallback


def watcher_form_values(task, fallback_city):
    """A watcher's settings as the form shows them (FORM_KEYS)."""
    city = watcher_city(task, fallback_city)
    picks = ([CITY_PREFIX + task["city"]] if task.get("scope") == "city" and task.get("city") else [])
    picks += [c["url"] for c in task_cinemas(task)]
    start, end = task_dates(task)[0], task_dates(task)[-1]
    start = max(start, today_ist())
    token, hook = task.get("telegram_token") or "", task.get("discord_webhook") or ""
    return {
        "city": city, "cinema_value": json.dumps(picks), "cin_url": "",
        "movie_value": json.dumps([task["movie_filter"]] if task.get("movie_filter") else []),
        "formats_value": json.dumps(task_formats(task)),
        "slots": [s for s in (task.get("time_slots") or []) if s in dict(SLOT_CHOICES).values()],
        "date": start if start >= end else f"{start}..{end}",
        "max_alerts": max(1, min(MAX_ALERTS, to_int(task.get("max_alerts")) or MAX_ALERTS)),
        "seats_min": seats_min(task),
        "name": task.get("user_label") or "",
        "ntfy": task.get("ntfy_topic") or "", "tg_token": SAVED if token else "",
        "tg_chat": task.get("telegram_chat_id") or "", "discord": f"{SAVED} …{hook[-4:]}" if hook else "",
        "ntfy_token": SAVED if task.get("ntfy_token") else "",
        "rows": json.dumps({"cinema": task.get("rows_cinema"), "span": task.get("rows_span") or None,
                            "screens": task["rows"]}) if task.get("rows") else "",
    }


def form_updates(values, current_city):
    """The form filled with `values` (FORM_KEYS), as app.py's FORM_FIELDS updates: the city's
    cinema and movie lists come too when it's another city."""
    if not values:
        values = {}
    city = values.get("city")
    if city and city != current_city:
        cinemas, movies, info, _ = on_city_change(city)
        head = (city, cinemas, movies, info)
    else:
        head = (keep(), keep(), keep(), keep())
    return head + tuple(values[k] if k in values else keep() for k in FORM_KEYS[1:])


def form_mode(session, task=None, go=False):
    """(edit info for the page script, banner, Save/Start button, Cancel button) for editing `task`, or not."""
    if task is None:
        return (json.dumps({"id": "", "go": False}), gr.update(value="", visible=False),
                gr.update(value="Start watching"), gr.update(visible=False))
    names = {district.cinema_id_from_url(c["url"]): engine.cinema_label(c) for c in task_cinemas(task)}
    whose = "" if task.get("owner") == session.get("owner") else f" ({task.get('user_label') or 'someone'}'s)"
    banner = callout("info", f"Editing the {esc(watcher_title(task))} watcher{esc(whose)}",
                     "Change anything below, then tap <b>Save changes</b>. Changing the movie, cinemas, formats, show "
                     "times or dates starts it over, so if bookings are already open you hear straight away.")
    return (json.dumps({"id": task["id"], "go": go, "names": names}), gr.update(value=banner, visible=True),
            gr.update(value="Save changes"), gr.update(visible=True))


def start_edit(task_id, session, *form):
    """The card's Edit button: load the watcher into the form. `form` is what the form holds now
    (FORM_KEYS), put aside until editing ends."""
    session = session if session is not None else {}
    with tasks_lock:
        task = state["tasks"].get(task_id)
        task = dict(task) if task else None
    if not access.can_manage(session, task) or tracker.is_tracker(task):
        toast(False, "That watcher no longer exists.")
        return (session, json.dumps({"id": "", "go": False})) + (keep(),) * (4 + FORM_OUTPUTS)
    if not session.get("editing"):
        session["form_before_edit"] = dict(zip(FORM_KEYS, form))
    session["editing"] = task_id
    values = watcher_form_values(task, form[0])
    return ((session,) + form_mode(session, dict(task, id=task_id), go=True) + ("",)
            + form_updates(values, form[0]))


def leave_edit(session, current_city):
    """Back to adding watchers, with the form as it was before editing."""
    session.pop("editing", None)
    before = session.pop("form_before_edit", None) or {"tg_token": "", "discord": "", "ntfy_token": "", "rows": ""}
    for key in ("tg_token", "discord", "ntfy_token"):
        if str(before.get(key) or "").startswith(SAVED):
            before[key] = ""
    return form_mode(session, None), form_updates(before, current_city)


def cancel_edit(session, current_city):
    session = session if session is not None else {}
    mode, form = leave_edit(session, current_city)
    return (session,) + mode + ("",) + form


CHANGE_LABELS = duplicates.WATCHES + [  # what it looks for, then how it alerts
    ("alerts when bookings open", lambda t: to_int(t.get("max_alerts"))),
    ("seats released alerts", lambda t: seats_min(t)),
    ("seat rows", lambda t: json.dumps(t.get("rows") or {}, sort_keys=True)),
    ("alert channels", lambda t: tuple(t.get(k) or "" for k in ("ntfy_topic", "telegram_token", "telegram_chat_id",
                                                                  "discord_webhook", "ntfy_token"))),
    ("name", lambda t: t.get("user_label") or ""),
]
WATCH_CHANGES = {what for what, _ in duplicates.WATCHES}


def edit_watcher(task_id, session, user_name, cinema_value, cin_url, movie_names, formats, slots, date_val,
                 max_alerts_val, seats_min_val, ntfy_top, tg_tok, tg_chat, disc_url, current_city, request, ntfy_tok="",
                 rows_val=""):
    """Save changes: (result, watchers, status, session, edit info, banner, Save button, Cancel button, *form)."""
    stay = (json.dumps({"id": task_id, "go": False}),) + (keep(),) * (3 + FORM_OUTPUTS)  # still editing
    fail = lambda title, body: (callout("err", title, body), keep(), keep(), session) + stay  # noqa: E731
    with tasks_lock:
        task = state["tasks"].get(task_id)
        task = dict(task) if task else None
    if not access.can_manage(session, task) or tracker.is_tracker(task):
        return fail("That watcher is gone", "It may have been deleted. Tap <b>Cancel</b> to add a new one instead.")
    settings, movies, error = read_watcher_form(
        session, cinema_value, cin_url, movie_names, formats, slots, date_val, max_alerts_val, seats_min_val,
        ntfy_top, kept_secret(tg_tok, task, "telegram_token"), tg_chat, kept_secret(disc_url, task, "discord_webhook"),
        kept_secret(ntfy_tok, task, "ntfy_token"), rows_val)
    if error:
        return fail(*error)
    if len(movies) > 1:
        return fail("One movie per watcher", "This watcher follows one movie. To watch another as well, save this one, "
                                             "then add a new watcher for it.")
    names = {district.cinema_id_from_url(c["url"]): c.get("name") for c in task_cinemas(task)}
    for c in settings["cinemas"]:  # keep the names it had (a name from the URL is only a guess)
        c["name"] = names.get(district.cinema_id_from_url(c["url"])) or c["name"]
    label = shorten((user_name or "").strip() or task.get("user_label") or name_for(task.get("owner") or ""), 40)
    after = dict(task, **settings, movie_filter=movies[0] if movies else "", user_label=label)
    for key in ("cinema_url", "cinema_name", "format_filter"):  # how watchers from before kept these
        after.pop(key, None)
    changed = [what for what, read in CHANGE_LABELS if read(task) != read(after)]
    restart = bool(WATCH_CHANGES & set(changed))
    revive = restart and task.get("status") in ("Done", "Expired")
    if revive:
        limit = access.watcher_limit_error(session, task.get("network"))
        if limit:
            return fail("Can't start it again yet", esc(limit))

    with tasks_lock:
        live = state["tasks"].get(task_id)
        if live is None:
            return fail("That watcher is gone", "It was deleted while you were editing it.")
        future = dict(after, status="Active" if revive else live.get("status"))
        topic_changed = (task.get("ntfy_topic") or "").strip().lower() != (after.get("ntfy_topic") or "").strip().lower()
        if (restart or topic_changed) and duplicates.is_open_watcher(future) and                 duplicates.topic_clash(future, state["tasks"].values()):
            return fail("Pick your own ntfy topic", topic_taken(after.get("ntfy_topic")))
        twin = duplicates.twin_of(future, state["tasks"].values(), skip_id=task_id) if restart else None
        if twin and duplicates.is_open_watcher(future):
            return fail("You already have this watcher",
                        f"Your other <b>{esc(twin.get('movie_filter') or 'any movie')}</b> watcher already looks for "
                        f"these shows at <b>{esc(engine.task_place(twin))}</b>, <b>{esc(task_dates_label(twin))}</b>, "
                        "and two would send every alert twice. Change something here, or delete one of them.")
        for key in ("cinema_url", "cinema_name", "format_filter"):
            live.pop(key, None)
        new_key = (after.get("ntfy_token") or "") != (live.get("ntfy_token") or "")
        live.update({k: after[k] for k in list(settings) + ["movie_filter", "user_label"]})
        if new_key:
            keys.replaced(live)  # an expired key's marks go with it
        if restart:
            for key in FRESH_KEYS:
                live.pop(key, None)
            live.update(phase="waiting", reminders_left=0, last_result="", last_checked="", last_checked_ts=None)
            if revive:
                live.update(status="Active", booked=False)
        unpaused = live.get("paused_for") == "ntfy_token" and not ntfy_alone(live)
        if unpaused:  # paused until it had a way to reach them (catchup.pause_unreachable): it has one now
            live.update(status="Active")
            for key in ("paused_for", "ntfy_told", "ntfy_telling"):
                live.pop(key, None)
            changed = changed or ["alert channels"]
            restart = True
        if changed:
            save_tasks()
    if "seat rows" in changed or restart:
        seat_rows.forget(task_id)  # what was free in the rows before: read again, for the rows it has now
    if restart:
        wake_engine.set()

    title = watcher_title(after)
    if changed:
        add_log(f"✏️ [{label}] edited the {title} watcher: {', '.join(changed)}.", (task.get("owner"),))
    see = '<button type="button" class="bt-link" data-bt-goto="watchers">See it in Watchers' + icon("arrow") + "</button>"
    if not changed:
        msg = callout("info", "Nothing to save", f"The {esc(title)} watcher already had these settings. {see}")
    else:
        note = (" It's watching again." if unpaused else
                " It starts over with these, so if bookings are already open you hear straight away."
                if restart and live.get("status") == "Active" else "")
        msg = callout("ok", f"Saved the {esc(title)} watcher", f"Changed: {esc(', '.join(changed))}.{note} {see}")
    far = release.warning(after)
    if far:
        msg += callout("warn", esc(far[0]), esc(far[1]))
    mode, form = leave_edit(session, current_city)
    session.setdefault("sent", {}).pop("watchers", None)
    session["sent"].pop("status", None)
    return ((msg, fresh(session, "watchers", watchers_html(session)), fresh(session, "status", status_html(session)),
             session) + mode + form)


def save_watcher(session, user_name, cinema_value, cin_url, movie_names, formats, slots, date_val, max_alerts_val,
                 seats_min_val, ntfy_top, tg_tok, tg_chat, disc_url, ntfy_tok, rows_val, current_city, request: gr.Request):
    """The form's main button: Start watching, or Save changes while a watcher is being edited.
    Returns (result, watchers, status, session, edit info, banner, Save button, Cancel button, *form)."""
    session = session if session is not None else {}
    if session.get("editing"):
        return edit_watcher(session["editing"], session, user_name, cinema_value, cin_url, movie_names, formats, slots,
                            date_val, max_alerts_val, seats_min_val, ntfy_top, tg_tok, tg_chat, disc_url, current_city,
                            request, ntfy_tok, rows_val)
    result = add_new_watcher(session, user_name, cinema_value, cin_url, movie_names, formats, slots, date_val,
                             max_alerts_val, seats_min_val, ntfy_top, tg_tok, tg_chat, disc_url, request, ntfy_tok,
                             rows_val)
    return result + (session,) + (keep(),) * (4 + FORM_OUTPUTS)


# ---------------------------------------------------------------------------
# Buttons on the watcher cards, and the engine
# ---------------------------------------------------------------------------
def describe(task):
    """('the Ramayana watcher', 'watcher') or ('the IMAX shows tracker', 'tracker')."""
    if tracker.is_tracker(task):
        return f"the {tracker.tracker_title(task)} tracker", "tracker"
    return f"the {watcher_title(task)} watcher", "watcher"


def set_priority(task_id):
    """Make this watcher's person a priority person (every watcher of theirs, and the ones they add
    later, alert first), or stop. (ok, message)"""
    with tasks_lock:
        task = state["tasks"].get(task_id)
        owner = (task or {}).get("owner")
        if not owner:
            return False, "That watcher no longer exists."
        on = not task.get("priority")
        mine = [t for t in state["tasks"].values() if t.get("owner") == owner]
        for t in mine:
            if on:
                t["priority"] = True
            else:
                t.pop("priority", None)
        save_tasks()
        name = task.get("user_label") or "This person"
    add_log(f"⭐ {name} {'is now a priority person' if on else 'is no longer a priority person'} "
            f"({plural(len(mine), 'watcher')}).", owners=())
    return True, (f"{name} hears first now ({plural(len(mine), 'watcher')})." if on
                  else f"{name} is alerted with everyone else now.")


def toggle_watcher(task):
    status = task.get("status")
    name, what = describe(task)
    if status not in ("Active", "Paused"):
        return False, ("This tracker has sent its report." if what == "tracker"
                       else "This watcher has finished. Re-arm it to start again.")
    if status == "Paused" and task.get("paused_for") == "ntfy_token" and ntfy_alone(task):
        return False, "Tap Resume on its card (it sets up ntfy for you), or Edit and save it."
    task["status"] = "Paused" if status == "Active" else "Active"
    task.pop("paused_for", None)
    paused = task["status"] == "Paused"
    add_log(f"{'⏸' if paused else '▶'} [{task.get('user_label')}] {what} {'paused' if paused else 'resumed'}.",
            (task.get("owner"),))
    return True, f"{'Paused' if paused else 'Resumed'} {name}."


def rearm_watcher(task):
    if task.get("status") == "Expired":
        return False, "This watcher's dates have passed. Create a new one instead."
    task.update(alert_count=0, status="Active", phase="waiting", reminders_left=0, booked=False, last_result="",
                last_checked="", last_checked_ts=None, last_alert_ts=0)
    for key in FRESH_KEYS + ("alert_log",):
        task.pop(key, None)  # start fresh, so bookings that are open now alert again
    add_log(f"🔄 [{task.get('user_label')}] re-armed: alert count reset and watching again.", (task.get("owner"),))
    return True, f"Re-armed the {watcher_title(task)} watcher. It's watching again."


def seats_min_choice(value, fallback=SEATS_MIN_DEFAULT):
    """The "Seats released alerts" number, from the form's slider or a card: 0 (off) to SEATS_MIN_MAX."""
    n = to_int(value)
    return n if n is not None and 0 <= n <= SEATS_MIN_MAX else fallback


def set_seats_min(task, value):
    n = seats_min_choice(value, None)
    if n is None:
        return False, f"Pick 0 to {SEATS_MIN_MAX} seats."
    task["seats_min"] = n
    title = watcher_title(task)
    if n == 0:
        text = f"The {title} watcher won't send seats released alerts."
    else:
        come = "any seat comes" if n == 1 else f"{n} or more seats come"
        text = f"The {title} watcher sends a seats released alert when {come} back in a show."
    add_log(f"🎟️ [{task.get('user_label')}] seats released alerts: {seats_min_label(n).lower()}.", (task.get("owner"),))
    return True, text


def swap_ntfy_key(session, task_id, key):
    """Swap the ntfy key of this watcher, and of the same person's other watchers using the same
    key, for a new one their page just made (its old account's messages for today were nearly
    used up). Only for the person's own watchers. Returns (ok, message)."""
    channels, error = clean_channels("ntfy", "", "", "", key)
    if error or ntfy_token_problem(dict(channels, ntfy_topic="ntfy")):
        return False, "Couldn't set up a new ntfy account just now."
    owner = (session or {}).get("owner")
    with tasks_lock:
        task = state["tasks"].get(task_id)
        old = (task or {}).get("ntfy_token")
        if not task or not owner or task.get("owner") != owner or not old:
            return False, "That watcher no longer exists."
        mine = [t for t in state["tasks"].values() if t.get("owner") == owner and t.get("ntfy_token") == old]
        expired = bool(task.get("ntfy_key_dead"))
        for t in mine:
            t["ntfy_token"] = channels["ntfy_token"]
            keys.replaced(t)
        save_tasks()
        why = "ntfy's connection had expired" if expired else "ntfy's messages for today were nearly used up"
        add_log(f"🔑 [{task.get('user_label') or 'Watcher'}] {why}, so a fresh free ntfy account now sends your "
                f"alerts ({plural(len(mine), 'watcher')}).", (owner,))
    return True, ("ntfy is reconnected: your alerts reach you again." if expired
                  else "ntfy was nearly used up for today, so a fresh free ntfy account is set up.")


def resume_with_ntfy_key(session, task_id, key):
    """Resume a watcher paused for ntfy (catchup.pause_unreachable) with the key its page just
    made. Returns (ok, message)."""
    channels, error = clean_channels("ntfy", "", "", "", key)
    if error:
        return False, "ntfy wasn't set up properly. Reload the page and try again."
    problem = ntfy_token_problem(dict(channels, ntfy_topic="ntfy"))
    if problem:
        return False, re.sub(r"<[^>]+>", "", problem)
    with tasks_lock:
        task = state["tasks"].get(task_id)
        if not access.can_manage(session, task) or tracker.is_tracker(task):
            return False, "That watcher no longer exists."
        if task.get("status") not in ("Active", "Paused"):
            return False, "This watcher has finished. Re-arm it to start again."
        task["ntfy_token"] = channels["ntfy_token"]
        task["status"] = "Active"
        for key_name in ("paused_for", "ntfy_told", "ntfy_telling"):
            task.pop(key_name, None)
        save_tasks()
        name = watcher_title(task)
        add_log(f"▶ [{task.get('user_label') or 'Watcher'}] ntfy set up, so the {name} watcher is watching again.",
                (task.get("owner"),))
    wake_engine.set()
    return True, f"ntfy is set up. The {name} watcher is watching again."


def apply_card_action(payload, session):
    """What a button on a watcher card (or in Settings) does: (ok, message), the message empty when
    there's nothing to say. Shared by the page (run_watcher_action) and the API (api.py).
    `payload` is 'action:watcher_id', or 'action-value:watcher_id' for a choice made on a card."""
    session = session if session is not None else {}
    action, _, task_id = str(payload or "").partition(":")
    action, _, value = action.partition("-")
    admin = bool(session.get("admin"))
    if action == "engine":
        return (True, flip_engine()) if admin else (False, "Only the admin can pause checking for everyone.")
    if action == "feedbackagain":  # Settings: ask the people who haven't answered once more (the admin only)
        if not admin:
            return False, ""
        with tasks_lock:
            n = feedback.ask_again(state["tasks"])
            save_tasks()
        add_log(f"🗳️ Asking {plural(n, 'person')} again whether BookTick has been helpful.", owners=())
        return True, f"Asking {n} {'person' if n == 1 else 'people'} again, {feedback.ASK_PER_MINUTE} a minute."
    if action == "feedback":  # "Has BookTick been helpful?" at the top of their Watchers
        if not session.get("owner"):
            return False, ""
        return feedback.record(session["owner"], value, "website", by_owner=True)
    if action == "priodelay":  # Settings: how long everyone else waits behind priority people (the admin only)
        n = to_int(value)
        if not admin or n is None or not 0 <= n <= 600:
            return False, ""
        state["priority_delay"] = n
        settings.save()
        add_log(f"⭐ Everyone else's alerts now wait {n} s behind priority people." if n
                else "⭐ Priority head start off: everyone is alerted at once.", owners=())
        return True, f"Priority head start: {n} seconds." if n else "Priority head start off."
    if action == "priority":  # a card: make its person a priority person, or not (the admin only)
        return set_priority(task_id) if admin else (False, "Only the admin can do that.")
    if action == "seatmaps":  # Settings: seat maps after alerts, on or off (the admin only)
        if not admin:
            return False, ""
        state["seatmaps"] = not state.get("seatmaps")
        settings.save()
        add_log(f"🗺️ Seat maps after alerts turned {'on' if state['seatmaps'] else 'off'}.", owners=())
        return True, f"Seat maps after alerts are {'on' if state['seatmaps'] else 'off'}."
    if action == "ntfyswap":  # their key was nearly used up: their page made a new account's (ntfy_connect.js)
        return swap_ntfy_key(session, task_id, value)
    if action == "ntfyresume":  # a paused card's Resume: its page made a free ntfy key (static/ntfy_connect.js)
        return resume_with_ntfy_key(session, task_id, value)
    if action not in ("pause", "rearm", "delete", "test", "seats"):
        return False, ""

    with tasks_lock:
        task = state["tasks"].get(task_id)
        if not access.can_manage(session, task):
            ok, msg, snapshot = False, "That no longer exists.", None
        elif tracker.is_tracker(task) and action in ("rearm", "test", "seats"):
            ok, msg, snapshot = False, "Trackers can only be paused, resumed or deleted.", None
        elif action == "seats":
            ok, msg = set_seats_min(task, value)
            if ok:
                save_tasks()
            snapshot = None
        elif action == "delete":
            del state["tasks"][task_id]
            save_tasks()
            name, what = describe(task)
            add_log(f"🗑️ [{task.get('user_label')}] {what} deleted.", (task.get("owner"),))
            ok, msg, snapshot = True, f"Deleted {name}.", None
        elif action == "test":
            ok, msg, snapshot = True, "", dict(task)
        else:
            ok, msg = (toggle_watcher if action == "pause" else rearm_watcher)(task)
            if ok:
                save_tasks()
            snapshot = None
    if action in ("pause", "rearm") and ok:
        wake_engine.set()
    if action == "test" and snapshot:
        ok, msg = send_test(snapshot, session)
    return ok, msg


def run_watcher_action(payload, session):
    """Handles the buttons inside the HTML cards (they send 'action:watcher_id'; a choice made
    on a card, 'action-value:watcher_id'): apply_card_action, then a pop-up and what to redraw."""
    session = session or {}
    action = str(payload or "").partition(":")[0].partition("-")[0]
    ok, msg = apply_card_action(payload, session)
    if msg and (ok or action != "ntfyswap"):  # a key swap that failed is retried quietly
        toast(ok, msg)
    nothing = (session, keep(), keep(), keep(), keep(), keep())
    if action == "engine":
        if not ok:
            return nothing
        session.get("sent", {}).clear()
        views = live_views(session)
        return (session,) + views[:2] + (engine_note_html(session), engine_button(), views[3])
    if action in ("feedbackagain", "priodelay", "seatmaps"):
        return (session, keep(), keep(), engine_note_html(session), keep(), keep())
    if action == "priority" and not session.get("admin"):
        return nothing
    if action in ("feedback", "priority", "ntfyswap", "ntfyresume"):
        session.get("sent", {}).clear()
        views = live_views(session)
        return (session,) + views[:2] + ((engine_note_html(session) if action == "priority" else keep()), keep(), views[3])
    if action not in ("pause", "rearm", "delete", "test", "seats"):
        return nothing
    sent = session.setdefault("sent", {})
    sent.pop("watchers", None)
    sent.pop("trackers", None)
    views = live_views(session)
    return (session,) + views[:2] + (keep(), keep(), views[3])


def send_test(task, session):
    wait = access.claim_test(task, session.get("admin"))
    if wait:
        return False, wait
    place = engine.task_place(task)
    cinemas = task_cinemas(task) if task.get("scope") != "city" else []
    results = send_task_notification(task, sample_shows(cinemas[0]["url"] if cinemas else None, place), place, test=True)
    summary = describe_results(results)
    if task.get("id"):
        alert_channels.after_send(task["id"], results)  # a channel fixed (or still broken) shows on its card now
    add_log(f"🧪 [{task.get('user_label')}] test alert: {summary}", (task.get("owner"),))
    if results and all(ok for _, ok, _ in results):
        return True, f"Test alert sent: {summary}"
    return False, f"Some test alerts failed: {summary}"


# ---------------------------------------------------------------------------
# The admin's health alerts (health.py): where they go, set in Settings → Admin
# ---------------------------------------------------------------------------
def topics_list(text):
    """'a, b' or one per line -> ['a', 'b'], each a valid ntfy topic, or raises ValueError."""
    topics = [t.strip() for t in re.split(r"[,\s]+", str(text or "")) if t.strip()]
    bad = [t for t in topics if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", t)]
    if bad:
        raise ValueError(f"“{bad[0]}” isn't an ntfy topic: use letters, numbers, - and _ only.")
    return list(dict.fromkeys(topics))


def admin_alerts_form(session):
    """The panel's fields as saved (a bot token or webhook only as SAVED, never sent back)."""
    session = session or {}
    if not session.get("admin"):
        return "", "", "", "", ""
    ch = state.get("admin_channels") or {}
    tg = (ch.get("telegram") or [{}])[0]
    hook = (ch.get("discord") or [""])[0]
    return (", ".join(ch.get("ntfy") or []), SAVED if tg.get("token") else "", tg.get("chat") or "",
            f"{SAVED} …{hook[-4:]}" if hook else "", admin_alerts_note())


def admin_alerts_note(message=""):
    ch = state.get("admin_channels") or {}
    places = ([f"ntfy {', '.join(ch.get('ntfy'))}"] if ch.get("ntfy") else []) + \
             (["Telegram"] if ch.get("telegram") else []) + (["Discord"] if ch.get("discord") else [])
    now = (f"Going to: {esc(' · '.join(places))}." if places
           else "Not set up yet: add at least one place, then Save.")
    return (message or "") + hint(now)


def read_admin_alerts(ntfy_text, tg_token, tg_chat, discord):
    """The panel's fields -> admin_channels, keeping a saved token or webhook shown as SAVED."""
    saved = state.get("admin_channels") or {}
    tg_token = str(tg_token or "").strip()
    if tg_token.startswith(SAVED):
        tg_token = ((saved.get("telegram") or [{}])[0]).get("token") or ""
    discord = str(discord or "").strip()
    if discord.startswith(SAVED):
        discord = (saved.get("discord") or [""])[0]
    tg_chat = str(tg_chat or "").strip()
    if bool(tg_token) != bool(tg_chat):
        raise ValueError("For Telegram, fill in both the bot token and the chat id (or neither).")
    if tg_token and not re.fullmatch(r"\d{5,}:[A-Za-z0-9_-]{20,}", tg_token):
        raise ValueError("That doesn't look like a Telegram bot token (it's like 123456789:AAH…).")
    if discord and not re.match(r"https://(?:\w+\.)?discord(?:app)?\.com/api/webhooks/", discord):
        raise ValueError("That isn't a Discord webhook link (it starts with https://discord.com/api/webhooks/).")
    return settings.admin_channels({"ntfy": topics_list(ntfy_text),
                                    "telegram": [{"token": tg_token, "chat": tg_chat}] if tg_token else [],
                                    "discord": [discord] if discord else []})


def save_admin_alerts(session, ntfy_text, tg_token, tg_chat, discord):
    session = session or {}
    if not session.get("admin"):
        return (callout("err", "Admin only", "Unlock admin first."),) + (keep(),) * 4
    try:
        channels_now = read_admin_alerts(ntfy_text, tg_token, tg_chat, discord)
    except ValueError as e:
        return (callout("err", "Check that", esc(str(e))),) + (keep(),) * 4
    state["admin_channels"] = channels_now
    settings.save()
    add_log("🔔 The admin's health alerts were updated.", owners=())
    form = admin_alerts_form(session)
    return (admin_alerts_note(callout("ok", "Saved", "BookTick tells you here when something needs a look.")),) + form[:4]


def test_admin_alerts(session, ntfy_text, tg_token, tg_chat, discord):
    session = session or {}
    if not session.get("admin"):
        return callout("err", "Admin only", "Unlock admin first.")
    try:
        channels_now = read_admin_alerts(ntfy_text, tg_token, tg_chat, discord)
    except ValueError as e:
        return callout("err", "Check that", esc(str(e)))
    if not health.targets(channels_now):
        return callout("warn", "Nowhere to send it", "Add an ntfy topic, Telegram or Discord first.")
    results = health.send_now("🔔 BookTick health alerts work",
                              ["This is where BookTick tells you when something needs a look: a restart, District "
                               "refusing requests, checks stopping, ntfy turning alerts away, or people's alerts "
                               "not reaching them."], channels_now)
    summary = esc(describe_results(results))
    if all(ok for _, ok, _ in results):
        return admin_alerts_note(callout("ok", "Test sent. Check your phone.", summary))
    return admin_alerts_note(callout("warn", "Some didn't go through", summary))


def flip_engine():
    state["paused"] = not state["paused"]
    if state["paused"]:
        add_log("⏸ Checking paused for everyone by the admin.")
        return "Paused. No watcher is being checked until you resume."
    add_log("▶ Checking resumed.")
    engine.reset_page_timers()
    return "Running. Checks resumed."


def toggle_engine(session):
    session = session or {}
    if not session.get("admin"):
        toast(False, "Only the admin can pause checking for everyone.")
        return session, keep(), keep(), keep(), keep()
    toast(True, flip_engine())
    session.get("sent", {}).clear()
    return (session, engine_note_html(session), engine_button()) + live_views(session)[:2]


def change_interval(val, session):
    session = session or {}
    if not session.get("admin"):
        return engine_note_html(session), gr.update(value=state["interval_sec"]), keep()
    state["interval_sec"] = max(MIN_INTERVAL, min(MAX_INTERVAL, int(val)))
    settings.save()
    engine.reset_page_timers()
    add_log(f"⏱️ Check interval set to {state['interval_sec']}s.", owners=())
    toast(True, f"Checking every {state['interval_sec']} seconds.")
    session.get("sent", {}).pop("status", None)
    return engine_note_html(session), keep(), fresh(session, "status", status_html(session))


def clear_logs(session):
    """Admins only: the log is shared, so clearing it clears it for everyone."""
    session = session or {}
    if session.get("admin"):
        with log_lock:
            state["logs"].clear()
    return logs_html(session)


def refresh_watchers(session):
    session = session or {}
    session.setdefault("sent", {}).pop("watchers", None)
    return session, fresh(session, "watchers", watchers_html(session))


def refresh_logs(session):
    session = session or {}
    session.setdefault("sent", {}).pop("log", None)
    return session, fresh(session, "log", logs_html(session))


# ---------------------------------------------------------------------------
# Seat trackers
# ---------------------------------------------------------------------------
ALL_MOVIES = "All movies"


def tracker_days():
    """Today and the next few days, as (label, YYYY-MM-DD) choices."""
    today = now_ist().date()
    return [(date_label(str(today + timedelta(days=i))), str(today + timedelta(days=i))) for i in range(TRACK_DAYS_AHEAD)]


def tracker_cinemas(cinemas, city):
    return [(district.cinema_label(c, city), c["url"]) for c in cinemas]


def tracker_movies(cinema):
    return gr.update(choices=[ALL_MOVIES] + (list(cinema["movies"]) if cinema else []), value=ALL_MOVIES)


def load_tracker_form(city, cinema_value):
    """On page load: cities, the city's cinemas, the coming week, and the cinema's movies."""
    city = city or DEFAULT_CITY
    cities = gr.update(choices=district.city_choices(), value=city)
    days = gr.update(choices=tracker_days(), value=today_ist())
    try:
        cinemas = district.city_cinemas(city)
    except Exception:
        return cities, keep(), days, keep()
    cid = district.cinema_id_from_url(cinema_value or DEFAULT_URL)
    cinema = next((c for c in cinemas if cid and c["id"] == cid), None)
    return (cities, gr.update(choices=tracker_cinemas(cinemas, city), value=cinema["url"] if cinema else None),
            days, tracker_movies(cinema))


def tracker_city_change(city):
    try:
        cinemas = district.city_cinemas(city)
    except Exception:
        cinemas = []
    return gr.update(choices=tracker_cinemas(cinemas, city), value=None), tracker_movies(None)


def tracker_cinema_change(city, cinema_value):
    try:
        cinemas = district.city_cinemas(city)
    except Exception:
        cinemas = []
    return tracker_movies(next((c for c in cinemas if c["url"] == cinema_value), None))


def test_tracker_channels(session, user_name, cinema_value, ntfy_top, tg_tok, tg_chat, disc_url):
    if not (session or {}).get("admin"):
        return callout("err", "Seat tracker is for the admin", "Sign in as the admin under Settings to use it.")
    return test_user_notification(session, user_name, None, cinema_value, ntfy_top, tg_tok, tg_chat, disc_url)


def tracker_plan(url, day, filters):
    """(cinema name, note on what it will follow, problem) from the cinema's page right now."""
    try:
        place, shows = page_shows("cinema", district.query_url(url, day))
    except Exception:
        return None, "Couldn't load the cinema's page just now, so it keeps trying.", None
    now = time.time()
    upcoming = [s for s in shows if engine.wanted(filters, s, day) and s["start"] and s["start"].timestamp() > now]
    if not upcoming:
        if day == today_ist():
            return place, None, "Every matching show today has started, or none match. Pick another day, format or movie."
        return place, "No matching shows are listed for that day yet. It starts as soon as they are.", None
    count = min(len(upcoming), MAX_TRACKED_SHOWS)
    first, last = upcoming[0]["start"], upcoming[count - 1]["start"]
    note = (f"It follows {plural(count, 'show')}, {first.strftime('%I:%M %p').lstrip('0')} to "
            f"{last.strftime('%I:%M %p').lstrip('0')}")
    if len(upcoming) > MAX_TRACKED_SHOWS:
        note += f" (the first {MAX_TRACKED_SHOWS} of {len(upcoming)}: pick a format or movie to narrow it down)"
    return place, note + ".", None


def add_tracker(session, user_name, cinema_value, day, fmt_val, movie, ntfy_top, tg_tok, tg_chat, disc_url,
                request: gr.Request):
    session = session or {}
    fail = lambda title, body: (callout("err", title, body), keep())  # noqa: E731
    if not session.get("owner"):
        return fail("Reload the page", "BookTick couldn't tell which trackers are yours. Reload and try again.")
    if not session.get("admin"):  # the Seat tracker is the admin's only (the tab is hidden for everyone else)
        return fail("Seat tracker is for the admin", "Sign in as the admin under Settings to use it.")
    url = district.clean_cinema_url(cinema_value)
    if not url:
        return fail("Which cinema?", "Pick a cinema from the list.")
    if day not in {d for _, d in tracker_days()}:
        return fail("Pick a day", f"Choose today or one of the next {TRACK_DAYS_AHEAD - 1} days.")
    channels, error = clean_channels(ntfy_top, tg_tok, tg_chat, disc_url)
    if error:
        return fail("Where should the report go?", error)
    limit = access.tracker_limit_error(session)
    if limit:
        return fail("Can't add another tracker yet", esc(limit))
    movie = "" if not movie or movie == ALL_MOVIES else movie_text(movie)
    fmt = (fmt_val or "ANY").strip().upper() or "ANY"
    filters = {"movie_filter": movie, "format_filter": fmt, "time_slots": []}
    place, note, problem = tracker_plan(url, day, filters)
    if problem:
        return fail("Nothing left to track that day", esc(problem))

    task_id = "t_" + uuid.uuid4().hex[:10]
    name = shorten((user_name or "").strip() or name_for(session["owner"]), 40)
    task = dict(
        channels, **filters,
        id=task_id, kind="tracker", owner=session["owner"], network=access.network_id(request), user_label=name,
        scope="cinema", city=None, cinema_url=url,
        cinema_name=place or district.known_cinema_name(url) or district.cinema_name_from_url(url),
        target_date=day, target_date_to=day, status="Active", report_token=tracker.new_token(),
        created_at=now_ist().strftime("%d-%b %H:%M"), created_ts=time.time(),
    )
    with tasks_lock:
        state["tasks"][task_id] = task
        save_tasks()
    wake_engine.set()
    title, where = tracker.tracker_title(task), tracker.place_of(task)
    add_log(f"📊 [{name}] tracking seats for {title} at {where}, {date_label(day)}.", (task["owner"],))
    msg = callout("ok", f"Tracking {esc(title)} at {esc(where)}",
                  f"{esc(date_label(day))}. {esc(note)} The report goes to your channels after the last show starts. "
                  "Its card is at the top of this tab.")
    session.setdefault("sent", {}).pop("trackers", None)
    return msg, fresh(session, "trackers", trackers_html(session))


def refresh_trackers(session):
    session = session or {}
    session.setdefault("sent", {}).pop("trackers", None)
    return session, fresh(session, "trackers", trackers_html(session))
