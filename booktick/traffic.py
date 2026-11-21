"""Traffic: how many people open BookTick, for the admin's Traffic panel.

A visitor is a browser: the owner hash access.py makes from the random key each browser
keeps. So one person on a phone and a laptop counts twice, and clearing site data starts a
new visitor. Nothing else about them is kept: no IP address, no key, just "phone or
computer". The admin's own visits aren't counted.

Each page load is a view. Every open tab checks in every few seconds (poll_status), which
is "open now". With DATABASE_URL, a background thread adds the new counts to VISITS_TABLE
every minute, one row per visitor per day, so they survive restarts; rows older than
KEEP_DAYS are dropped. Without it, counting starts again at every restart.
"""
import re
import threading
import time
from datetime import timedelta

from .config import DATABASE_URL, VISITS_TABLE
from .core import to_date, today_ist

KEEP_DAYS = 120
OPEN_WINDOW = 90   # seconds: a tab in the background checks in only about once a minute
FLUSH_EVERY = 60

_lock = threading.Lock()
_days = {}      # "YYYY-MM-DD" -> {visitor: {"views": n, "device": "phone" | "computer"}}
_pending = {}   # (day, visitor) -> {"views": n, "device": ...}: counted, not saved yet
_open = {}      # visitor -> when one of its tabs last checked in
_db = {"loaded": False, "pruned": "", "since": ""}
_started = {"at": time.time()}

PHONE = re.compile(r"Mobi|Android|iPhone|iPad|iPod", re.I)


def device_of(user_agent):
    return "phone" if PHONE.search(str(user_agent or "")) else "computer"


def visit(visitor, user_agent="", day=None):
    """A page load from this browser."""
    if not visitor:
        return
    day = day or today_ist()
    device = device_of(user_agent)
    with _lock:
        entry = _days.setdefault(day, {}).setdefault(visitor, {"views": 0, "device": device})
        entry["views"] += 1
        entry["device"] = device
        waiting = _pending.setdefault((day, visitor), {"views": 0, "device": device})
        waiting["views"] += 1
        waiting["device"] = device


def forget(visitor, day=None):
    """This browser just signed in as the admin: its visit today wasn't traffic after all."""
    day = day or today_ist()
    _open.pop(visitor, None)
    with _lock:
        entry = (_days.get(day) or {}).pop(visitor, None)
        if not entry:
            return
        waiting = _pending.setdefault((day, visitor), {"views": 0, "device": entry["device"]})
        waiting["views"] -= entry["views"]  # takes back what's saved already (0 left: nothing to save)
        if waiting["views"] == 0:
            _pending.pop((day, visitor))


def seen(visitor, now=None):
    """One of this browser's tabs is still open."""
    if visitor:
        _open[visitor] = now or time.time()


def open_now(now=None):
    now = now or time.time()
    for visitor, at in list(_open.items()):
        if now - at > OPEN_WINDOW * 4:
            _open.pop(visitor, None)
    return sum(1 for at in list(_open.values()) if now - at <= OPEN_WINDOW)


def summary(today=None, now=None, chart_days=14):
    """The numbers the Traffic panel shows."""
    today = today or today_ist()
    day0 = to_date(today)
    with _lock:
        days = {d: dict(v) for d, v in _days.items()}

    def last(n):  # {visitor: device on their latest visit} and views, over the last n days with today
        first = str(day0 - timedelta(days=n - 1))
        who, views = {}, 0
        for d in sorted(days):
            if first <= d <= today:
                for visitor, e in days[d].items():
                    who[visitor] = e.get("device") or "computer"
                    views += e["views"]
        return who, views

    first_day = {}
    for d in sorted(days):
        for visitor in days[d]:
            first_day.setdefault(visitor, d)
    today_visitors = days.get(today, {})
    week, week_views = last(7)
    month, _ = last(30)
    devices = {"phone": 0, "computer": 0}
    for device in week.values():
        devices[device] = devices.get(device, 0) + 1
    chart = []
    for back in range(chart_days - 1, -1, -1):
        d = str(day0 - timedelta(days=back))
        chart.append((d, len(days.get(d, {})), sum(e["views"] for e in days.get(d, {}).values())))
    return {
        "open_now": open_now(now),
        "today": len(today_visitors),
        "today_new": sum(1 for v in today_visitors if first_day.get(v) == today),
        "today_views": sum(e["views"] for e in today_visitors.values()),
        "week": len(week), "week_views": week_views, "week_visitors": set(week),
        "month": len(month),
        "devices": devices,
        "chart": chart,
        "since": _db["since"] or (min(days) if days else today),
        "saved": bool(DATABASE_URL),
        "loaded": _db["loaded"],
    }


