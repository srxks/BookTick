"""Sending alerts: ntfy, Telegram and Discord."""
import html as html_lib
import json
import time
from datetime import timedelta
from urllib.parse import urlparse

import requests

from .actions import action_url
from .config import APP_NAME, BRAND_DISCORD_COLOR, NTFY_NOTE_TOKEN
from .core import fmt_clock, fmt_price, fmt_when, now_ist, plural, redact, seats_text, shorten, task_cinemas
from .district import city_label, query_url, short_cinema_name


NTFY_ACCOUNT_URL = "https://ntfy.sh/v1/account"

# ntfy refuses every login (any key) from an internet address that failed too many: 30, then one
# more a minute (its visitor auth-failure limit). Requests without a key aren't affected. When ntfy
# says so, BookTick uses no keys for AUTH_PAUSE, so the allowance refills instead of being spent.
AUTH_PAUSE = 130
_auth = {"until": 0.0}


def auth_paused():
    return time.time() < _auth["until"]


def ntfy_token_of(task=None):
    """The ntfy key alerts go out with: the person's own (a free ntfy account the page made, ntfy_connect.js).
    Without one, ntfy.sh counts the alert against this Space's internet address, one small free
    allowance shared by everyone.

    Only a key ntfy has confirmed works ("ntfy_key_kept", keys.py) is used: a refused key counts
    as a failed login, and too many of those make ntfy refuse every key from this Space (AUTH_PAUSE).
    Until then (and for an expired key, or while ntfy refuses logins) alerts go without a key, which
    ntfy still takes."""
    task = task or {}
    if task.get("ntfy_key_dead") or not task.get("ntfy_key_kept") or auth_paused():
        return ""
    return str(task.get("ntfy_token") or "").strip()


def ntfy_headers(task=None):
    token = ntfy_token_of(task)
    return {"Authorization": f"Bearer {token}"} if token else None


def ntfy_alone(task):
    """Alerts go only to ntfy, without a token: on a busy day they may not arrive at all."""
    return bool((task.get("ntfy_topic") or "").strip() and not str(task.get("ntfy_token") or "").strip()
                and not (task.get("telegram_token") and task.get("telegram_chat_id"))
                and not (task.get("discord_webhook") or "").strip())


def ntfy_keep_key(key, timeout=10):
    """Ask ntfy to make a key never expire ("expires": 0; it gives 72 hours unless asked, keys.py).
    True when it did, False when ntfy no longer accepts the key (it expired), None when it didn't answer."""
    if auth_paused():
        return None
    try:
        res = requests.patch("https://ntfy.sh/v1/account/token", headers={"Authorization": f"Bearer {key}"},
                             json={"token": key, "expires": 0}, timeout=timeout)
    except Exception:
        return None
    if res.status_code in (401, 403):
        return False
    if not res.ok:
        response_error(res)  # notes "too many auth failures"
        return None
    return True


def ntfy_account(token=None, timeout=8):
    """What ntfy.sh says about a key's account, or (no key) about whoever is asking, counted by
    internet address: {"user", "left", "limit", "per", "reset_at"}, any of which can be None.
    Raises ValueError when ntfy doesn't accept the key."""
    if token and auth_paused():
        raise ConnectionError("ntfy is refusing logins from this Space for a moment")
    headers = {"Authorization": f"Bearer {token}"} if token else None
    res = requests.get(NTFY_ACCOUNT_URL, headers=headers, timeout=timeout)
    if res.status_code in (401, 403):
        raise ValueError("ntfy didn't accept that token")
    if res.status_code == 429:
        response_error(res)  # notes "too many auth failures"
    res.raise_for_status()
    body = res.json() if res.content else {}
    limits, stats = body.get("limits") or {}, body.get("stats") or {}
    return {"user": body.get("username"), "left": stats.get("messages_remaining"), "limit": limits.get("messages"),
            "per": limits.get("basis"), "reset_at": stats.get("reset_at")}


