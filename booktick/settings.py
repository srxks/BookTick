"""The admin's settings, kept across restarts: how often to check, the seat maps switch, the
priority head start, and where BookTick sends the admin's health alerts (health.py).

They live in `state` like everything else the page and engine read. A change is written in the
background: to its own small table next to the watchers when DATABASE_URL is set, else to a
local JSON file. Pausing checking for everyone isn't kept on purpose: a restart always resumes.
"""
import json
import os
import threading

from .config import DATABASE_URL, DB_TABLE, MAX_INTERVAL, MIN_INTERVAL
from .core import add_log, state

KEPT = ("interval_sec", "seatmaps", "priority_delay", "admin_channels")
FILE = "booktick_settings.json"
TABLE = f"{DB_TABLE}_settings"
_lock = threading.Lock()


def clean(key, value):
    """A saved value, checked (None when it isn't one this key can have)."""
    try:
        if key == "interval_sec":
            return max(MIN_INTERVAL, min(MAX_INTERVAL, int(value)))
        if key == "seatmaps":
            return bool(value)
        if key == "priority_delay":
            return max(0, min(600, int(value)))
        if key == "admin_channels":
            return admin_channels(value)
    except (TypeError, ValueError):
        return None
    return None


def admin_channels(value):
    """{"ntfy": [topics], "telegram": [{"token", "chat"}], "discord": [webhooks]}, cleaned."""
    value = value if isinstance(value, dict) else {}
    topics = [str(t).strip() for t in value.get("ntfy") or [] if str(t).strip()]
    telegram = [{"token": str(t.get("token") or "").strip(), "chat": str(t.get("chat") or "").strip()}
                for t in value.get("telegram") or [] if isinstance(t, dict) and t.get("token") and t.get("chat")]
    discord = [str(d).strip() for d in value.get("discord") or [] if str(d).strip()]
    return {"ntfy": list(dict.fromkeys(topics))[:10], "telegram": telegram[:3], "discord": list(dict.fromkeys(discord))[:3]}


def current():
    return {k: state[k] for k in KEPT if k in state}


def apply(saved):
    """Put saved settings into `state` (unknown keys and bad values are ignored)."""
    for key, value in (saved or {}).items():
        if key in KEPT:
            value = clean(key, value)
            if value is not None:
                state[key] = value


def _db():
    import psycopg  # only needed when DATABASE_URL is set

    conn = psycopg.connect(DATABASE_URL, connect_timeout=10, prepare_threshold=None)
    conn.execute(f"CREATE TABLE IF NOT EXISTS {TABLE} (key text PRIMARY KEY, value jsonb NOT NULL, "
                 "updated_at timestamptz NOT NULL DEFAULT now())")
    return conn


def load():
    """The saved settings into `state`, at startup. Quietly keeps the defaults if they can't be read."""
    try:
        if DATABASE_URL:
            with _db() as conn:
                saved = dict(conn.execute(f"SELECT key, value FROM {TABLE}").fetchall())
        elif os.path.exists(FILE):
            with open(FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
        else:
            return
    except Exception as e:
        print(f"Couldn't load settings: {type(e).__name__}", flush=True)
        return
    apply(saved)


def _write(values):
    with _lock:
        try:
            if DATABASE_URL:
                from psycopg.types.json import Jsonb

                with _db() as conn, conn.cursor() as cur:
                    cur.executemany(f"INSERT INTO {TABLE} (key, value, updated_at) VALUES (%s, %s, now()) "
                                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
                                    [(k, Jsonb(v)) for k, v in values.items()])
            else:
                tmp = FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(values, f, indent=2)
                os.replace(tmp, FILE)
        except Exception as e:
            add_log(f"⚠️ Couldn't save the settings ({type(e).__name__}); they last until the next restart.", owners=())


def save():
    """Keep the settings as they are now (in the background, so the page never waits). Only the
    running app writes them, never a test."""
    from . import engine

    if engine._thread is None or not engine._thread.is_alive():
        return
    threading.Thread(target=_write, args=(current(),), daemon=True, name="booktick-settings").start()
