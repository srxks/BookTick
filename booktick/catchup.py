"""Alerts ntfy turned away, sent again once it takes them.

ntfy.sh gives each internet address (or, with NTFY_TOKEN, each account) a daily allowance and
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
