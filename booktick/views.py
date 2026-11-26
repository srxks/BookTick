"""HTML for the page. Anything a visitor typed (names, movies, links) is escaped here."""
import html as html_lib
import json
import os
import re
import traceback
from collections import Counter
from datetime import datetime, timedelta

from . import access, catchup, channels, district, engine, feedback, release, seatmap, tracker, traffic, usage
from .alerts import cinema_short
from .rows import row_key, summary as rows_summary
from .config import (ADMIN_KEY, APP_NAME, APP_TAGLINE, AUTHOR_NAME, DATABASE_URL, GITHUB_AVATAR, GITHUB_URL,
                     NTFY_LOW_LEFT, PRIORITY_DELAY_CHOICES, SEAT_READERS,
                     BASE_FORMATS, FORMATS, MAX_CINEMAS_PER_WATCHER, MAX_RANGE_DAYS, SEATS_MIN_CHOICES, TIME_SLOTS)
from .core import (ago, date_is_past, dates_label, fmt_clock, fmt_price, formats_label, logs_for, now_ist, plural,
                   seats_min, seats_min_label, shorten, state, task_cinemas, task_dates, today_ist,
                   task_dates_label, tasks_lock, to_date, to_int)

esc = html_lib.escape

ICONS = {
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "alert": '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    "info": '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
    "zap": '<path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/>',
    "pause": '<rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/>',
    "play": '<path d="M6 3.5v17l14-8.5z"/>',
    "rotate": '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>',
    "trash": '<path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M10 11v6"/><path d="M14 11v6"/>',
    "bell": '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>',
    "send": '<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>',
    "film": '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M7 3v18M17 3v18M3 7.5h4M3 12h18M3 16.5h4M17 7.5h4M17 16.5h4"/>',
    "pin": '<path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0Z"/><circle cx="12" cy="10" r="3"/>',
    "calendar": '<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>',
    "moon": '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
    "chevron-down": '<path d="m6 9 6 6 6-6"/>',
    "edit": '<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
    "chevron-left": '<path d="m15 18-6-6 6-6"/>',
    "chevron-right": '<path d="m9 18 6-6-6-6"/>',
    "clock": '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
    "activity": '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
    "eye": '<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/>',
    "user": '<path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
    "external": '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "ticket": '<path d="M2 9a3 3 0 0 1 0 6v2a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-2a3 3 0 0 1 0-6V7a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2Z"/><path d="M13 5v2M13 17v2M13 11v2"/>',
    "lock": '<rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
    "arrow": '<path d="M5 12h14M12 5l7 7-7 7"/>',
    "seat": '<path d="M7 18v3M17 18v3"/><path d="M5 11V6a3 3 0 0 1 3-3h8a3 3 0 0 1 3 3v5"/><rect x="3" y="11" width="18" height="7" rx="2"/>',
    "link": '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
    "city": '<path d="M6 22V4a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v18Z"/><path d="M6 12H4a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h2"/><path d="M18 9h2a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-2"/><path d="M10 6h4M10 10h4M10 14h4M10 18h4"/>',
    "search": '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
    "x": '<path d="M18 6 6 18M6 6l12 12"/>',
    "phone": '<rect x="5" y="2" width="14" height="20" rx="2.5"/><path d="M12 18h.01"/>',
    "shield": '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/>',
}

GITHUB_MARK = (
    '<svg class="bt-gh-mark" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 0c4.42 0 8 3.58 8 8a8.013 '
    "8.013 0 0 1-5.45 7.59c-.4.08-.55-.17-.55-.38 0-.27.01-1.13.01-2.2 0-.75-.25-1.23-.54-1.48 1.78-.2 3.65-.88 3.65-3.95 "
    "0-.88-.31-1.59-.82-2.15.08-.2.36-1.02-.08-2.12 0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27-.68 0-1.36.09-2 .27-1.53-1.03-"
    "2.2-.82-2.2-.82-.44 1.1-.16 1.92-.08 2.12-.51.56-.82 1.28-.82 2.15 0 3.06 1.86 3.75 3.64 3.95-.23.2-.44.55-.51 1.07-.46"
    ".21-1.61.55-2.33-.66-.15-.24-.6-.83-1.23-.82-.67.01-.27.38.01.53.34.19.73.9.82 1.13.16.45.68 1.31 2.69.94 0 .67.01 1.3"
    '.01 1.49 0 .21-.15.45-.55.38A7.995 7.995 0 0 1 0 8c0-4.42 3.58-8 8-8Z"/></svg>'
)


def icon(name, cls=""):
    return f'<svg class="bt-i{" " + cls if cls else ""}" viewBox="0 0 24 24" aria-hidden="true">{ICONS[name]}</svg>'