# ---------------------------------------------------------------------------
# Keeping the counts (Postgres)
# ---------------------------------------------------------------------------
def db_load():
    """Add the saved counts to what's been counted since this copy started."""
    from .storage import db_connect

    oldest = str(to_date(today_ist()) - timedelta(days=KEEP_DAYS))
    with db_connect() as conn:
        conn.execute(f"CREATE TABLE IF NOT EXISTS {VISITS_TABLE} (day date NOT NULL, visitor text NOT NULL, "
                     "views integer NOT NULL DEFAULT 0, device text NOT NULL DEFAULT '', PRIMARY KEY (day, visitor))")
        rows = conn.execute(f"SELECT day::text, visitor, views, device FROM {VISITS_TABLE} WHERE day >= %s",
                            (oldest,)).fetchall()
        first = conn.execute(f"SELECT min(day)::text FROM {VISITS_TABLE}").fetchone()
    with _lock:
        for day, visitor, views, device in rows:
            if (views or 0) <= 0:
                continue
            entry = _days.setdefault(day, {}).setdefault(visitor, {"views": 0, "device": device or "computer"})
            entry["views"] += int(views or 0)
            if device and not _pending.get((day, visitor)):
                entry["device"] = device
        _db.update(loaded=True, since=(first or (None,))[0] or "")


def db_flush():
    """Save what was counted since the last save. Kept for the next try if it fails."""
    with _lock:
        batch = dict(_pending)
        _pending.clear()
    if not batch:
        return 0
    from .storage import db_connect

    try:
        with db_connect() as conn, conn.cursor() as cur:
            cur.executemany(
                f"INSERT INTO {VISITS_TABLE} AS v (day, visitor, views, device) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (day, visitor) DO UPDATE SET views = v.views + EXCLUDED.views, device = EXCLUDED.device",
                [(day, visitor, e["views"], e["device"]) for (day, visitor), e in batch.items()])
            if any(e["views"] < 0 for e in batch.values()):  # forget(): the admin's own visits
                cur.execute(f"DELETE FROM {VISITS_TABLE} WHERE views <= 0")
            today = today_ist()
            if _db["pruned"] != today:
                cur.execute(f"DELETE FROM {VISITS_TABLE} WHERE day < %s",
                            (str(to_date(today) - timedelta(days=KEEP_DAYS)),))
                _db["pruned"] = today
    except Exception:
        with _lock:  # put them back, adding anything counted meanwhile
            for key, e in batch.items():
                waiting = _pending.setdefault(key, {"views": 0, "device": e["device"]})
                waiting["views"] += e["views"]
        raise
    if not _db["since"]:
        _db["since"] = min(day for day, _ in batch)
    return len(batch)


def traffic_loop():
    failing = False
    while True:
        try:
            if not _db["loaded"]:
                db_load()  # before the first save, so nothing is counted twice
            db_flush()
            failing = False
        except Exception as e:
            if not failing:
                from .storage import db_reason
                print(f"Traffic counts not saved: {db_reason(e)}", flush=True)
            failing = True
        time.sleep(FLUSH_EVERY)


def start_traffic():
    if DATABASE_URL:
        threading.Thread(target=traffic_loop, daemon=True, name="booktick-traffic").start()