# The ntfy key BookTick's own notes go out with (never alerts): NTFY_NOTE_TOKEN, or a free account
# the Space made itself once the one before had used up its messages (new_note_account). Kept in
# memory: after a restart it's NTFY_NOTE_TOKEN (or none) again.
_note = {"key": NTFY_NOTE_TOKEN, "made_at": 0.0}


def note_token():
    return _note["key"]


def new_note_account():
    """Sign up a new free ntfy account for BookTick's notes, and use its key from now on. Returns
    the key; raises when ntfy won't make one (it allows only a few sign-ups per address a day)."""
    import secrets
    import time

    for _ in range(2):
        user, password = "booktick-notes-" + secrets.token_hex(5), secrets.token_urlsafe(18)
        res = requests.post("https://ntfy.sh/v1/account", json={"username": user, "password": password}, timeout=10)
        if res.status_code == 409:
            continue  # that name was taken: another one
        res.raise_for_status()
        res = requests.post("https://ntfy.sh/v1/account/token", json={"label": "BookTick notes"},
                            auth=(user, password), timeout=10)
        res.raise_for_status()
        key = (res.json() or {}).get("token") or ""
        if not key.startswith("tk_"):
            raise ValueError("ntfy didn't send a key back")
        _note.update(key=key, made_at=time.time())
        return key
    raise ValueError("ntfy didn't make the account")


def send_ntfy_notice(topic, title, message, click=None):
    """A plain note to an ntfy topic (not about shows), with BookTick's notes key when there is
    one (note_token). [(channel, ok, detail)]."""
    payload = {"topic": topic, "title": title, "message": message, "priority": 4, "tags": ["warning"]}
    if click:
        payload["click"] = click
    try:
        key = "" if auth_paused() else note_token()
        headers = {"Authorization": f"Bearer {key}"} if key else None
        res = requests.post("https://ntfy.sh", json=payload, headers=headers, timeout=10)
        return [("ntfy", res.ok, "sent" if res.ok else response_error(res))]
    except Exception as e:
        return [("ntfy", False, str(e))]


def shared_chat(chat_id):
    """A Telegram channel (@name, or -100…) or group (a negative id): everyone in it sees the alert,
    so it gets no "Booked it? Stop" button, which would stop the watcher for all of them."""
    chat_id = str(chat_id or "").strip()
    return chat_id.startswith(("@", "-"))


def rate_limited(results):
    """Did ntfy turn an alert away for sending too many (HTTP 429)? Then it's owed (catchup.py)."""
    return any(channel == "ntfy" and not ok and ("limit" in str(detail).lower() or "429" in str(detail))
               for channel, ok, detail in results)


def response_error(res):
    try:
        body = res.json()
        text = body.get("description") or body.get("error") or body.get("message") or f"HTTP {res.status_code}"
    except ValueError:
        text = f"HTTP {res.status_code}"
    if "auth failure" in str(text).lower():  # ntfy: too many failed logins from this Space
        _auth["until"] = time.time() + AUTH_PAUSE
    return text


CINEMA_LINES = 8  # an alert about shows at several cinemas lists this many, one line each


def cinema_short(name, city=None):
    """A cinema's name without its city on the end: 'PVR Palazzo, The Nexus Vijaya Mall'."""
    name = str(name or "Cinema")
    tail = f", {city_label(city)}" if city else ""
    if tail and name.lower().endswith(tail.lower()) and len(name) > len(tail):
        return name[: -len(tail)]
    return short_cinema_name(name)


def seats_change(show):
    """For a show that got seats back ("was" is what it had): '+42 seats · 120 of 442 seats left',
    or 'back from sold out · 12 of 442 seats left'. Otherwise just the seats left."""
    was = show.get("was")
    if was is None or show.get("avail") is None:
        return seats_text(show)
    change = "back from sold out" if was == 0 else f"+{show['avail'] - was} seats"
    return f"{change} · {seats_text(show)}"


