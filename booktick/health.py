"""Health alerts for the admin: BookTick says when something needs a look, on every channel set in
Settings → Admin (any number of ntfy topics, a Telegram chat, a Discord webhook; settings.py
keeps them across restarts).

- the Space restarted (a push, or a crash);
- District turned requests away, so checking paused for everyone, and when checks are back;
- no page has loaded for a few minutes although checking is on (watchdog);
- ntfy turning alerts away (the outage of 21–22 Nov);
- people whose alert channels can't reach them (channels.py), at most every 6 hours.

Each kind is sent at most once per EVERY seconds, in the background, and only by the running app
(start sets it going; tests never do).
"""
import threading
import time

from .config import PUBLIC_URL
from .core import state

EVERY = {"restart": 0, "district": 1800, "back": 0, "stalled": 1800, "running": 0, "ntfy": 3600, "channels": 6 * 3600}
STALLED_AFTER = 300  # no page loaded for this long, with checking on: something's stuck
NTFY_REFUSED = 5     # alerts ntfy turned away in the last 30 minutes before telling the admin

_live = {"on": False}
_last = {}       # kind -> when it was last sent
_open = {}       # a problem told about -> when it started, so its "back to normal" can follow
_refused = []    # when ntfy turned an alert away (for the ntfy warning)
_lock = threading.Lock()


def targets(channels=None):
    """The admin's channels as alert targets send_report understands."""
    from .alerts import note_token

    ch = channels if channels is not None else (state.get("admin_channels") or {})
    key = note_token()
    out = [dict({"ntfy_topic": t}, **({"ntfy_token": key, "ntfy_key_kept": True} if key else {}))
           for t in ch.get("ntfy") or []]
    out += [{"telegram_token": t["token"], "telegram_chat_id": t["chat"]} for t in ch.get("telegram") or []]
    out += [{"discord_webhook": d} for d in ch.get("discord") or []]
    return out


def send_now(headline, lines, channels=None):
    """Send to every admin channel now: [(channel, ok, detail)]."""
    from .alerts import send_report

    results = []
    for target in targets(channels):
        results += send_report(target, headline, lines, PUBLIC_URL or None, tags=("rotating_light",))
    return results


def notify(kind, headline, lines):
    """Tell the admin (at most once per EVERY[kind]), in the background. True if it's going out."""
    if not _live["on"] or not targets():
        return False
    now = time.time()
    with _lock:
        if now - _last.get(kind, 0) < EVERY.get(kind, 1800):
            return False
        _last[kind] = now
    threading.Thread(target=send_now, args=(headline, lines), daemon=True, name="booktick-health").start()
    return True


# --- What the engine reports ----------------------------------------------------
def restarted(watchers):
    notify("restart", "🔄 BookTick restarted",
           [f"{watchers} watchers loaded, checking every {state['interval_sec']} s.",
            "After a push that's expected. If you didn't push anything, the Space restarted by itself."])


def district_refused(status, minutes):
    with _lock:
        _open.setdefault("district", time.time())
    notify("district", "⚠️ District is refusing BookTick's requests",
           [f"District answered HTTP {status}, so checking is paused for everyone for {minutes} min.",
            "BookTick tries again after that, and tells you when checks are back."])


def page_loaded():
    """A page loaded: a pause or stall told about is over."""
    if not _open:
        return
    with _lock:
        since = _open.pop("district", None) or _open.pop("stalled", None)
        _open.clear()
    if since:
        notify("back", "✅ BookTick is checking again",
               [f"Pages are loading again, after about {max(1, round((time.time() - since) / 60))} min."])


def ntfy_refused():
    now = time.time()
    with _lock:
        _refused[:] = [t for t in _refused if now - t < 1800] + [now]
        many = len(_refused)
    if many >= NTFY_REFUSED:
        notify("ntfy", "⚠️ ntfy is turning alerts away",
               [f"{many} alerts in the last 30 minutes were refused by ntfy (too many messages).",
                "Those people get one catch-up alert once ntfy takes them again."])


def channels_broken(rows):
    """[(person, watcher, channel, why)] newly found unable to reach someone."""
    if not rows:
        return
    lines = [f"{who} · {what} ({channel}): {why}" for who, what, channel, why in rows[:12]]
    if len(rows) > 12:
        lines.append(f"…and {len(rows) - 12} more. Their cards say so too.")
    notify("channels", f"⚠️ {len(rows)} alert channel{'s' if len(rows) != 1 else ''} can't reach people", lines)


def watchdog():
    """Every minute: with checking on and watchers running, has a page loaded lately?"""
    while True:
        time.sleep(60)
        try:
            from .engine import _block

            last = state.get("last_check_ts") or 0
            running = any(t.get("status") == "Active" for t in list(state["tasks"].values()))
            stuck = (running and not state["paused"] and time.time() >= _block["until"]
                     and last and time.time() - last > STALLED_AFTER)
            if stuck:
                with _lock:
                    _open.setdefault("stalled", last)
                notify("stalled", "⚠️ BookTick has stopped checking",
                       [f"No District page has loaded for {round((time.time() - last) / 60)} min, though checking is on.",
                        "If it doesn't come back by itself, restart the Space."])
        except Exception as e:  # the watchdog itself must keep going
            print(f"Health watchdog: {e}", flush=True)


def start():
    """Health alerts on, from the running app only."""
    _live["on"] = True
    threading.Thread(target=watchdog, daemon=True, name="booktick-health-watchdog").start()
