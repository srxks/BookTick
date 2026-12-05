"""Time and text helpers, the shared in-memory state, and the activity log."""
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from .config import (DEFAULT_INTERVAL, FORMATS, MAX_LOG_LINES, MAX_RANGE_DAYS, PRIORITY_DELAY, SEATMAPS,
                     SEATS_MIN_CHOICES, SEATS_MIN_SAVED)

# ---------------------------------------------------------------------------
# Time: everything is shown in Indian Standard Time
# ---------------------------------------------------------------------------
# Hugging Face servers don't run on Indian time, so datetime.now() shows the
# server's clock. India has no daylight saving, so a fixed +5:30 offset is exact.
IST = timezone(timedelta(hours=5, minutes=30))


def now_ist():
    return datetime.now(IST)


def today_ist():
    return now_ist().strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Shared state. Watchers live in memory; storage.py copies changes to disk or Postgres.
# ---------------------------------------------------------------------------
tasks_lock = threading.RLock()  # RLock so helpers that take the lock can call each other
log_lock = threading.Lock()
wake_engine = threading.Event()  # set it to make the engine look for work right away
save_needed = threading.Event()  # set it to make the database writer save right away

state = {
    "tasks": {},  # watcher id -> watcher dict
    "paused": False,
    "interval_sec": DEFAULT_INTERVAL,
    "seatmaps": SEATMAPS,  # seat maps after alerts (Settings, for the admin)
    "priority_delay": PRIORITY_DELAY,  # seconds everyone else waits behind priority people (Settings)
    "admin_channels": {"ntfy": [], "telegram": [], "discord": []},  # the admin's health alerts (health.py)
    "last_check_ts": None,  # when a District page last loaded (the health watchdog)
    "check_count": 0,
    "last_check_time": None,
    "logs": [],
}


def add_log(msg, owners=None):
    """Record a line in the activity log.

    `owners` says who sees it: None for everyone, or the owner ids of the watchers it's
    about (admins see every line). The full log also goes to the Space's container logs.
    """
    stamp = now_ist().strftime("%d %b %H:%M:%S")
    entry = {"t": stamp, "msg": msg, "owners": None if owners is None else frozenset(o for o in owners if o)}
    with log_lock:
        state["logs"].append(entry)
        del state["logs"][:-MAX_LOG_LINES]
    try:
        print(f"[{stamp}] {msg}", flush=True)
    except (UnicodeError, OSError):  # a console that can't show emoji must never stop the engine
        pass


def logs_for(owner, admin):
    """The log lines one person may see, newest first."""
    with log_lock:
        entries = list(state["logs"])
    return [e for e in reversed(entries) if admin or e["owners"] is None or owner in e["owners"]]


def redact(text, *secrets):
    """Hide tokens before text reaches the activity log."""
    text = str(text)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "•••")
    return text


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------
def to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def seats_min(task):
    """Seats a show must get back for this watcher's "seats released" alert; 0 means it gets none."""
    n = to_int(task.get("seats_min"))
    return SEATS_MIN_SAVED if n is None else max(0, n)


def seats_min_label(n):
    """'5 or more', 'Off', or '3 or more' for a number that isn't one of the choices."""
    return dict((v, k) for k, v in SEATS_MIN_CHOICES).get(n) or f"{n} or more"