DETAIL_SHOWS = 8  # shows at several cinemas: up to this many are each listed, under their cinema
TIMES_SHOWN = 3  # past that, each cinema gets one line with its first few start times


def show_line(s):
    if s.get("held"):  # held.py: listed before the cinema released its seats; District's count isn't bookable yet
        listed = f"District lists {s['avail']} free" if s.get("avail") else "District lists seats"
        return (f"• {fmt_when(s.get('start'))} · {s['format']} · {fmt_price(s.get('price'))}\n"
                f"   ↳ not on sale yet: {listed}, but every seat is held. You'll hear the moment they're released")
    line = f"• {fmt_when(s.get('start'))} · {s['format']} · {seats_change(s)} · {fmt_price(s.get('price'))}"
    if s.get("released"):  # released.py: where the seats came free
        line += "\n   ↳ came free: " + s["released"]
    return line


def times_text(shows, n=TIMES_SHOWN):
    """When shows start, the first few: 'Fri 21 Nov 7:30 PM, 10:45 PM +2 more'."""
    starts = sorted(dict.fromkeys(s["start"] for s in shows if s.get("start")))
    if not starts:
        return ""
    picked, more = starts[:n], len(starts) - n
    if len({d.date() for d in picked}) == 1:
        text = picked[0].strftime("%a %d %b ") + ", ".join(fmt_clock(d) for d in picked)
    else:
        text = ", ".join(d.strftime("%a %d %b ") + fmt_clock(d) for d in picked)
    return text + (f" +{more} more" if more > 0 else "")


def show_lines(shows, limit=5, city=None, kind=None):
    """One line per show. Shows at several cinemas are listed under each cinema's name; when
    there are too many for that (a busy city-wide alert), each cinema gets one line with its
    first few start times, so every cinema is still named."""
    cinemas = list(dict.fromkeys(s.get("cinema") or "Cinema" for s in shows))
    groups = [(name, [s for s in shows if (s.get("cinema") or "Cinema") == name]) for name in cinemas]
    lines = []
    if len(cinemas) > 1 and len(shows) <= DETAIL_SHOWS:
        for name, mine in groups:
            lines += ([""] if lines else []) + [f"📍 {shorten(cinema_short(name, city), 60)}"]
            lines += [show_line(s) for s in mine]
        return lines
    if len(cinemas) > 1:
        for name, mine in groups[:CINEMA_LINES]:
            formats = ", ".join(dict.fromkeys(str(s["format"]) for s in mine))
            if kind == "seats_back":
                gained = sum(max(0, (s.get("avail") or 0) - (s.get("was") or 0)) for s in mine)
                what = f"+{gained} seats in {plural(len(mine), 'show')}"
            else:
                what = plural(len(mine), "new show" if kind == "new_shows" else "show")
            when = times_text(mine)
            lines.append(f"• {shorten(cinema_short(name, city), 60)} · {formats} · {what}" + (f": {when}" if when else ""))
        if len(cinemas) > CINEMA_LINES:
            lines.append(f"…and {plural(len(cinemas) - CINEMA_LINES, 'more cinema')}")
        return lines
    for s in shows[:limit]:
        lines.append(show_line(s))
    if len(shows) > limit:
        lines.append(f"…and {len(shows) - limit} more")
    return lines


def alert_links(show):
    """[(label, link), ...] for an alert, the one to open on tap first.

    The District app opens cinema pages but sends seat-selection links to its home screen,
    so the cinema page comes first. The seat link still goes straight to the seat map in a
    browser, for anyone without the app.
    """
    seats = show["url"]
    if not show.get("cinema_url"):
        return [("Open on District", seats)]
    date = show["start"].strftime("%Y-%m-%d") if show.get("start") else None
    return [("Open cinema", query_url(show["cinema_url"], date)), ("Seat map (web)", seats)]