def load_site_icons():
    """The ticket sites' own app icons (40px PNGs as data URIs), shown next to their names
    in the header. Kept as text: the Space takes plain git pushes, not binary files."""
    try:
        with open(os.path.join(os.path.dirname(__file__), "static", "site-icons.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


SITE_ICONS = load_site_icons()
# The header's ticket sites: (key, name, state label, state class).
SITES = (("district", "District", "Live", "is-live"),
         ("bms", "BookMyShow", "In progress", "is-soon"))


def sites_html():
    chips = []
    for key, name, label, cls in SITES:
        src = SITE_ICONS.get(key, "")
        img = f'<img src="{esc(src)}" alt="" width="20" height="20">' if src.startswith("data:image/") else ""
        chips.append(f'<span class="bt-site">{img}{esc(name)}<b class="{cls}">{esc(label)}</b></span>')
    return f'<div class="bt-sites" aria-label="Ticket sites">{"".join(chips)}</div>'


def logo_svg(uid, cls="bt-logo"):
    """The BookTick mark: a ticket with a tick. `uid` keeps gradient ids unique on the page.

    The xmlns is ignored inline, but without it the browser won't draw the SVG as an image
    (the favicon).
    """
    g = f"btg-{uid}"
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" class="{cls}" viewBox="0 0 48 48" aria-hidden="true">'
        f'<defs><linearGradient id="{g}" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#FF6B4A"/><stop offset="1" stop-color="#F43F7A"/></linearGradient></defs>'
        f'<rect width="48" height="48" rx="14" fill="url(#{g})"/>'
        '<path d="M13 14h22a3 3 0 0 1 3 3v3a4 4 0 0 0 0 8v3a3 3 0 0 1-3 3H13a3 3 0 0 1-3-3v-3a4 4 0 0 0 0-8v-3a3 3 0 0 1 3-3Z" fill="#fff"/>'
        f'<path d="M18 24.5l4 4 8-8.5" fill="none" stroke="url(#{g})" stroke-width="3.4" stroke-linecap="round" stroke-linejoin="round"/>'
        "</svg>"
    )


def safe_href(url):
    """Only plain web links go into href attributes."""
    url = str(url or "").strip()
    return esc(url, quote=True) if re.match(r"^https?://", url, re.I) else None


def callout(tone, title, body="", icon_name=None):
    """A coloured message box. `title` and `body` are HTML, so escape user text first."""
    icon_name = icon_name or {"ok": "check", "err": "alert", "warn": "alert", "info": "info", "hot": "zap"}[tone]
    body_html = f'<div class="bt-callout-body">{body}</div>' if body else ""
    return (f'<div class="bt-callout {tone}" role="status">{icon(icon_name)}'
            f'<div><div class="bt-callout-title">{title}</div>{body_html}</div></div>')


TELEGRAM_STEPS = (
    '<ol class="bt-hint bt-steps-mini">'
    '<li>In Telegram, open <a href="https://t.me/BotFather" target="_blank" rel="noopener noreferrer"><b>@BotFather</b></a> '
    "and send <code>/newbot</code>. Give it any name, then a username ending in <code>bot</code> "
    "(like <code>arun_tickets_bot</code>).</li>"
    "<li>It replies with a <b>token</b> like <code>123456789:AAH…</code>. Paste it in <b>Bot token</b>.</li>"
    "<li>Tap the link to your new bot in that reply and press <b>Start</b>. A bot can only message you after you do.</li>"
    '<li>Open <a href="https://t.me/userinfobot" target="_blank" rel="noopener noreferrer"><b>@userinfobot</b></a> '
    "and press <b>Start</b>. The number it replies with (<b>Id</b>) is your <b>Chat ID</b>.</li>"
    "<li>Tap <b>Send test alert</b> below and check it arrives.</li>"
    "</ol>"
)
NTFY_NOTE = ('<p class="bt-hint bt-hint-end">Just your topic: BookTick sets up a free ntfy account for you when you send a test or '
             "save, so your alerts always get through.</p>")
# A line static/ntfy_connect.js fills in while it sets ntfy up ("Setting up ntfy for you…").
NTFY_CONNECT = '<p class="bt-ntfy-status" data-bt-ntfy-status aria-live="polite"></p>'


def phone_tip_html(test_button_id, app="ntfy"):
    """Under the alert app's fields: phones can hold alerts back to save battery, so send a test
    first. Its link presses the form's own Send test alert button (see data-bt-press in app.js)."""
    sound = " Open your bot's chat → its name → Notifications to pick a loud sound." if app == "Telegram" else ""
    # ntfy's Android app can keep a connection open for a topic, so alerts arrive the moment
    # they're sent even when the phone is idle (a little more battery, and an always-on notification).
    instant = ("<br><b>Fastest on Android:</b> tick <b>Instant delivery</b> when you subscribe (or open the topic "
               "→ ⋮). A bit more battery, but no delay." if app == "ntfy" else "")
    return callout(
        "info", "Phones can mute alerts to save battery",
        f"<b>Android:</b> Settings → Apps → {app} → Battery → Unrestricted{instant}<br>"
        f"<b>iPhone:</b> Settings → Notifications → {app} → Allow, and let it through Focus.{sound}<br>"
        f'<button type="button" class="bt-link bt-tip-test" data-bt-press="{test_button_id}">'
        f'Send a test alert first{icon("arrow")}</button> and check it pops up.',
        icon_name="phone",
    ).replace('class="bt-callout info"', 'class="bt-callout info bt-tip"', 1)


def hint(text):
    return f'<div class="bt-hint-line">{icon("info")}<span>{text}</span></div>'


def step_head(badge, title, sub):
    return (f'<div class="bt-step-head"><span class="bt-step-num">{badge}</span>'
            f'<div><h3>{title}</h3><p>{sub}</p></div></div>')


def watcher_title(task):
    return task.get("movie_filter") or "Any movie"


# --- Loading placeholders -----------------------------------------------------
# Shown until the page-load calls fill in the real content, so the boxes never sit there
# with stale numbers from when the server started.
def skel(width, cls=""):
    return f'<span class="bt-skel{" " + cls if cls else ""}" style="width:{width}"></span>'


def status_skeleton():
    tile = (f'<div class="bt-stat">{skel("40px", "bt-skel-icon")}<div class="bt-stat-body">'
            f'{skel("44%", "bt-skel-label")}{skel("58%", "bt-skel-value")}{skel("76%", "bt-skel-sub")}</div></div>')
    return f'<div class="bt-stats bt-loading" aria-busy="true" aria-label="Loading">{tile * 4}</div>'


def watchers_skeleton():
    card = (
        '<div class="bt-card bt-loading">'
        f'<div class="bt-card-head">{skel("84px", "bt-skel-pill")}{skel("64px")}</div>'
        f'<div>{skel("72%", "bt-skel-title")}{skel("54%")}</div>'
        f'<div class="bt-tags">{skel("74px", "bt-skel-tag")}{skel("96px", "bt-skel-tag")}</div>'
        f'{skel("100%", "bt-skel-block")}'
        f'<div class="bt-actions">{skel("auto", "bt-skel-btn bt-skel-grow")}{skel("72px", "bt-skel-btn")}{skel("80px", "bt-skel-btn")}</div>'
        "</div>"
    )
    chips = "".join(skel(w, "bt-skel-chip") for w in ("64px", "100px", "88px", "92px"))
    return (f'<div class="bt-watchers" aria-busy="true" aria-label="Loading watchers">'
            f'<div class="bt-toolbar"><div class="bt-chips">{chips}</div></div>'
            f'<div class="bt-grid">{card * 3}</div></div>')


def logs_skeleton():
    rows = "".join(f'<li class="bt-log-row">{skel("96px")}{skel(w)}</li>' for w in ("62%", "48%", "70%", "40%", "56%", "66%"))
    return f'<ol class="bt-log-list bt-loading" aria-busy="true" aria-label="Loading activity">{rows}</ol>'


# --- Show date ----------------------------------------------------------------
def date_picker_html(value):
    """The show-date field: a button that opens a month calendar (BookTick.date in app.js).

    The script draws the days and writes the pick into a hidden textbox (#bt-date), which
    is what the Python handlers read.
    """
    weekdays = "".join(f"<span>{d}</span>" for d in ("Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"))
    return f"""
<div class="bt-date">
  <span class="bt-field-label" id="bt-date-label">Show date</span>
  <span class="bt-field-info">One day, or up to {MAX_RANGE_DAYS} in a row. Times are IST.</span>
  <button type="button" class="bt-date-trigger" aria-haspopup="dialog" aria-expanded="false"
          aria-labelledby="bt-date-label bt-date-value">
    {icon("calendar")}<span class="bt-date-value" id="bt-date-value">{esc(dates_label(value))}</span>{icon("chevron-down")}
  </button>
  <div class="bt-cal" role="dialog" aria-label="Choose show dates" hidden>
    <div class="bt-cal-mode" role="group" aria-label="How many days">
      <button type="button" data-cal-mode="day" aria-pressed="true">One day</button>
      <button type="button" data-cal-mode="range" aria-pressed="false">A few days</button>
    </div>
    <div class="bt-cal-head">
      <button type="button" class="bt-cal-nav" data-cal-nav="-1" aria-label="Previous month">{icon("chevron-left")}</button>
      <b class="bt-cal-title" aria-live="polite"></b>
      <button type="button" class="bt-cal-nav" data-cal-nav="1" aria-label="Next month">{icon("chevron-right")}</button>
    </div>
    <div class="bt-cal-week" aria-hidden="true">{weekdays}</div>
    <div class="bt-cal-days"></div>
    <p class="bt-cal-hint" aria-live="polite"></p>
    <div class="bt-cal-quick"></div>
  </div>
</div>"""


# --- Movie picker ---------------------------------------------------------------
def movie_picker_html():
    """The movie field: picks as poster chips, and a panel of posters (BookTick.movies in app.js).

    The script draws the posters from the catalog Python sends (#bt-movie-catalog) and writes
    the picks, as a JSON list of names, into a hidden textbox (#bt-movie-value).
    """
    return f"""
<div class="bt-mp">
  <span class="bt-field-label" id="bt-mp-label">Movie</span>
  <span class="bt-field-info">Pick from what's showing or coming soon. Pick more than one and each gets its own watcher.</span>
  <div class="bt-mp-picked" aria-live="polite"></div>
  <div class="bt-mp-panel" role="dialog" aria-labelledby="bt-mp-label" hidden>
    <label class="bt-mp-search">{icon("search")}<input type="search" autocomplete="off" spellcheck="false"
      placeholder="Search movies" aria-label="Search movies"></label>
    <div class="bt-mp-tabs" role="tablist">
      <button type="button" role="tab" data-mp-tab="now">Now showing<b></b></button>
      <button type="button" role="tab" data-mp-tab="soon">Coming soon<b></b></button>
    </div>
    <div class="bt-mp-langs" role="group" aria-label="Language"></div>
    <div class="bt-mp-grid" role="listbox" aria-multiselectable="true" aria-label="Movies"></div>
    <div class="bt-mp-foot">
      <button type="button" class="bt-btn bt-mp-custom" hidden></button>
      <button type="button" class="bt-btn primary bt-mp-done">Done</button>
    </div>
  </div>
</div>"""


def city_formats(directory):
    """The format chips for a city: the usual ones, then the screen features its cinemas are named
    for (in Chennai: Laser, 4K, Dolby Atmos, PLF), most common first."""
    names = " | ".join(c["name"] for c in (directory or {}).get("cinemas") or []).upper()
    found = Counter()
    for label, words, _ in FORMATS:
        if label not in BASE_FORMATS:
            n = sum(len(re.findall(rf"(?<![A-Z0-9]){re.escape(w)}(?![A-Z0-9])", names)) for w in words)
            if n:
                found[label] = n
    return BASE_FORMATS + [label for label, _ in found.most_common()]


def format_picker_html():
    """The format field: "Any format" (the default) or chips to tick (BookTick.formats in app.js).

    The script writes the picks into #bt-formats-value as a JSON list; [] means any format.
    """
    return f"""
<div class="bt-fmt" data-choices="{esc(json.dumps(BASE_FORMATS))}">
  <span class="bt-field-label" id="bt-fmt-label">Format</span>
  <span class="bt-field-info">Any format, or tick the ones you'd watch. Screen features come from your city's cinemas.</span>
  <div class="bt-fmt-chips" role="group" aria-labelledby="bt-fmt-label"></div>
</div>"""


def cinema_picker_html():
    """The cinemas field: picks as chips, and a searchable list (BookTick.cinemas in app.js).

    The script fills it from #bt-cinema-catalog and writes the picks into #bt-cinema-value as a
    JSON list of cinema links, with "city:<city>" first for anywhere in the city.
    """
    return f"""
<div class="bt-cp" data-max="{MAX_CINEMAS_PER_WATCHER}">
  <span class="bt-field-label" id="bt-cp-label">Where</span>
  <span class="bt-field-info">Pick up to {MAX_CINEMAS_PER_WATCHER} cinemas, anywhere in the city, or both. Whichever opens first, you hear.</span>
  <div class="bt-cp-picked" aria-live="polite"></div>
  <div class="bt-cp-panel" role="dialog" aria-labelledby="bt-cp-label" hidden>
    <label class="bt-mp-search">{icon("search")}<input type="search" autocomplete="off" spellcheck="false"
      placeholder="Search cinemas or areas" aria-label="Search cinemas"></label>
    <button type="button" class="bt-cp-anywhere"></button>
    <div class="bt-cp-list" role="listbox" aria-multiselectable="true" aria-label="Cinemas"></div>
    <div class="bt-mp-foot"><span class="bt-cp-count"></span>
      <button type="button" class="bt-btn primary bt-cp-done">Done</button></div>
  </div>
</div>"""


def release_label(day):
    """'Today', 'Tomorrow', 'Fri 18 Dec', or 'Date TBA'."""
    if not day:
        return "Date TBA"
    if day <= today_ist():
        return "Out now"
    if day == str(now_ist().date() + timedelta(days=1)):
        return "Tomorrow"
    return datetime.strptime(day, "%Y-%m-%d").strftime("%a %d %b")


def movie_catalog(movies, here=()):
    """What the movie picker shows, as JSON: this cinema's movies, everything showing in the city
    (newest first), and every movie coming soon: soonest first, then those with no date yet, then
    those already out elsewhere but not here. With posters and languages."""
    now = sorted(movies, key=lambda m: m.get("released") or "", reverse=True)
    showing = {m["name"].lower() for m in now}
    today = today_ist()
    try:
        soon = [m for m in district.upcoming_movies() if m["name"].lower() not in showing]
    except Exception:
        soon = []
    soon.sort(key=lambda m: (0, m["released"]) if m.get("released") and m["released"] > today
              else (1, m["name"].lower()) if not m.get("released") else (2, m["released"]))
    # The city's own languages first (what's showing there most), then the rest.
    here_langs = Counter(lang for m in now for lang in m["langs"])
    later = Counter(lang for m in soon for lang in m["langs"])
    langs = [lang for lang, _ in here_langs.most_common()] + [lang for lang, _ in later.most_common() if lang not in here_langs]

    def card(m, coming=False):
        out = {"n": m["name"], "p": m.get("poster"), "l": m["langs"], "g": m.get("genres") or [], "c": m.get("censor")}
        if coming:
            out["w"] = release_label(m.get("released"))
        return out

    return json.dumps({"here": list(here), "now": [card(m) for m in now], "soon": [card(m, True) for m in soon],
                       "langs": langs}, separators=(",", ":"), ensure_ascii=False)


# ---------------------------------------------------------------------------
# Page sections
# ---------------------------------------------------------------------------
def moved_html(url):
    """Above the header once the website is live (config.WEBSITE_URL): one tap opens it. The page
    script (app.js) adds this browser's key and ntfy key to the link, so its watchers come along."""
    if not url or not re.match(r"^https://", url, re.I):
        return ""
    host = re.sub(r"^https://(www\.)?", "", url, flags=re.I).split("/")[0]
    return (f'<div class="bt-moved" role="region" aria-label="{APP_NAME} has moved">{icon("zap")}'
            f'<div><b>{APP_NAME} has a new home: {esc(host)}</b>'
            "<span>Same watchers, same alerts, on a faster page. Open it from here once and your watchers come "
            "with you.</span></div>"
            f'<a class="bt-btn primary" href="{esc(url)}/" target="_blank" rel="noopener" data-bt-moved>'
            f'<span>Open the new {APP_NAME}</span>{icon("arrow")}</a></div>')


def header_html():
    return f"""
<header class="bt-hero">
  <div class="bt-brand">
    {logo_svg("hero")}
    <div>
      <div class="bt-wordmark">Book<span>Tick</span></div>
      <p class="bt-tagline">{APP_TAGLINE}</p>
      {sites_html()}
    </div>
  </div>
  <div class="bt-hero-side">
    <button type="button" class="bt-howto" data-bt-goto="guide" title="How to use BookTick">
      {icon("info")}<span>How to use</span>
    </button>
    <button type="button" class="bt-theme" data-bt-theme aria-label="Switch between light and dark mode" title="Light / dark mode">
      {icon("moon", "bt-i-moon")}{icon("sun", "bt-i-sun")}
    </button>
    <a class="bt-gh" href="{GITHUB_URL}" target="_blank" rel="noopener noreferrer" title="{AUTHOR_NAME} on GitHub">
      <img src="{GITHUB_AVATAR}" alt="" width="36" height="36">
      <span class="bt-gh-text"><small>Made by</small><b>{AUTHOR_NAME}</b></span>
      {GITHUB_MARK}
    </a>
  </div>
</header>"""


def footer_html():
    return f"""
<div class="bt-footer">
  <div class="bt-footer-brand">{logo_svg("foot", "bt-logo-sm")}<b>{APP_NAME}</b><span>Movie ticket alerts for District</span></div>
  <p class="bt-footer-note">{APP_NAME} is an independent project and isn't affiliated with District or Zomato. All times are IST.</p>
</div>"""


RESTART_TIP = (
    "Watchers are saved, so a restart doesn't lose them. But checking stops while this Space sleeps, "
    "which happens after a long time without visitors. If you're waiting days, check back now and then."
    if DATABASE_URL else
    "Watchers are wiped when this Space restarts or goes to sleep after a long time without visitors. "
    "If you're waiting days, check back now and then."
)

def about_html():
    return f"""
<div class="bt-about">
  {logo_svg("about", "bt-logo-md")}
  <h3>About {APP_NAME}</h3>
  <p>{APP_NAME} keeps an eye on District cinema pages and pings your phone the moment seats open for the show you want.</p>
</div>"""


def status_html(session):
    session = session or {}
    admin = bool(session.get("admin"))
    tasks = [t for _, t in access.visible_tasks(session)]
    watching = sum(1 for t in tasks if t.get("status") == "Active")
    alerts = sum(to_int(t.get("alert_count")) or 0 for t in tasks)
    running = not state["paused"]
    blocked_for = engine.health()["blocked_for"]
    last = state["last_check_time"]
    if last:
        last_value, last_sub = fmt_clock(last), f"IST · {ago(last.timestamp())}"
    else:
        last_value, last_sub = "—", "No checks yet"

    if running and blocked_for:
        engine_value = '<span class="bt-live off"></span>Waiting'
        engine_sub = f"District asked us to slow down · back in {max(1, blocked_for // 60)} min"
    else:
        engine_value = (f'<span class="bt-live {"on" if running else "off"}"></span>'
                        f'{"Running" if running else "Paused"}')
        pages = engine.health().get("pages") or 0
        engine_sub = (f"{plural(pages, 'District page')} every {state['interval_sec']} s" if pages
                      else f"Every {state['interval_sec']} s")
    toggle = ""
    if admin:
        toggle = (f'<button type="button" class="bt-mini" data-bt-action="engine" '
                  f'title="{"Pause" if running else "Resume"} checking for every watcher">'
                  f'{icon("pause" if running else "play")}{"Pause" if running else "Resume"}</button>')
    scope = "in total" if admin else "of yours"
    tiles = [
        ("activity", "brand", "Engine", engine_value, engine_sub, toggle),
        ("eye", "ok", "Watching", str(watching), f"{plural(len(tasks), 'watcher')} {scope}", ""),
        ("bell", "hot", "Alerts sent", str(alerts), "Across all watchers" if admin else "Across your watchers", ""),
        ("clock", "info", "Last check", last_value, last_sub, ""),
    ]
    body = "".join(
        f'<div class="bt-stat"><div class="bt-stat-icon tone-{tone}">{icon(ic)}</div>'
        f'<div class="bt-stat-body"><div class="bt-stat-label">{label}</div>'
        f'<div class="bt-stat-value">{value}</div><div class="bt-stat-sub">{sub}</div></div>{extra}</div>'
        for ic, tone, label, value, sub, extra in tiles
    )
    return f'<div class="bt-stats">{body}</div>'


# --- Watcher cards ------------------------------------------------------------
# Where bookings stand for a watcher that's still going: (text, tone).
PHASES = {
    "waiting": ("Waiting for bookings to open", ""),
    "open": ("Bookings are open", "open"),
    "closed": ("Closed again · still watching", "closed"),
}

STATUS_META = {
    "Active": ("Watching", "active", "Active"),
    "Paused": ("Paused", "paused", "Paused"),
    "Done": ("Alerted", "done", "finished"),
    "Expired": ("Date passed", "expired", "finished"),
}
FILTERS = [("all", "All"), ("Active", "Watching"), ("Paused", "Paused"), ("finished", "Finished")]
EMPTY_FILTER_TEXT = {
    "Active": "No watcher is checking right now.",
    "Paused": "No paused watchers.",
    "finished": "No watcher has finished yet.",
}


def action_button(action, task_id, label, icon_name, kind="", title=None, confirm=None, what="watcher"):
    attrs = f'data-bt-action="{action}" data-bt-id="{esc(task_id)}" title="{esc(title or label)}"'
    if confirm:
        attrs += (f' data-bt-confirm="{esc(confirm)}" data-bt-confirm-title="Delete this {what}?"'
                  f' data-bt-confirm-ok="Delete"')
    return f'<button type="button" class="bt-btn {kind}" {attrs}>{icon(icon_name)}<span>{label}</span></button>'


def channel_names(task):
    return [n for n, key in (("ntfy", "ntfy_topic"), ("Telegram", "telegram_chat_id"), ("Discord", "discord_webhook"))
            if task.get(key)]


def channel_chips(task, detailed=False):
    """The watcher's alert channels. Its owner and admins also see where each one goes: the ntfy
    topic and Telegram chat in full, but only the end of a Discord webhook and never a bot token,
    since those would let anyone send messages through them."""
    chips = channel_chip_list(task, detailed)
    return "".join(chips) if chips else '<span class="bt-chan none">No alert channel</span>'


def channel_chip_list(task, detailed=False):
    names = channel_names(task)
    broken = task.get("channel_problems") or {}
    cls = lambda n: "bt-chan broken" if n in broken else "bt-chan"  # noqa: E731
    if not detailed:
        return [f'<span class="{cls(n)}">{n}</span>' for n in names]
    where = {
        "ntfy": task.get("ntfy_topic") or "",
        "Telegram": f"chat {task.get('telegram_chat_id') or ''}",
        "Discord": f"webhook …{str(task.get('discord_webhook') or '')[-4:]}",
    }
    return [f'<span class="{cls(n)}">{n} · <code>{esc(where[n])}</code></span>' for n in names]


def channel_problems_html(task):
    """On a watcher's card: each of its channels that can't reach its person, and why (channels.py)."""
    broken = dict(task.get("channel_problems") or {})
    if task.get("ntfy_key_dead") and task.get("ntfy_topic"):
        broken["ntfy"] = {"why": "its connection expired. Opening BookTick on the phone or browser you set it up "
                                 "on reconnects it by itself"}
    if not broken:
        return ""
    lines = "".join(f'<li><b>{esc(channel)} isn&#39;t reaching you:</b> {esc(p.get("why") or "it was refused")}.</li>'
                    for channel, p in broken.items())
    return (f'<div class="bt-chan-problem" role="alert">{icon("alert")}<div><ul>{lines}</ul>'
            '<span>Tap <b>Edit</b> to fix it, then <b>Send test alert</b>.</span></div></div>')


def slots_label(slots):
    names = [label for key, label, _, _ in TIME_SLOTS if key in (slots or [])]
    return ", ".join(names) if names and len(names) < len(TIME_SLOTS) else ""


def place_html(task):
    """Where a watcher (or seat tracker) looks, on one line: the city, or its cinema, linked."""
    if task.get("scope") == "city":
        return f'{icon("city")}<span>Any cinema in {esc(district.city_label(task.get("city")))}</span>'
    cinemas = task_cinemas(task)  # watchers keep a list now; trackers and older watchers, cinema_url
    first = cinemas[0] if cinemas else {"url": task.get("cinema_url") or "", "name": task.get("cinema_name")}
    cinema = esc(shorten(engine.cinema_label(first), 52))
    href = safe_href(first.get("url"))
    inner = f'<a href="{href}" target="_blank" rel="noopener noreferrer">{cinema}{icon("external")}</a>' if href else cinema
    return f'{icon("pin")}{inner}'


CINEMA_STATES = {
    "open": ("open", lambda n: f"Open · {plural(n, 'show')}"),
    "soldout": ("soldout", lambda n: "Sold out"),
    "waiting": ("", lambda n: "Waiting"),
    "offsale": ("soldout", lambda n: "Off sale"),
    "unchecked": ("", lambda n: "Not checked yet"),
}


def cinemas_html(task_id, t, live):
    """Where a watcher looks. With several cinemas, one line each and where bookings stand there;
    a city-wide watcher lists the cinemas it also follows under the city."""
    cinemas = task_cinemas(t)
    city = t.get("scope") == "city"
    place = f'<div class="bt-card-cinema">{place_html(t)}</div>'
    if city and not cinemas:
        return place
    if len(cinemas) < 2 and not city:
        return place
    statuses = engine.cinema_statuses(task_id) if live else [
        (engine.cinema_label(c), c["url"], None, 0) for c in cinemas]
    rows = []
    for name, url, status, shows in statuses:
        tone, text = CINEMA_STATES.get(status, ("", lambda n: ""))
        href = safe_href(url)
        label = esc(shorten(name, 48))
        link = f'<a href="{href}" target="_blank" rel="noopener noreferrer">{label}</a>' if href else label
        state_html = f'<span class="bt-cstate">{esc(text(shows))}</span>' if status else ""
        rows.append(f'<li class="{tone}"><span class="bt-cdot"></span>{link}{state_html}</li>')
    listed = f'<ul class="bt-cinemas">{"".join(rows)}</ul>'
    if not city:
        return f'<div class="bt-cinemas-note">{plural(len(cinemas), "cinema")} · you hear as each one opens</div>{listed}'
    return (f'{place}<div class="bt-cinemas-note">Plus its own alert when '
            f'{"this cinema opens" if len(cinemas) == 1 else "each of these opens"}</div>{listed}')


CITY_OPEN_SHOWN = 5  # cinemas a city-wide watcher's card lists before "N more cinemas"


def clock_at(ts):
    """'11:42 PM' today, else 'Mon 16 Nov · 11:42 PM' (IST)."""
    when = datetime.fromtimestamp(float(ts), now_ist().tzinfo)
    return ("" if when.date() == now_ist().date() else when.strftime("%a %d %b · ")) + fmt_clock(when)


def city_open_html(task_id, t):
    """A city-wide watcher's cinemas with seats right now, newest to open first, each linked to its
    page. The ones that opened after its first alert say when."""
    rows = engine.city_open(task_id)
    if not rows:
        return ""
    first_seen = min((at for _, _, _, at in rows if at), default=0)  # the first alert's cinemas

    def line(row):
        name, url, shows, at = row
        label = esc(shorten(cinema_short(name, t.get("city")), 60))
        href = safe_href(url)
        link = f'<a href="{href}" target="_blank" rel="noopener noreferrer">{label}</a>' if href else label
        since = f" · {clock_at(at)}" if at > first_seen else ""
        return f'<li class="open"><span class="bt-cdot"></span>{link}<span class="bt-cstate">{plural(shows, "show")}{since}</span></li>'

    first, rest = rows[:CITY_OPEN_SHOWN], rows[CITY_OPEN_SHOWN:]
    out = (f'<div class="bt-cinemas-note">Open now at {plural(len(rows), "cinema")}</div>'
           f'<ul class="bt-cinemas">{"".join(line(r) for r in first)}</ul>')
    if rest:
        out += (f'<details class="bt-more-cinemas"><summary>{plural(len(rest), "more cinema")}</summary>'
                f'<ul class="bt-cinemas">{"".join(line(r) for r in rest)}</ul></details>')
    return f'<div class="bt-city-open">{out}</div>'


ALERT_NAMES = {"opened": "Bookings open", "reopened": "Reopened", "reminder": "Reminder", "more_seats": "More seats",
               "also_open": "New cinema open", "spread": "More cinemas open", "new_shows": "New shows",
               "seats_back": "Seats released", "closed": "Closed", "cinema_closed": "Cinema closed",
               "cinema_reopened": "Cinema reopened", "catchup": "Missed alert, sent again",
               "rows_back": "Seats in your rows", "now_selling": "Seats on sale"}


def screens_name(names):
    """'Screen 1', 'Screens 5 & 6', 'Screens 2, 3 & 4'."""
    titles = [str(n).title() for n in names]
    if len(titles) == 1:
        return titles[0]
    words = [t.rsplit(" ", 1) for t in titles]
    if all(len(w) == 2 and w[0] == words[0][0] for w in words):
        titles = [f"{words[0][0]}s {words[0][1]}"] + [w[1] for w in words[1:]]
    return ", ".join(titles[:-1]) + " & " + titles[-1]


def rows_map_html(sections):
    """One screen drawn small: its rows top to bottom, seats as bars (an aisle splits them), the
    screen at the bottom."""
    width = max((c for _, lines in sections for _, cols in lines for c in cols), default=1) or 1
    lines = []
    for section, rows in sections:
        if section and len(sections) > 1:
            lines.append(f'<div class="bt-rows-sec">{esc(section)}</div>')
        for row, cols in rows:
            bars, start, prev = [], None, None
            for c in sorted(cols) + [None]:
                if start is not None and (c is None or c != prev + 1):
                    bars.append(f'<i style="left:{(start - 1) / width * 100:.2f}%;width:{(prev - start + 1) / width * 100:.2f}%"></i>')
                    start = None
                if c is not None and start is None:
                    start = c
                prev = c
            lines.append(f'<div class="bt-rows-line" data-row="{esc(row)}"><b>{esc(row)}</b>'
                         f'<span class="bt-rows-seats">{"".join(bars)}</span></div>')
    return f'<div class="bt-rows-map">{"".join(lines)}<div class="bt-rows-screenbar">Screen this way</div></div>'


def rows_picker_html(cinema, cinema_id, screens, span=None):
    """The form's row picker: one "from row / to row" for every screen, then the screens drawn
    small, one at a time behind tabs (screens laid out the same share one). static/app.js lights
    up the rows picked on each and keeps #bt-rows-value up to date."""
    groups = {}
    for s in screens:
        readable = bool(s.get("sections")) and not s.get("error")
        # Screens with the same rows pick the same way, so they share a tab (the first one's map)
        key = (json.dumps([[name, [row for row, _ in lines]] for name, lines in s["sections"]]) if readable
               else "error:" + s["screen"])
        g = groups.setdefault(key, {"screens": [], "formats": [], "sections": s.get("sections"),
                                    "error": None if readable else s.get("error") or "no seats"})
        g["screens"].append(s["screen"])
        g["formats"] += [f for f in s.get("formats") or [] if f not in g["formats"]]
    labels = sorted({row for s in screens if not s.get("error") for _, lines in s.get("sections") or []
                     for row, _ in lines}, key=row_key)
    first, last = (list(span) + ["", ""])[:2] if span else ("", "")

    def options(chosen):
        return '<option value="">–</option>' + "".join(
            f'<option value="{esc(r)}"{" selected" if r == chosen else ""}>{esc(r)}</option>' for r in labels)
    tabs, cards = [], []
    for i, g in enumerate(groups.values()):
        name, kinds = screens_name(g["screens"]), " · ".join(g["formats"])
        on, off = i == 0, bool(g["error"])
        tabs.append(f'<button type="button" class="bt-rows-tab{" is-on" if on else ""}{" is-off" if off else ""}" '
                    f'role="tab" aria-selected="{"true" if on else "false"}" data-bt-rows-tab="{i}">'
                    f'{esc(name)}<small>{esc(kinds)}</small></button>')
        body = (hint("Couldn&#39;t read this screen: " + esc(g["error"])) if off
                else '<p class="bt-rows-here"></p>' + rows_map_html(g["sections"]))
        cards.append(f'<div class="bt-rows-screen{" is-off" if off else ""}" role="tabpanel" data-bt-rows-card="{i}" '
                     f'data-screens="{esc(json.dumps(g["screens"]))}"{"" if on else " hidden"}>'
                     f'<div class="bt-rows-head"><b>{esc(name)}</b><span>{esc(kinds)}</span></div>{body}</div>')
    many = len(groups) > 1
    where = "every screen here" if many else screens_name([s["screen"] for s in screens]) if screens else "this screen"
    tip = "; tap a screen to see where they are" if many else ""
    return (f'<div class="bt-rows" data-cinema="{esc(cinema_id)}">'
            f'<p class="bt-hint">{esc(cinema)}: pick the rows you&#39;d sit in. They count on {esc(where)}{tip}.</p>'
            f'<div class="bt-rows-pick"><label>From row <select data-bt-rows-from aria-label="From row">{options(first)}'
            f'</select></label><label>to <select data-bt-rows-to aria-label="To row">{options(last)}</select></label></div>'
            + (f'<div class="bt-rows-tabs" role="tablist">{"".join(tabs)}</div>' if many else "")
            + "".join(cards) + "</div>")


def sent_html(t, phase, tone, sent):
    """Where bookings stand and how many alerts went out; tap it for the alerts themselves."""
    row = f'<span>{esc(phase)}</span><b>{plural(sent, "alert")} sent'
    log = [r for r in (t.get("alert_log") or []) if isinstance(r, dict) and r.get("ts")]
    if not log:
        return f'<div class="bt-phase {tone}">{row}</b></div>'
    items = []
    for r in reversed(log):
        place = esc(shorten(r.get("place") or "", 60))
        href = safe_href(r.get("link"))
        if href:
            place = f'<a href="{href}" target="_blank" rel="noopener noreferrer">{place}{icon("external")}</a>'
        shows = f" · {plural(to_int(r.get('shows')) or 0, 'show')}" if r.get("shows") else ""
        failed = '<em class="bt-sent-fail">didn\'t go through</em>' if r.get("ok") is False else ""
        what = ALERT_NAMES.get(r.get("kind"), "Alert")
        if r.get("kind") == "spread" and r.get("cinemas") == 1:
            what = "New cinema open"
        if r.get("kind") in ("closed", "cinema_closed") and r.get("reason"):
            what += " (sold out)" if r["reason"] == "sold_out" else " (off sale)"
        items.append(f'<li><time>{esc(clock_at(r["ts"]))}</time><span><b>{esc(what)}'
                     f'</b> · {place}{shows}{failed}</span></li>')
    if sent > len(log):
        items.append('<li class="bt-sent-older"><span>Older alerts aren\'t listed.</span></li>')
    return (f'<details class="bt-sent"><summary class="bt-phase {tone}">{row}{icon("chevron-down", "bt-sent-chev")}</b>'
            f'</summary><ol class="bt-sent-list">{"".join(items)}</ol></details>')


def poster_html(name, cls="bt-card-poster"):
    poster = safe_href(district.poster_for(name)) if name else None
    return f'<span class="{cls}"><img src="{poster}" alt="" loading="lazy" decoding="async"></span>' if poster else ""


def seatmap_link(task):
    """A link to the seat map taken when bookings last opened, while the image is still kept."""
    image_id = task.get("seatmap_id")
    if not image_id or not seatmap.image(image_id):
        return ""
    return (f'<a class="bt-seatmap" href="/seatmap/{esc(image_id)}.png" target="_blank" rel="noopener noreferrer">'
            f'{icon("seat")}Seat map when bookings opened · {esc(task.get("seatmap_at") or "")}{icon("external")}</a>')


def seats_min_html(task_id, t):
    """The card's "Seats released alerts" choice: picking another saves it straight away."""
    n = seats_min(t)
    choices = list(SEATS_MIN_CHOICES)
    if n not in {v for _, v in choices}:  # a number set on the form's slider, in its place in the list (Off stays last)
        choices = sorted(choices + [(seats_min_label(n), n)], key=lambda c: (c[1] == 0, c[1]))
    options = "".join(f'<option value="{v}"{" selected" if v == n else ""}>{esc(label)}</option>' for label, v in choices)
    return (f'<label class="bt-seatsmin" title="A show already on sale that gets this many seats back sends an alert">'
            f'{icon("seat")}<span>Seats released alerts</span>'
            f'<span class="bt-seatsmin-pick"><select data-bt-pick="seats" data-bt-id="{esc(task_id)}">{options}</select>'
            f'{icon("chevron-down")}</span></label>')


def admin_meta(task_id, task):
    """For admins: when the watcher was added, its id (the same one the database uses), and the
    priority switch for its person."""
    added = f"Added {esc(task.get('created_at') or '')} · " if task.get("created_at") else ""
    star = ""
    if task.get("owner") and not tracker.is_tracker(task):
        star = (f' · <button type="button" class="bt-link" data-bt-action="priority" data-bt-id="{esc(task_id)}" '
                f'title="Priority people are alerted first; everyone else waits the head start set in Settings">'
                f'{"⭐ Priority person · stop" if task.get("priority") else "☆ Make priority person"}</button>')
    return f'<div class="bt-admin-meta">{added}Watcher <code>{esc(task_id)}</code>{star}</div>'


_card_errors = set()  # watchers whose card failed, so the error is printed once, not on every refresh


def watcher_card(task_id, t, session):
    """A watcher's card. One that can't be drawn gets a plain stand-in, so it never takes the
    whole Watchers tab (and the page load with it) down."""
    try:
        return full_watcher_card(task_id, t, session)
    except Exception:
        if task_id not in _card_errors:
            _card_errors.add(task_id)
            traceback.print_exc()
        return (f'<article class="bt-card" data-status="{esc(str(t.get("status", "")))}" data-group="Active">'
                f'<h3 class="bt-card-title">{esc(watcher_title(t))}</h3>'
                f'{hint("This watcher&#39;s details couldn&#39;t be shown right now. It&#39;s still being checked.")}</article>')


def ntfy_low(t):
    """Is this watcher's own ntfy key nearly used up today (NTFY_LOW_LEFT or fewer left)?"""
    info = catchup.key_allowance(t.get("ntfy_token")) if t.get("ntfy_token") else None
    left = (info or {}).get("left")
    return left is not None and left <= NTFY_LOW_LEFT


def your_ntfy_rows(session):
    """[(label, value)] for Settings: what ntfy last said about this person's own ntfy key(s), one
    per browser they've set ntfy up in (catchup.key_allowance; "Checking…" until it's been asked)."""
    owner = (session or {}).get("owner")
    if not owner:
        return []
    with tasks_lock:
        keys = list(dict.fromkeys(t["ntfy_token"] for t in state["tasks"].values()
                                  if t.get("owner") == owner and t.get("ntfy_token")
                                  and t.get("status") in access.OPEN_STATUSES))
    rows = []
    for i, key in enumerate(keys):
        label = "Your ntfy" if len(keys) == 1 else f"Your ntfy ({i + 1} of {len(keys)} browsers)"
        if ntfy_low({"ntfy_token": key}):
            rows.append((label, "Nearly used up for today: a fresh free account is being set up for you"))
        else:
            rows.append((label, catchup.describe_allowance(catchup.key_allowance(key))))
    return rows


def full_watcher_card(task_id, t, session):
    status = t.get("status", "")
    label, tone, group = STATUS_META.get(status, (status or "Unknown", "paused", "finished"))
    movie = esc(watcher_title(t))
    owner = esc(t.get("user_label") or "Watcher")
    mine = bool(t.get("owner")) and t.get("owner") == session.get("owner")  # people see their own topics
    if session.get("admin") and t.get("owner") != session.get("owner"):
        owner += " · not yours"
    tags = [f'<span class="bt-tag">{icon("film")}{esc(formats_label(t))}</span>',
            f'<span class="bt-tag">{icon("calendar")}{esc(task_dates_label(t))}</span>']
    slots = slots_label(t.get("time_slots"))
    if slots:
        tags.append(f'<span class="bt-tag">{icon("clock")}{esc(slots)}</span>')
    far = release.gap(t) if status in ("Active", "Paused") else None
    if far:
        tags.append(f'<span class="bt-tag warn" title="{esc((release.warning(t) or ("", ""))[1])}">'
                    f'{icon("calendar")}{"Releases" if far[2] == "before" else "Released"} {esc(release.day_text(far[0]))}</span>')
    if t.get("rows"):
        tags.append(f'<span class="bt-tag" title="Seats released alerts only count seats in these rows">'
                    f'{icon("seat")}{esc("R" + rows_summary(t["rows"], t.get("rows_span"))[1:])}</span>')
    if status != "Expired" and date_is_past(task_dates(t)[-1]):
        tags.append('<span class="bt-tag warn">Date has passed</span>')

    sent = to_int(t.get("alert_count")) or 0
    if status == "Done" and t.get("booked"):
        label = "Booked"
    phase, phase_tone = PHASES.get(t.get("phase") or "waiting", PHASES["waiting"])
    many = len(task_cinemas(t)) > 1 and t.get("scope") != "city"  # a city-wide watcher's result is the city's
    live = status in ("Active", "Paused")
    if many and t.get("phase") == "open":
        phase = f"Open at {len(t.get('open_places') or [])} of {len(task_cinemas(t))} cinemas"
    elif t.get("scope") == "city" and t.get("phase") == "open" and live:
        open_at = len(engine.city_open(task_id)) + len(t.get("open_places") or [])  # plus its own cinemas
        phase = f"Open at {plural(open_at, 'cinema')}" if open_at else phase
    if status == "Done":
        phase, phase_tone = ("Stopped after you booked" if t.get("booked") else "Finished"), ""

    if status == "Expired":
        last_html = (f'<div class="bt-last">{icon("calendar")}<div><b>Its dates have passed</b>'
                     f'<small>It will be removed automatically after a week.</small></div></div>')
    elif t.get("last_checked") and many:
        # Each cinema's own state is in its line above, so this is just when they were checked.
        rel = ago(t.get("last_checked_ts"))
        last_html = (f'<div class="bt-last">{icon("clock")}<div><b>Checked {esc(t["last_checked"])} IST</b>'
                     f'<small>{plural(len(task_cinemas(t)), "cinema")} · {esc(rel or "just now")}</small></div></div>')
    elif t.get("last_checked"):
        result = str(t.get("last_result") or "Checked")
        last_tone = "hot" if result.startswith("🔥") else "warn" if result.startswith("⚠") else ""
        last_icon = {"hot": "zap", "warn": "alert"}.get(last_tone, "clock")
        result = result.lstrip("🔥⚠️ ").strip() or "Checked"
        rel = ago(t.get("last_checked_ts"))
        when = f"Checked {esc(t['last_checked'])} IST" + (f" · {rel}" if rel else "")
        last_html = f'<div class="bt-last {last_tone}">{icon(last_icon)}<div><b>{esc(result)}</b><small>{when}</small></div></div>'
    else:
        waiting = "Waiting for the first check…" if status == "Active" else "Not checked yet"
        last_html = f'<div class="bt-last">{icon("clock")}<div><b>{waiting}</b><small>Added {esc(t.get("created_at", ""))}</small></div></div>'

    actions = []
    if status == "Active":
        actions.append(action_button("pause", task_id, "Pause", "pause", "primary", "Stop checking this watcher for now"))
    elif status == "Paused" and t.get("paused_for") == "ntfy_token":  # one tap: static/ntfy_connect.js sets ntfy up
        actions.append(f'<button type="button" class="bt-btn primary" data-bt-ntfy-resume="{esc(task_id)}" '
                       f'title="Set up ntfy and start checking again">{icon("play")}<span>Resume</span></button>')
    elif status == "Paused":
        actions.append(action_button("pause", task_id, "Resume", "play", "primary", "Start checking again"))
    elif status == "Done":
        actions.append(action_button("rearm", task_id, "Re-arm", "rotate", "primary", "Reset the alert count and watch again"))
    actions.append(f'<button type="button" class="bt-btn" data-bt-edit="{esc(task_id)}" '
                   f'title="Change its movie, cinemas, dates, filters or alerts">{icon("edit")}<span>Edit</span></button>')
    if status in ("Active", "Paused") and sent > 0:
        actions.append(action_button("rearm", task_id, "Re-arm", "rotate", "", "Reset the alert count and watch again"))
    if status != "Expired":
        actions.append(action_button("test", task_id, "Test", "send", "", "Send a test alert to this watcher's channels"))
    actions.append(action_button(
        "delete", task_id, "Delete", "trash", "danger", "Delete this watcher",
        confirm=f"BookTick stops watching for “{watcher_title(t)}” ({t.get('user_label') or 'Watcher'}). This can't be undone.",
    ))

    pulse = '<span class="bt-pulse"></span>' if status == "Active" else ""
    # Their own key nearly used up: their page swaps it for a new free account's (ntfy_connect.js).
    # Only on their own cards: the admin's browser never makes accounts for other people.
    # …or it expired (keys.py): the same swap reconnects them the first time they open BookTick.
    low_attr = (f' data-bt-ntfy-low="{esc(task_id)}"'
                if mine and status in ("Active", "Paused") and (t.get("ntfy_key_dead") or ntfy_low(t)) else "")
    paused_note = ""
    if status == "Paused" and t.get("paused_for") == "ntfy_token":  # catchup.pause_unreachable
        paused_note = callout(
            "warn", "Paused until ntfy can reach you",
            "ntfy couldn't take every alert BookTick sends, so yours might not arrive. Tap <b>Resume</b>: BookTick "
            "sets up a free ntfy account for you and it starts watching again.")
    return f"""
<article class="bt-card" data-status="{esc(status)}" data-group="{group}"{low_attr}>
  <div class="bt-card-head">
    <span class="bt-badge s-{tone}">{pulse}{label}</span>
    <span class="bt-owner">{icon("user")}{owner}</span>
  </div>
  <div class="bt-card-main">
    {poster_html(t.get("movie_filter"))}
    <div class="bt-card-what">
      <h3 class="bt-card-title">{movie}</h3>
      {cinemas_html(task_id, t, live)}
    </div>
  </div>
  {city_open_html(task_id, t) if live and t.get("scope") == "city" else ""}
  <div class="bt-tags">{"".join(tags)}</div>
  {sent_html(t, phase, phase_tone, sent)}
  {seatmap_link(t)}
  {last_html}
  {paused_note}
  <div class="bt-chans">{icon("bell")}{channel_chips(t, detailed=bool(session.get("admin") or mine))}</div>
  {channel_problems_html(t) if live else ""}
  {seats_min_html(task_id, t) if status != "Expired" else ""}
  {admin_meta(task_id, t) if session.get("admin") else ""}
  <div class="bt-actions">{"".join(actions)}</div>
</article>"""


# --- Seat tracker cards -------------------------------------------------------
TRACKER_STATUS = {
    "Active": ("Tracking", "active"),
    "Paused": ("Paused", "paused"),
    "Done": ("Report sent", "done"),
    "Expired": ("Date passed", "expired"),
}


def tracker_card(task_id, t, session):
    status = t.get("status", "")
    label, tone = TRACKER_STATUS.get(status, (status or "Unknown", "paused"))
    info = tracker.card_info(task_id)
    mine = bool(t.get("owner")) and t.get("owner") == session.get("owner")
    owner = esc(t.get("user_label") or "Tracker")
    if session.get("admin") and not mine:
        owner += " · not yours"
    tags = [f'<span class="bt-tag">{icon("calendar")}{esc(dates_label(t.get("target_date")))}</span>']
    if info.get("next") and status == "Active":
        tags.append(f'<span class="bt-tag">{icon("clock")}Next show {esc(info["next"])}</span>')
    stats = [(info.get("shows", 0), "shows"), (info.get("released", 0), "seats came back"),
             (info.get("releases", 0), "releases")]
    stats_html = "".join(f"<div><b>{n}</b><span>{esc(text)}</span></div>" for n, text in stats)

    if status == "Done":
        last_html = (f'<div class="bt-last ok">{icon("check")}<div><b>Report sent</b>'
                     f'<small>{esc(t.get("report_at") or "")}</small></div></div>')
    elif info.get("last"):
        last_html = (f'<div class="bt-last hot">{icon("zap")}<div><b>{esc(info["last"])}</b>'
                     f'<small>{esc(t.get("last_result") or "")}</small></div></div>')
    elif t.get("last_checked"):
        rel = ago(t.get("last_checked_ts"))
        when = f"Checked {esc(t['last_checked'])} IST" + (f" · {rel}" if rel else "")
        last_html = (f'<div class="bt-last">{icon("clock")}<div><b>{esc(t.get("last_result") or "Tracking")}</b>'
                     f'<small>{when}</small></div></div>')
    else:
        waiting = "Waiting for the first check…" if status == "Active" else "Not checked yet"
        last_html = f'<div class="bt-last">{icon("clock")}<div><b>{waiting}</b><small>Added {esc(t.get("created_at", ""))}</small></div></div>'

    actions = []
    href = tracker.report_url(t, absolute=False)
    if href:
        text = "Report" if status == "Done" else "Report so far"
        actions.append(f'<a class="bt-btn primary" href="{esc(href)}" target="_blank" rel="noopener">'
                       f'{icon("activity")}<span>{text}</span></a>')
    if status == "Active":
        actions.append(action_button("pause", task_id, "Pause", "pause", "", "Stop tracking for now"))
    elif status == "Paused":
        actions.append(action_button("pause", task_id, "Resume", "play", "", "Start tracking again"))
    actions.append(action_button(
        "delete", task_id, "Delete", "trash", "danger", "Delete this tracker", what="tracker",
        confirm=f"BookTick stops tracking {tracker.tracker_title(t)} at {tracker.place_of(t)} and deletes its report. "
                "This can't be undone.",
    ))
    pulse = '<span class="bt-pulse"></span>' if status == "Active" else ""
    return f"""
<article class="bt-card" data-status="{esc(status)}">
  <div class="bt-card-head">
    <span class="bt-badge s-{tone}">{pulse}{label}</span>
    <span class="bt-owner">{icon("user")}{owner}</span>
  </div>
  <div>
    <h3 class="bt-card-title">{esc(tracker.tracker_title(t))}</h3>
    <div class="bt-card-cinema">{place_html(t)}</div>
  </div>
  <div class="bt-tags">{"".join(tags)}</div>
  <div class="bt-tstats">{stats_html}</div>
  {last_html}
  <div class="bt-chans">{icon("bell")}{channel_chips(t, detailed=bool(session.get("admin") or mine))}</div>
  {admin_meta(task_id, t) if session.get("admin") else ""}
  <div class="bt-actions">{"".join(actions)}</div>
</article>"""


def trackers_html(session):
    """The seat trackers this session may see, above the form to make one."""
    session = session or {}
    items = access.visible_tasks(session, kind="tracker")
    if not items:
        return ""
    cards = "".join(tracker_card(tid, t, session)
                    for tid, t in sorted(items, key=lambda i: i[1].get("created_ts", 0), reverse=True))
    return (f'<div class="bt-section-title bt-trackers-title"><h3>Your seat trackers</h3>'
            f'<p>Each sends its report after its last show starts. The report link works any time.</p></div>'
            f'<div class="bt-grid">{cards}</div>')


DEVICE_LINK = (f'<button type="button" class="bt-btn" data-bt-device-link '
               f'title="A link that opens your watchers on another device. Anyone with it can manage them, so keep it to yourself.">'
               f'{icon("link")}<span>Copy my link</span></button>')


def feedback_html(session):
    """"Has BookTick been helpful?" at the top of Watchers, for someone who has had an alert and
    hasn't answered (feedback.py). One tap answers it."""
    owner = (session or {}).get("owner")
    if not owner:
        return ""
    with tasks_lock:
        mine = feedback.people(state["tasks"]).get(owner) or []
        due = feedback.should_ask(mine)
    if not due:
        return ""
    return (f'<div class="bt-feedback" role="group" aria-label="{esc(feedback.TITLE)}"><span>{icon("bell")}'
            f'<b>{esc(feedback.TITLE)}</b></span><span class="bt-feedback-pick">'
            '<button type="button" class="bt-btn" data-bt-action="feedback-yes" data-bt-id="me">👍 Yes</button>'
            '<button type="button" class="bt-btn" data-bt-action="feedback-no" data-bt-id="me">👎 No</button></span></div>')


def watchers_html(session):
    session = session or {}
    items = access.visible_tasks(session)
    if not items:
        return f"""
<div class="bt-empty">
  {logo_svg("empty", "bt-logo-lg")}
  <h3>No watchers yet</h3>
  <p>Set one up and {APP_NAME} will keep checking District for you, day and night.</p>
  <button type="button" class="bt-btn primary" data-bt-goto="new">{icon("plus")}<span>Create a watcher</span></button>
  <small class="bt-empty-note">Made watchers on another device? Open your watcher link from there.</small>
</div>"""

    groups = {k: STATUS_META.get(t.get("status"), ("", "", "finished"))[2] for k, t in items}
    counts = {k: sum(1 for g in groups.values() if g == k) for k in ("Active", "Paused", "finished")}
    counts["all"] = len(items)
    chips = "".join(
        f'<button type="button" class="bt-chip" data-bt-filter="{key}">{label}<b>{counts[key]}</b></button>'
        for key, label in FILTERS
    )
    banner = ""
    if state["paused"]:
        resume = (f'<button type="button" class="bt-link" data-bt-action="engine">{icon("play")}Resume now</button>'
                  if session.get("admin") else "")
        banner = callout("warn", "Checking is paused for everyone", f"No watcher is checked until it resumes. {resume}")
    elif engine.health()["blocked_for"]:
        banner = callout("warn", "District asked us to slow down",
                         "Checks resume in a few minutes. Your watchers are safe and will pick up where they left off.")
    banner += feedback_html(session)
    topic_filter = ""
    if session.get("admin"):
        body = people_html(items, session)
        topic_filter = topic_filter_html(items)
    else:
        cards = "".join(watcher_card(tid, t, session)
                        for tid, t in sorted(items, key=lambda i: i[1].get("created_ts", 0), reverse=True))
        body = f'<div class="bt-grid">{cards}</div>'
    empties = "".join(f'<div class="bt-filter-empty" data-for="{k}">{text}</div>'
                      for k, text in EMPTY_FILTER_TEXT.items() if counts[k] == 0)
    return f"""
<div class="bt-watchers">
  <div class="bt-toolbar">
    <div class="bt-chips" role="group" aria-label="Filter watchers">{chips}</div>
    {topic_filter}
    <div class="bt-toolbar-actions">
      {DEVICE_LINK}
      <button type="button" class="bt-btn primary" data-bt-goto="new">{icon("plus")}<span>New watcher</span></button>
    </div>
  </div>
  {banner}
  {body}
  {empties}
</div>"""


def movie_key(t):
    """A watcher's movie as the admin's movie filter knows it (data-movie)."""
    return " ".join(str(t.get("movie_filter") or "").lower().split()) or "(any movie)"


def place_keys(t):
    """Where a watcher looks, as the admin's theatre filter knows it: its cinemas' District ids,
    and "city:<city>" for a city-wide one (data-cinemas)."""
    keys = [district.cinema_id_from_url(c["url"]) or c["url"] for c in task_cinemas(t)]
    if t.get("scope") == "city" and t.get("city"):
        keys.append(f"city:{t['city']}")
    return keys


def people_label(people, watchers):
    return (f"{people} {'person' if people == 1 else 'people'}"
            + (f" · {plural(watchers, 'watcher')}" if watchers != people else ""))


def topic_filter_html(items):
    """The admin's filters (static/app.js), each narrowing the list: an ntfy topic box (every topic
    in use suggested), and the theatres and movies being watched. The theatre and movie lists say
    how many people have a running or paused watcher on each, most first."""
    topics = Counter((t.get("ntfy_topic") or "").strip().lower() for _, t in items if (t.get("ntfy_topic") or "").strip())
    options = "".join(f'<option value="{esc(topic)}">{plural(n, "watcher")}</option>' for topic, n in topics.most_common())
    live = [t for _, t in items if t.get("status") in ("Active", "Paused") and not tracker.is_tracker(t)]
    places, movies = {}, {}  # key -> [name, people, watchers]
    for t in live:
        names = {district.cinema_id_from_url(c["url"]) or c["url"]: engine.cinema_label(c) for c in task_cinemas(t)}
        if t.get("scope") == "city" and t.get("city"):
            names[f"city:{t['city']}"] = f"Any cinema in {district.city_label(t['city'])}"
        for key, name in names.items():
            places.setdefault(key, [name, set(), 0])
            places[key][1].add(t.get("owner"))
            places[key][2] += 1
        key = movie_key(t)
        movies.setdefault(key, [t.get("movie_filter") or "Any movie", set(), 0])
        movies[key][1].add(t.get("owner"))
        movies[key][2] += 1

    def picker(kind, label, found):
        ranked = sorted(found.items(), key=lambda kv: (-len(kv[1][1]), kv[1][0].lower()))
        opts = "".join(f'<option value="{esc(key)}">{esc(shorten(name, 48))} · {people_label(len(who), n)}</option>'
                       for key, (name, who, n) in ranked)
        return (f'<label class="bt-topic-filter bt-pick-filter" title="Show only watchers on this {kind}">'
                f'<select data-bt-filter-{kind} aria-label="{label}"><option value="">{label}</option>{opts}</select>'
                f'{icon("chevron-down")}</label>')
    return (f'<label class="bt-topic-filter" title="Show only watchers whose ntfy topic has this">{icon("search")}'
            f'<input type="search" list="bt-topics" placeholder="Filter by ntfy topic" autocomplete="off" '
            f'spellcheck="false" data-bt-topic-filter aria-label="Filter by ntfy topic"></label>'
            f'<datalist id="bt-topics">{options}</datalist>'
            + picker("theatre", "Every theatre", places) + picker("movie", "Every movie", movies))


# --- The admin's view: everyone's watchers, one compact group per person --------
def initials(name):
    words = [w for w in str(name).split() if w and not w.isdigit()]
    return "".join(w[0] for w in words[:2]).upper() or "?"


def watcher_row(task_id, t, session):
    """One line per watcher; tapping it opens the full card underneath."""
    status = t.get("status", "")
    label, tone, group = STATUS_META.get(status, (status or "Unknown", "paused", "finished"))
    if status == "Done" and t.get("booked"):
        label = "Booked"
    # Where it looks, then "+N cinemas" in a pill that never gets cut off with the rest.
    cinemas = task_cinemas(t)
    if t.get("scope") == "city":
        where, more = f"Any cinema in {district.city_label(t.get('city'))}", len(cinemas)
        more_tip = "Also alerts as each of these opens: " + ", ".join(engine.cinema_label(c) for c in cinemas)
    else:
        where = engine.cinema_label(cinemas[0]) if cinemas else "A cinema"
        more = max(0, len(cinemas) - 1)
        more_tip = "Also watching " + ", ".join(engine.cinema_label(c) for c in cinemas[1:])
    sub = " · ".join(x for x in (formats_label(t), task_dates_label(t)) if x)
    pill = (f'<span class="bt-wrow-more" title="{esc(more_tip)}">+{plural(more, "cinema")}</span>' if more else "")
    # The cinema first (on a phone it's what's left), then its pill, then format and dates.
    line = f'<span class="bt-wrow-where">{esc(where)}</span>{pill}<span class="bt-wrow-sub">· {esc(sub)}</span>'
    sent = to_int(t.get("alert_count")) or 0
    # Paused until ntfy is set up: open, so its note and one-tap Resume are right there.
    opened = " open" if status == "Paused" and t.get("paused_for") == "ntfy_token" else ""
    topic = esc((t.get("ntfy_topic") or "").strip().lower())  # for the admin's filters (app.js)
    places = esc("|" + "|".join(place_keys(t)) + "|")
    return f"""
<details class="bt-wrow" data-group="{group}" data-topic="{topic}" data-cinemas="{places}" data-movie="{esc(movie_key(t))}"{opened}>
  <summary>
    {poster_html(t.get("movie_filter"), "bt-wrow-poster")}
    <span class="bt-badge s-{tone}">{label}</span>
    <span class="bt-wrow-main"><b>{esc(watcher_title(t))}</b><small>{line}</small></span>
    {f'<span class="bt-wrow-warn" title="An alert channel can&#39;t reach this person">{icon("alert")}</span>' if t.get("channel_problems") and status in ("Active", "Paused") else ""}
    <span class="bt-wrow-meta" title="Alerts sent">{icon("bell")}{sent}</span>
    {icon("chevron-down", "bt-wrow-chev")}
  </summary>
  {watcher_card(task_id, t, session)}
</details>"""


def people_html(items, session):
    """Everyone's watchers grouped by the browser that made them: you first, then the most recent."""
    people = {}
    for tid, t in items:
        people.setdefault(t.get("owner") or "?", []).append((tid, t))
    me = session.get("owner")
    order = sorted(people.items(), key=lambda kv: (kv[0] != me, -max(t.get("created_ts", 0) for _, t in kv[1])))
    out = []
    for owner, rows in order:
        rows.sort(key=lambda r: r[1].get("created_ts", 0), reverse=True)
        name = Counter(t.get("user_label") or "Someone" for _, t in rows).most_common(1)[0][0]
        watching = sum(1 for _, t in rows if t.get("status") == "Active")
        alerts = sum(to_int(t.get("alert_count")) or 0 for _, t in rows)
        chips = "".join(dict.fromkeys(c for _, t in rows for c in channel_chip_list(t, detailed=True)))
        groups = " ".join(sorted({STATUS_META.get(t.get("status"), ("", "", "finished"))[2] for _, t in rows}))
        you = '<span class="bt-you">You</span>' if owner == me else ""
        out.append(f"""
<section class="bt-person" data-groups="{groups}">
  <header class="bt-person-head">
    <span class="bt-avatar">{esc(initials(name))}</span>
    <div class="bt-person-name"><b>{esc(name)}{you}</b>
      <small>{plural(len(rows), "watcher")} · {watching} watching · {plural(alerts, "alert")} sent</small></div>
    <div class="bt-chans">{chips or '<span class="bt-chan none">No alert channel</span>'}</div>
  </header>
  <div class="bt-wrows">{"".join(watcher_row(tid, t, session) for tid, t in rows)}</div>
</section>""")
    return '<div class="bt-people">' + "".join(out) + "</div>"


# --- Activity log -------------------------------------------------------------
LOG_TONES = (("🔥", "hot"), ("⚠", "warn"), ("❌", "warn"), ("Engine error", "warn"), ("✅", "ok"),
             ("➕", "info"), ("🔄", "info"), ("🧪", "info"), ("▶", "info"), ("🗄", "info"), ("⏸", "muted"),
             ("🗑", "muted"), ("📅", "muted"), ("🔁", "hot"), ("🎟", "hot"), ("🎉", "ok"), ("👍", "info"), ("📊", "info"))


def logs_html(session):
    session = session or {}
    entries = logs_for(session.get("owner"), session.get("admin"))[:300]
    if not entries:
        return f'<div class="bt-log-empty">{icon("activity")}<span>Nothing yet. Your checks, alerts and changes show up here.</span></div>'
    rows = []
    for e in entries:
        msg = e["msg"]
        tone = "sub" if msg.startswith("   ") else next((t for key, t in LOG_TONES if key in msg), "")
        line = "[" + e["t"] + "] " + msg
        rows.append(f'<li class="bt-log-row {tone}" data-line="{esc(line)}">'
                    f'<time>{esc(e["t"])}</time><span>{esc(msg.strip())}</span></li>')
    return f'<ol class="bt-log-list">{"".join(rows)}</ol>'


# --- Show preview -------------------------------------------------------------
def show_chip(show, matched):
    href = safe_href(show["url"])
    avail, total = show["avail"], show["total"]
    sold_out = avail == 0
    if sold_out:
        seats, pct = "Sold out", 0
    elif avail is None:
        seats, pct = "Seats open", None
    elif total:
        seats, pct = f"{avail} / {total} left", round(100 * avail / total)
    else:
        seats, pct = f"{avail} left", None
    meta = " · ".join(esc(str(x)) for x in (show["format"], show["audi"]) if x)
    bar = ""
    if pct is not None:
        bar = f'<span class="bt-seatbar{" low" if pct < 20 else ""}"><i style="width:{max(pct, 3)}%"></i></span>'
    price = f"from {fmt_price(show['price'])}" if show["price"] else ""
    book = f'<span class="bt-book">Book {icon("arrow")}</span>' if href and not sold_out else ""
    classes = "bt-show" + (" match" if matched else "") + (" soldout" if sold_out else "")
    inner = (f'<span class="bt-show-time">{fmt_clock(show["start"]) if show["start"] else "Time unknown"}</span>'
             f'<span class="bt-show-meta">{meta}</span>'
             f'<span class="bt-show-seats">{icon("seat")}{seats}</span>{bar}'
             f'<span class="bt-show-foot"><span>{price}</span>{book}</span>')
    if href:
        return f'<a class="{classes}" href="{href}" target="_blank" rel="noopener noreferrer">{inner}</a>'
    return f'<div class="{classes}">{inner}</div>'


def show_groups(shows, matched_ids, tag="", by="title", limit=None):
    """Shows grouped by movie (one cinema) or by cinema (a whole city)."""
    groups = {}
    for s in shows:
        groups.setdefault(s.get(by) or "Other", []).append(s)
    out = []
    for title, group in list(groups.items())[:limit]:
        chips = "".join(show_chip(s, id(s) in matched_ids) for s in group)
        out.append(f'<section class="bt-movie"><header><h4>{esc(title)}</h4>{tag}'
                   f'<span class="bt-count">{plural(len(group), "show")}</span></header>'
                   f'<div class="bt-shows">{chips}</div></section>')
    if limit is not None and len(groups) > limit:
        out.append(f'<p class="bt-more">…and {plural(len(groups) - limit, "more cinema")}.</p>')
    return "".join(out)


# --- Settings -----------------------------------------------------------------
def engine_note_html(session):
    session = session or {}
    blocked = engine.health()["blocked_for"]
    if state["paused"]:
        note = callout("warn", "Paused for everyone", "No watcher is being checked until checking resumes.")
    elif blocked:
        note = callout("warn", "Waiting on District",
                       f"District turned requests away, so checking resumes in about {max(1, blocked // 60)} min.")
    else:
        note = callout("ok", "Running", f"Every watched page is checked every {state['interval_sec']} seconds.")
    if not session.get("admin"):
        mine = your_ntfy_rows(session)  # how much of their own ntfy account is left today
        grid = "".join(f"<div><dt>{esc(k)}</dt><dd>{esc(v)}</dd></div>" for k, v in mine)
        return note + (f'<dl class="bt-health">{grid}</dl>' if grid else "")
    h = engine.health()
    with tasks_lock:
        everything = list(state["tasks"].values())
    tasks = [t for t in everything if not tracker.is_tracker(t)]
    trackers = [t for t in everything if tracker.is_tracker(t)]
    people = len({t.get("owner") for t in everything if t.get("owner")})
    rows = [("Watchers", f"{sum(1 for t in tasks if t.get('status') == 'Active')} watching · {len(tasks)} in total"),
            ("Seat trackers", f"{sum(1 for t in trackers if t.get('status') == 'Active')} tracking · {len(trackers)} in total"),
            ("People", str(people)),
            ("District pages", f"{h['pages']} watched · {h['pages'] - h.get('dormant', 0)} loaded each round · "
                               f"{h['inflight']} loading · {h['failing']} failing"),
            ("Checks", f"{state['check_count']} since the last restart")]
    api = district.api_status()
    rows.append(("Cinema checks", f"{api['used']} through District's sessions request · {api['fell_back']} fell back "
                                  "to the page" + (f" · pages only for {max(1, api['resting'] // 60)} min after "
                                                   "failures" if api["resting"] else "")))
    rows += your_ntfy_rows(session) + catchup.ntfy_status_rows()  # yours, BookTick's, and the last note
    rows += usage.describe(usage.snapshot())  # memory and CPU: BookTick's, and the machine's
    if seatmap.enabled():
        sh = seatmap.health()
        reader = (f"{SEAT_READERS} side by side, no browser · {sh['waiting']} waiting · "
                  + (f"District answered {sh['opened']} of the last {sh['recent']} reads" if sh["recent"]
                     else "no seats read lately"))
        if sh["paused"]:
            reader += f" · paused {sh['paused']} s: District turned one away"
        if sh["struggling"]:
            reader += " · struggling: openings alert without the seat check"
        rows.append(("Seat reader", reader))
    else:
        rows.append(("Seat reader", "off (SEAT_READS on the Space): openings alert without the seat check"))
    grid = "".join(f"<div><dt>{k}</dt><dd>{esc(v)}</dd></div>" for k, v in rows)
    said = feedback.counts(everything)
    again = ""
    if said["asked"]:
        again = (f' · <button type="button" class="bt-link" data-bt-action="feedbackagain" data-bt-id="all" '
                 f'data-bt-confirm-title="Ask again?" data-bt-confirm-ok="Ask again" data-bt-confirm="The '
                 f'{said["asked"]} people who were asked and haven&#39;t answered get the question once more, '
                 f'{feedback.ASK_PER_MINUTE} a minute.">Ask the {said["asked"]} again</button>')
    broken_w, broken_p = channels.summary(everything)
    grid += (f'<div><dt>Alert channels</dt><dd>' + (f'{plural(broken_w, "watcher")} ({broken_p} '
             f'{"person" if broken_p == 1 else "people"}) {"has" if broken_w == 1 else "have"} a channel that can&#39;t '
             f'reach them · marked ⚠ in Watchers' if broken_w else 'All reaching their people, as far as BookTick knows')
             + '</dd></div>')
    grid += (f'<div><dt>Helpful?</dt><dd>👍 {said["yes"]} yes · 👎 {said["no"]} no · {said["asked"]} asked, no answer yet'
             f' · {said["waiting"]} still to ask (people who&#39;ve had an alert){again}</dd></div>')
    delay = to_int(state.get("priority_delay")) or 0
    people_first = len({t.get("owner") for t in everything if t.get("priority") and t.get("owner")})
    options = "".join(f'<option value="{n}"{" selected" if n == delay else ""}>{f"{n} s" if n else "Off"}</option>'
                      for n in sorted(set(PRIORITY_DELAY_CHOICES) | {delay}))
    grid += (f'<div><dt>Priority head start</dt><dd class="bt-health-line"><span class="bt-health-pick">'
             f'<select data-bt-pick="priodelay" data-bt-id="all" aria-label="Priority head start">{options}</select>'
             f'{icon("chevron-down")}</span><span>{people_first} priority {"person" if people_first == 1 else "people"}'
             f' · ⭐ on a watcher card</span></dd></div>')
    on = state.get("seatmaps")
    grid += (f'<div><dt>Seat maps after alerts</dt><dd>{"On" if on else "Off"} · <button type="button" class="bt-link" '
             f'data-bt-action="seatmaps" data-bt-id="all">Turn {"off" if on else "on"}</button></dd></div>')
    return note + f'<dl class="bt-health">{grid}</dl>'


def admin_status_html(session, message=""):
    session = session or {}
    if not ADMIN_KEY:
        return hint("Admin controls are off. Add an <code>ADMIN_KEY</code> secret to the Space to turn them on.")
    if session.get("admin"):
        return callout("ok", "You're the admin here", message or "You can pause checking, change the interval, and see every watcher.")
    return message or hint("Enter the admin key to pause checking, change the interval and see every watcher.")


def short_day(day, today):
    d = to_date(day)
    return "Today" if day == today else f"{d:%a} {d.day} {d:%b}"


def traffic_html():
    """The admin's Traffic panel: visitors (browsers) now, today and lately, and per day."""
    today = today_ist()
    s = traffic.summary(today)
    with tasks_lock:
        owners = {t.get("owner") for t in state["tasks"].values()
                  if t.get("owner") and t.get("status") in access.OPEN_STATUSES}
    tiles = [("Open now", s["open_now"], "browsers on the page"),
             ("Visitors today", s["today"], f"{s['today_new']} new · {plural(s['today_views'], 'view')}"),
             ("Last 7 days", s["week"], f"visitors · {plural(s['week_views'], 'view')}"),
             ("Last 30 days", s["month"], "visitors")]
    tiles_html = "".join(f'<div class="bt-tt"><small>{esc(k)}</small><b>{v}</b><span>{esc(sub)}</span></div>'
                         for k, v, sub in tiles)

    chart = s["chart"]
    peak = max(n for _, n, _ in chart)
    if peak:
        peak_at = max(i for i, (_, n, _) in enumerate(chart) if n == peak)
        bars = []
        for i, (day, visitors, views) in enumerate(chart):
            tip = f"{short_day(day, today)} · {plural(visitors, 'visitor')} · {plural(views, 'view')}"
            edge = " is-start" if i < 3 else " is-end" if i >= len(chart) - 3 else ""
            # Labelled: today, and the busiest day. Every day's numbers are in its tooltip.
            label = f"<em>{visitors}</em>" if visitors and (day == today or i == peak_at) else ""
            bars.append(f'<div class="bt-vbar{edge}" role="listitem" tabindex="0" aria-label="{esc(tip)}">'
                        f'<i style="height:{max(2, round(visitors / peak * 100)) if visitors else 0}%">{label}</i>'
                        f'<span class="bt-vbar-tip">{esc(tip)}</span></div>')
        chart_html = (f'<div class="bt-chart"><div class="bt-chart-head"><b>Visitors per day</b>'
                      f'<span>last {len(chart)} days</span></div>'
                      f'<div class="bt-vbars" role="list">{"".join(bars)}</div>'
                      f'<div class="bt-chart-axis"><span>{esc(short_day(chart[0][0], today))}</span>'
                      f'<span>Today</span></div></div>')
    else:
        chart_html = hint(f"No visits counted in the last {len(chart)} days yet.")

    week = s["week"]
    devices = (f"{round(s['devices']['phone'] * 100 / week)}% phone · "
               f"{round(s['devices']['computer'] * 100 / week)}% computer" if week else "No visits this week")
    keen = len(owners & s["week_visitors"])
    people = f"{len(owners)} {'person' if len(owners) == 1 else 'people'} · {keen} of this week's visitors"
    if not s["saved"]:
        since = "This restart (add DATABASE_URL to keep counts)"
    elif not s["loaded"]:
        since = "Loading the saved counts…"
    else:
        d = to_date(s["since"])
        since = f"{d.day} {d:%b %Y}" if d else "Today"
    rows = [("Phone or computer", devices + " (7 days)" if week else devices),
            ("Have a watcher or tracker", people),
            ("Counting since", since)]
    grid = "".join(f"<div><dt>{esc(k)}</dt><dd>{esc(v)}</dd></div>" for k, v in rows)
    note = hint("A visitor is a browser, so a phone and a laptop count as two. Your admin visits aren't counted.")
    return f'<div class="bt-traffic"><div class="bt-tiles">{tiles_html}</div>{chart_html}<dl class="bt-health">{grid}</dl>{note}</div>'
