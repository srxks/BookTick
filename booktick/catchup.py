"""Alerts ntfy turned away, sent again once it takes them.

ntfy.sh gives each internet address (or, with a key, each account) a daily allowance and
answers HTTP 429 once it's used up. Every BookTick user's ntfy alert comes from this Space,
so on a busy day the free allowance runs out and alerts stop reaching phones. A watcher whose
ntfy alert was turned away is marked owed (ntfy_owed). From the engine's housekeeping, once a
minute (arm):

- an owed watcher whose bookings are no longer open is let off: there's nothing true to say
  (when they reopen, its own alert says so);
- otherwise a few owed watchers are armed (catchup): at their next check that finds seats, the
  engine sends one alert with what's open then, to ntfy only (their other channels got the
  first one). If those get through, every other owed watcher is armed; if ntfy turns them away
  again, nothing more is tried for WAIT seconds.
"""
import time

from .core import add_log

PROBES = 3       # owed watchers tried first, before ntfy is known to take alerts again
WAIT = 900       # after ntfy turns an alert away, wait this long before trying again
STALE = 600      # an armed watcher that hasn't sent by then (no check found seats) is armed again later

_state = {"blocked_until": 0.0, "taking": False, "migrated": False}


def owed_before(task):
    """A watcher whose last alert failed before watchers were marked owed (this version)."""
    log = task.get("alert_log") or []
    return bool(task.get("ntfy_topic") and log and log[-1].get("ok") is False and task.get("phase") == "open")


def arm(tasks, now=None):
    """Mark owed watchers to send their alert at their next check. Call with tasks_lock held.
    Returns True when a watcher's saved state changed."""
    now = now or time.time()
    changed = False
    if not _state["migrated"]:
        _state["migrated"] = True
        for task in tasks.values():
            if task.get("status") == "Active" and not task.get("ntfy_owed") and owed_before(task):
                task["ntfy_owed"] = log_time(task)
                changed = True
    owed = []
    for task in tasks.values():
        if not task.get("ntfy_owed"):
            continue
        if task.get("status") != "Active" or not task.get("ntfy_topic") or task.get("phase") != "open":
            task.pop("ntfy_owed", None)  # nothing true to send now
            task.pop("catchup", None)
            changed = True
        else:
            owed.append(task)
    if not owed:
        return changed
    if now < _state["blocked_until"]:
        for task in owed:
            task.pop("catchup", None)  # ntfy is still turning them away
        return changed
    if any(now - (task.get("catchup") or 0) < STALE for task in owed if task.get("catchup")):
        return changed  # some armed lately: wait to hear how they went
    batch = owed if _state["taking"] else sorted(owed, key=lambda t: t["ntfy_owed"])[:PROBES]
    for task in batch:
        task["catchup"] = now
    return changed


def heard(rate_limited, delivered):
    """How an ntfy alert went: turned away for too many (rate_limited), or delivered."""
    if rate_limited:
        if _state["taking"] or time.time() >= _state["blocked_until"]:
            add_log("⚠️ ntfy.sh turned BookTick's alerts away (its daily allowance for this Space is used up). "
                    "They're sent again once it takes them; Telegram and Discord alerts aren't affected.", owners=())
        _state.update(blocked_until=time.time() + WAIT, taking=False)
    elif delivered:
        _state["taking"] = True


def log_time(task):
    log = task.get("alert_log") or []
    return (log[-1].get("ts") if log else None) or time.time()


# ---------------------------------------------------------------------------
# Watchers ntfy alone can't be trusted to reach
# ---------------------------------------------------------------------------
# A watcher whose only channel is ntfy, with no key of its own, shares the Space's small free
# allowance with everyone, so on a busy day its alerts don't arrive. It's paused (paused_for
# "ntfy_token") until its owner taps Connect ntfy, or adds Telegram or Discord (handlers.edit_watcher
# starts it again). Each topic is told once, by ntfy (with NTFY_NOTE_TOKEN when it's set), as soon
# as ntfy takes the note (at most TELL_BATCH a minute).
TELL_BATCH = 20
TELL_RETRY = 600


def pause_unreachable(tasks):
    """Pause the watchers ntfy alone can't be trusted to reach. Call with tasks_lock held.
    Returns True if any was paused."""
    from .alerts import ntfy_alone

    paused = False
    for task in tasks.values():
        if task.get("kind") != "tracker" and task.get("status") == "Active" and ntfy_alone(task):
            task.update(status="Paused", paused_for="ntfy_token")
            task.pop("catchup", None)
            add_log(f"⏸ [{task.get('user_label') or 'Watcher'}] Paused: ntfy alone can't reach you reliably right now "
                    "(its free service can't take every alert BookTick sends). Tap Edit on this watcher, tap Connect ntfy "
                    "in the ntfy tab (one tap, free) or add Telegram, and save: it starts "
                    "watching again.",
                    (task.get("owner"),))
            paused = True
    return paused


def tell_paused(tasks, now=None):
    """Tell each paused watcher's ntfy topic why, once. Call with tasks_lock held; the notes go
    out in the background."""
    from . import outbox

    now = now or time.time()
    if now < _state["blocked_until"]:
        return
    topics = {}
    for tid, task in tasks.items():
        if (task.get("paused_for") == "ntfy_token" and task.get("status") == "Paused" and not task.get("ntfy_told")
                and now - (task.get("ntfy_telling") or 0) >= TELL_RETRY and (task.get("ntfy_topic") or "").strip()):
            topics.setdefault(task["ntfy_topic"].strip().lower(), []).append(tid)
    for topic, ids in list(topics.items())[:TELL_BATCH]:
        for tid in ids:
            tasks[tid]["ntfy_telling"] = now
        outbox.send(f"ntfy-note:{topic}", lambda topic=topic, ids=tuple(ids): _tell(topic, ids))


NOTE_TITLE = "⏸ BookTick paused your watcher"
NOTE_BODY = ("ntfy couldn't take all of BookTick's alerts, so yours might not reach you. To fix it: open BookTick, "
             "tap Edit on your watcher, tap Connect ntfy in the ntfy tab (one tap, free), and save. It starts "
             "watching again straight away.")


def _tell(topic, ids):
    from .alerts import rate_limited, send_ntfy_notice
    from .config import PUBLIC_URL
    from .core import state, tasks_lock
    from .storage import save_tasks

    results = send_ntfy_notice(topic, NOTE_TITLE, NOTE_BODY, click=PUBLIC_URL or None)
    delivered = any(ok for _, ok, _ in results)
    with tasks_lock:
        for tid in ids:
            task = state["tasks"].get(tid)
            if task is not None and delivered:
                task["ntfy_told"] = True
        if delivered:
            save_tasks()
    heard(rate_limited(results), delivered)