# What each kind of alert says, and the buttons it has: (label, choice) for actions.apply.
BUTTONS = {
    "opened": [("Booked it, stop watching", "stop"), ("Got it, keep watching", "keep")],
    "rows_back": [("Booked it, stop watching", "stop"), ("Got it, keep watching", "keep")],
    "now_selling": [("Booked it, stop watching", "stop"), ("Got it, keep watching", "keep")],
    "catchup": [("Booked it, stop watching", "stop"), ("Got it, keep watching", "keep")],
    "reopened": [("Booked it, stop watching", "stop"), ("Got it, keep watching", "keep")],
    "reminder": [("Booked it, stop watching", "stop"), ("Got it, keep watching", "keep")],
    "more_seats": [("Booked it, stop watching", "stop")],
    "new_shows": [("Booked it, stop watching", "stop")],
    "seats_back": [("Booked it, stop watching", "stop")],
    "cinema_closed": [("Booked it, stop watching", "stop")],
    "cinema_reopened": [("Booked it, stop watching", "stop"), ("Got it, keep watching", "keep")],
    "also_open": [("Booked it, stop watching", "stop"), ("Got it, keep watching", "keep")],
    "spread": [("Booked it, stop watching", "stop"), ("Got it, keep watching", "keep")],
    "closed": [("Yes, booked. Stop watching", "stop"), ("Not yet, keep watching", "keep")],
}


def wording(kind, name, shows, count, max_alerts, reason, place=""):
    """(headline, intro) for an alert: the headline says what happened, the intro where.

    opened: the first shows anywhere it watches. also_open / spread: a cinema's first shows,
    after that. new_shows: a cinema already open added shows. seats_back: seats came back in
    shows already listed (released, or back from sold out).
    """
    n = plural(len(shows), "matching show")
    at = f" at {place}" if place else ""
    if kind == "reopened":
        return f"🔁 Bookings reopened: {name}", f"They're back{at}. {n} with seats right now."
    if kind == "catchup":  # catchup.py: an alert ntfy turned away earlier, sent once it takes them again
        return (f"🚨 Bookings are open: {name}",
                f"Our earlier alert didn't reach you (ntfy was overloaded). Bookings are open{at}: {n} with seats "
                "right now.")
    if kind == "reminder":
        return f"🚨 [{count}/{max_alerts}] Still open: {name}", f"{n} still have seats{at}."
    if kind == "also_open":
        return (f"🏛️ New cinema open: {name}",
                f"{place or 'One of your cinemas'} just opened bookings for the first time. {n} with seats right now.")
    if kind == "spread":
        return (f"🏛️ {'More cinemas' if len({s.get('cinema') for s in shows}) > 1 else 'New cinema'} open: {name}",
                f"Bookings just opened for the first time{at}. {n} with seats right now.")
    if kind == "new_shows":
        added = "a new show" if len(shows) == 1 else f"{len(shows)} new shows"
        return (f"🆕 {'New show' if len(shows) == 1 else 'New shows'} added: {name}",
                f"{place or 'The cinema'} added {added} (bookings there were already open).")
    if kind == "rows_back":  # rows.py: seats free next to each other in the rows the watcher picked
        return (f"🎟️ Seats in your rows: {name}",
                f"{place or 'The cinema'} has seats free in the rows you picked:")
    if kind == "now_selling":  # held.py: a show told about while every seat was held
        return (f"🎟️ Seats on sale: {name}",
                f"{place or 'The cinema'} has released the seats for a show BookTick told you about. You can book now:")
    if kind == "seats_back":
        return (f"🎟️ Seats released: {name}",
                f"{place or 'The cinema'} released seats in {plural(len(shows), 'show')} already on sale.")
    if kind == "cinema_closed":
        why = ("is sold out: every matching show there is full" if reason == "sold_out"
               else "took its shows off sale")
        return (f"⏸️ Cinema closed: {name}",
                f"{place or 'One of your cinemas'} {why}. Your other cinemas still have seats, and BookTick "
                "will tell you if this one opens again.")
    if kind == "cinema_reopened":
        return (f"🔁 Cinema reopened: {name}",
                f"{place or 'One of your cinemas'} has seats again. {n} with seats right now.")
    if kind == "more_seats":  # alerts from before these were split up
        return f"🎟️ More seats: {name}", "Seats just freed up in these shows:"
    if kind == "closed":
        why = ("Every matching show is sold out right now." if reason == "sold_out"
               else "The shows have been taken off sale for now.")
        return (f"⏸️ Bookings closed: {name}",
                f"{why} BookTick keeps watching and will tell you if they come back. Did you get tickets?")
    return f"🚨 Bookings open: {name}", f"Bookings just opened{at}. {n} with seats right now."