def to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def parse_time(value, naive_is_utc):
    """Parse an ISO time string into an IST datetime, or None."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc if naive_is_utc else IST)
    return dt.astimezone(IST)


def fmt_clock(dt):
    return dt.strftime("%I:%M %p").lstrip("0")


def fmt_when(dt):
    if not dt:
        return "Time unknown"
    return dt.strftime("%a %d %b · ") + fmt_clock(dt)


def seats_text(show):
    if show["avail"] is None:
        return "seats open"
    if show["total"]:
        return f"{show['avail']} of {show['total']} seats left"
    return f"{show['avail']} seats left"


def fmt_price(price):
    if not price:
        return "—"
    return f"₹{price:.0f}" if float(price).is_integer() else f"₹{price:.2f}"


def movie_list(value):
    """The movies picked: the movie picker sends a JSON list of names (plain text works too)."""
    return json_list(value)


def movie_text(value):
    """The movies picked, comma-separated (how a watcher's movie keywords are stored)."""
    return ", ".join(movie_list(value))


def shorten(text, limit):
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def ago(timestamp):
    if not timestamp:
        return ""
    secs = max(0, int(time.time() - float(timestamp)))
    if secs < 60:
        return f"{secs}s ago"
    if secs < 3600:
        return f"{secs // 60}m ago"
    return f"{secs // 3600}h ago"


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


# ---------------------------------------------------------------------------
# Dates. A watcher covers one day ("target_date") or a few ("target_date" to
# "target_date_to"); the calendar sends "YYYY-MM-DD" or "YYYY-MM-DD..YYYY-MM-DD".
# ---------------------------------------------------------------------------
def to_date(value):
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def normalize_date(value):
    """Accept YYYY-MM-DD (or DD-MM-YYYY / DD/MM/YYYY). Returns None if invalid."""
    value = (value or "").strip()
    if not value:
        return today_ist()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def parse_dates(value):
    """The calendar's value as (start, end) YYYY-MM-DD strings, or None if it's not usable."""
    parts = str(value or "").split("..")
    start = normalize_date(parts[0])
    end = normalize_date(parts[1]) if len(parts) > 1 else start
    if not start or not end or len(parts) > 2:
        return None
    if end < start:
        start, end = end, start
    if (to_date(end) - to_date(start)).days >= MAX_RANGE_DAYS:
        return None
    return start, end


def task_dates(task):
    """Every date a watcher covers, oldest first."""
    start = to_date(task.get("target_date")) or now_ist().date()
    end = to_date(task.get("target_date_to")) or start
    days = max(0, min((end - start).days, MAX_RANGE_DAYS - 1))
    return [str(start + timedelta(days=i)) for i in range(days + 1)]


def date_label(date_str):
    if not date_str:
        return "Today"
    day = to_date(date_str)
    if not day:
        return date_str
    today = now_ist().date()
    pretty = day.strftime("%a %d %b")
    if day == today:
        return f"Today · {pretty}"
    if day == today + timedelta(days=1):
        return f"Tomorrow · {pretty}"
    return pretty


def dates_label(start, end=None):
    """'Today · Sun 08 Nov', or 'Fri 13 – Sun 15 Nov · 3 days' for a range (as the calendar shows it)."""
    a, b = to_date(start), to_date(end) if end else None
    if not a or not b or a == b:
        return date_label(start)
    left = a.strftime("%a %d") if (a.year, a.month) == (b.year, b.month) else a.strftime("%a %d %b")
    return f"{left} – {b.strftime('%a %d %b')} · {(b - a).days + 1} days"


# ---------------------------------------------------------------------------
# Where and how a watcher looks. A watcher follows one movie at up to a few cinemas
# ("cinemas": [{"url", "name"}]) in any of a few formats ("formats": ["IMAX", "4DX"]).
# Watchers saved before that have one "cinema_url"/"cinema_name" and one "format_filter";
# these read both.
# ---------------------------------------------------------------------------
def task_cinemas(task):
    """[{"url", "name"}, ...]: the cinemas a watcher follows. A watcher on a whole city can have
    a few too, and then also alerts when bookings open at one of them ([] when it has none)."""
    if task.get("cinemas"):
        return [c for c in task["cinemas"] if isinstance(c, dict) and c.get("url")]
    if task.get("scope") == "city":
        return []
    if task.get("cinema_url"):
        return [{"url": task["cinema_url"], "name": task.get("cinema_name")}]
    return []


def task_formats(task):
    """The formats a watcher wants, as their chips say ("IMAX", "Dolby Atmos"), or [] for any format."""
    if isinstance(task.get("formats"), list):
        return [str(f).strip() for f in task["formats"] if str(f).strip()]
    fmt = str(task.get("format_filter") or "ANY").strip()
    return [] if fmt.upper() in ("", "ANY") else [fmt]


def formats_label(task):
    formats = task_formats(task)
    return ", ".join(formats) if formats else "Any format"


_FORMAT_RULES = {label.upper(): (label, words, where) for label, words, where in FORMATS}


def format_label(text):
    """A known format's own spelling ("4dx" -> "4DX"), or the text as typed."""
    text = " ".join(str(text or "").split())[:30]
    return _FORMAT_RULES.get(text.upper(), (text,))[0]


def format_matches(fmt, show):
    """Does a show fit one of a watcher's formats? Known ones look where they turn up (see FORMATS);
    anything typed in is looked for in the show's format, screen name and cinema name. Words match
    whole, so "ICE" doesn't match "SERVICE" and "2D" still matches "IMAX 2D"."""
    _, words, where = _FORMAT_RULES.get(str(fmt).strip().upper(), (fmt, [str(fmt).strip().upper()], "any"))
    places = [show.get("format"), show.get("audi")] + ([show.get("cinema"), show.get("lang")] if where == "any" else [])
    text = " | ".join(str(p) for p in places if p).upper()
    return any(re.search(rf"(?<![A-Z0-9]){re.escape(w)}(?![A-Z0-9])", text) for w in words if w)


def json_list(value, limit=None):
    """A JSON list of strings from one of the page script's hidden boxes (plain text works too), deduplicated."""
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    items = [str(v).strip() for v in value] if isinstance(value, (list, tuple)) else [str(value or "").strip()]
    out = list(dict.fromkeys(i for i in items if i))
    return out[:limit] if limit else out


def task_dates_label(task):
    dates = task_dates(task)
    return dates_label(dates[0], dates[-1])


def date_is_past(date_str):
    day = to_date(date_str)
    return bool(day and day < now_ist().date())