def send_task_notification(task, shows, place, kind="opened", count=1, max_alerts=1, reason=None, date=None, test=False,
                           cinema_url=None, note=None):
    """Send one alert to every channel on the task. Returns [(channel, ok, detail), ...].

    `place` is the cinema, or "Cinemas in <city>". `kind` is opened, reopened, reminder,
    also_open (another of its cinemas), spread (more cinemas across a city), new_shows,
    seats_back or closed; a closed alert may have no shows (when they were taken off sale).
    """
    titles = list(dict.fromkeys(s["title"] for s in shows)) or [task.get("movie_filter") or "your movie"]
    name = " / ".join(titles)
    formats = list(dict.fromkeys(str(s["format"]) for s in shows))
    movie = f"{name} ({', '.join(formats)})" if formats else name
    if test:
        headline, intro = f"🧪 Test alert from {APP_NAME}", "Your alerts work. A real alert will look like this:"
    else:
        headline, intro = wording(kind, name, shows, count, max_alerts, reason,
                                  place=cinema_short(place, task.get("city")) if place else "")
        if note:  # which seats: rows.py's "H7–H8, K12–K14"
            intro = f"{intro} {note}."
    lines = show_lines(shows, city=task.get("city"), kind=kind)
    if shows:
        links = alert_links(shows[0])
    elif cinema_url:  # about one cinema, with no shows to link (taken off sale there)
        links = [("Open cinema", query_url(cinema_url, date))]
    elif task_cinemas(task) and task.get("scope") != "city":
        links = [("Open cinema", query_url(task_cinemas(task)[0]["url"], date))]
    else:
        links = []
    open_link = links[0][1] if links else None
    buttons = [] if test else [(label, action_url(task, choice)) for label, choice in BUTTONS.get(kind, [])]
    buttons = [(label, url) for label, url in buttons if url]  # none without a public address
    page = None if test else action_url(task)
    loud = test or kind != "closed"
    results = []

    # 1. ntfy.sh: the buttons call BookTick straight from the notification.
    topic = (task.get("ntfy_topic") or "").strip()
    if topic:
        payload = {
            "topic": topic,
            "title": headline,
            "message": "\n".join([intro, f"🎬 {movie}", f"🏛️ {place}"] + ([""] + lines if lines else [])),
            "priority": 5 if loud else 3,
            "tags": ["test_tube"] if test else ["pause_button"] if kind == "closed" else ["rotating_light", "ticket"],
        }
        if open_link:
            payload["click"] = open_link  # tapping the notification opens the theatre page
        if buttons:
            payload["actions"] = [{"action": "http", "label": label, "url": url, "method": "POST", "clear": True}
                                  for label, url in buttons]
        try:
            res = requests.post("https://ntfy.sh", json=payload, headers=ntfy_headers(task), timeout=10)
            results.append(("ntfy", res.ok, "sent" if res.ok else response_error(res)))
        except Exception as e:
            results.append(("ntfy", False, str(e)))

    # 2. Telegram: a button that opens BookTick's small "Did you get tickets?" page.
    tg_token = (task.get("telegram_token") or "").strip()
    tg_chat = (task.get("telegram_chat_id") or "").strip()
    if tg_token and tg_chat:
        esc = html_lib.escape
        link_line = " · ".join(f'<a href="{esc(link, quote=True)}"><b>{esc(label)}</b></a>' for label, link in links)
        text = "\n".join(
            [f"<b>{esc(headline)}</b>", "", esc(intro), f"🎬 <b>{esc(movie)}</b>", f"🏛️ {esc(place)}"]
            + ([""] + [esc(line) for line in lines] if lines else [])
            + (["", "👉 " + link_line] if link_line else [])
        )
        body = {"chat_id": tg_chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
        if page and buttons and not shared_chat(tg_chat):
            body["reply_markup"] = {"inline_keyboard": [[{"text": "Booked it? Stop or keep watching", "url": page}]]}
        try:
            res = requests.post(f"https://api.telegram.org/bot{tg_token}/sendMessage", json=body, timeout=10)
            results.append(("Telegram", res.ok, "sent" if res.ok else response_error(res)))
        except Exception as e:
            results.append(("Telegram", False, redact(e, tg_token)))

    # 3. Discord: a link to the same page.
    discord_url = (task.get("discord_webhook") or "").strip()
    if discord_url:
        link_line = " · ".join(f"[{label}]({link})" for label, link in links)
        if page and buttons:
            link_line += f"{' · ' if link_line else ''}[Booked it? Stop or keep watching]({page})"
        embed = {
            "title": headline,
            "color": 0x6366F1 if test else BRAND_DISCORD_COLOR,
            "description": "\n".join([intro, f"**{movie}**", place] + ([""] + lines if lines else [])
                                     + (["", link_line] if link_line else [])),
            "footer": {"text": APP_NAME},
        }
        if open_link:
            embed["url"] = open_link
        content = "🧪 Test alert" if test else "@everyone 🔥 Tickets are open!" if loud else "Bookings closed"
        try:
            res = requests.post(discord_url, json={"content": content, "embeds": [embed]}, timeout=10)
            ok = res.status_code in (200, 204)
            results.append(("Discord", ok, "sent" if ok else response_error(res)))
        except Exception as e:
            # Error text can echo the webhook path, which contains its secret token.
            results.append(("Discord", False, redact(e, discord_url, urlparse(discord_url).path)))

    return results


def send_seatmap(task, show, place, png, free, total, image_link):
    """The follow-up to an opening alert: a picture of one show's seats as bookings opened.

    It's only for looking at, so tapping it opens nothing; the opening alert has the theatre link.
    """
    when = fmt_when(show.get("start"))
    title = f"🗺️ Seat map: {show.get('title', '')} · {when}"
    caption = f"{free} of {total} seats free as bookings opened. 🏛️ {place} · {show.get('format', '')}"
    results = []

    topic = (task.get("ntfy_topic") or "").strip()
    if topic and image_link:  # ntfy shows images from a link, so it needs BookTick's public address
        try:
            res = requests.post("https://ntfy.sh", json={
                "topic": topic, "title": title, "message": caption, "priority": 4, "tags": ["seat"],
                "attach": image_link, "filename": "seatmap.png",
            }, headers=ntfy_headers(task), timeout=10)
            results.append(("ntfy", res.ok, "sent" if res.ok else response_error(res)))
        except Exception as e:
            results.append(("ntfy", False, str(e)))

    tg_token = (task.get("telegram_token") or "").strip()
    tg_chat = (task.get("telegram_chat_id") or "").strip()
    if tg_token and tg_chat:
        esc = html_lib.escape
        text = f"<b>{esc(title)}</b>\n{esc(caption)}"
        try:
            res = requests.post(f"https://api.telegram.org/bot{tg_token}/sendPhoto",
                                data={"chat_id": tg_chat, "caption": text[:1024], "parse_mode": "HTML"},
                                files={"photo": ("seatmap.png", png, "image/png")}, timeout=20)
            results.append(("Telegram", res.ok, "sent" if res.ok else response_error(res)))
        except Exception as e:
            results.append(("Telegram", False, redact(e, tg_token)))

    discord_url = (task.get("discord_webhook") or "").strip()
    if discord_url:
        embed = {"title": title, "description": caption, "color": BRAND_DISCORD_COLOR,
                 "image": {"url": "attachment://seatmap.png"}, "footer": {"text": APP_NAME}}
        try:
            res = requests.post(discord_url, data={"payload_json": json.dumps({"embeds": [embed]})},
                                files={"files[0]": ("seatmap.png", png, "image/png")}, timeout=20)
            ok = res.status_code in (200, 204)
            results.append(("Discord", ok, "sent" if ok else response_error(res)))
        except Exception as e:
            results.append(("Discord", False, redact(e, discord_url, urlparse(discord_url).path)))
    return results


def send_report(task, headline, lines, link, tags=("bar_chart",)):
    """A seat tracker's end-of-day report: the main findings, and a link to the full report."""
    results = []
    topic = (task.get("ntfy_topic") or "").strip()
    if topic:
        payload = {"topic": topic, "title": headline, "priority": 3, "tags": list(tags),
                   "message": "\n".join(f"• {line}" for line in lines) + ("\n\nTap for the full report." if link else "")}
        if link:
            payload["click"] = link
        try:
            res = requests.post("https://ntfy.sh", json=payload, headers=ntfy_headers(task), timeout=10)
            results.append(("ntfy", res.ok, "sent" if res.ok else response_error(res)))
        except Exception as e:
            results.append(("ntfy", False, str(e)))

    tg_token = (task.get("telegram_token") or "").strip()
    tg_chat = (task.get("telegram_chat_id") or "").strip()
    if tg_token and tg_chat:
        esc = html_lib.escape
        text = "\n".join([f"<b>{esc(headline)}</b>", ""] + [f"• {esc(line)}" for line in lines]
                         + (["", f'👉 <a href="{esc(link, quote=True)}"><b>Full report</b></a>'] if link else []))
        try:
            res = requests.post(f"https://api.telegram.org/bot{tg_token}/sendMessage", timeout=10,
                                json={"chat_id": tg_chat, "text": text[:4000], "parse_mode": "HTML",
                                      "disable_web_page_preview": True})
            results.append(("Telegram", res.ok, "sent" if res.ok else response_error(res)))
        except Exception as e:
            results.append(("Telegram", False, redact(e, tg_token)))

    discord_url = (task.get("discord_webhook") or "").strip()
    if discord_url:
        embed = {"title": headline[:256], "color": BRAND_DISCORD_COLOR, "footer": {"text": APP_NAME},
                 "description": "\n".join(f"• {line}" for line in lines) + (f"\n\n[Full report]({link})" if link else "")}
        if link:
            embed["url"] = link
        try:
            res = requests.post(discord_url, json={"embeds": [embed]}, timeout=10)
            ok = res.status_code in (200, 204)
            results.append(("Discord", ok, "sent" if ok else response_error(res)))
        except Exception as e:
            results.append(("Discord", False, redact(e, discord_url, urlparse(discord_url).path)))
    return results


def describe_results(results):
    if not results:
        return "no alert channels set"
    return " · ".join(f"✅ {ch}" if ok else f"❌ {ch}: {detail}" for ch, ok, detail in results)


def sample_shows(url, cinema="Sample Cinema"):
    """A made-up show used by test alerts."""
    start = (now_ist() + timedelta(hours=3)).replace(minute=30, second=0, microsecond=0)
    return [{
        "title": "Test Movie", "cinema": cinema, "format": "IMAX 3D", "start": start, "audi": "",
        "avail": 120, "total": 200, "price": 450.0,
        "url": url or "https://www.district.in",
    }]
