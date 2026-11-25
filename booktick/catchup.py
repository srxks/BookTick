"""Alerts ntfy turned away, sent again once it takes them.

ntfy.sh gives each internet address (or, with a key, each account) a daily allowance and
answers HTTP 429 once it's used up. Every BookTick user's ntfy alert comes from this Space,
so on a busy day the free allowance runs out and alerts stop reaching phones. A watcher whose
ntfy alert was turned away is marked owed (ntfy_owed). From the engine's housekeeping, once a
minute (arm):

- an owed watcher whose bookings are no longer open is let off: there's nothing true to say
  (when they reopen, its own alert says so); so is one owed longer than MAX_AGE (bookings open
  "now" hours later is news to nobody);
- otherwise a few owed watchers are armed (catchup): at their next check that finds seats, the
  engine sends one alert with what's open then, to ntfy only (their other channels got the
  first one). If those get through, every other owed watcher is armed; if ntfy turns them away
  again, nothing more is tried for WAIT seconds.

Only ntfy refusing an alert for too many messages makes a watcher owed (engine.note_ntfy), and
the debt is cleared as soon as its catch-up is decided (engine.check_task): if ntfy refuses that
too, it's owed again. (A catch-up held back behind priority people used to be decided twice.)
"""
import time

from .core import add_log

PROBES = 3       # owed watchers tried first, before ntfy is known to take alerts again
WAIT = 900       # after ntfy turns an alert away, wait this long before trying again
STALE = 600      # an armed watcher that hasn't sent by then (no check found seats) is armed again later
MAX_AGE = 3 * 3600  # a catch-up still owed after this long isn't sent at all

_state = {"blocked_until": 0.0, "taking": False}


def arm(tasks, now=None):
    """Mark owed watchers to send their alert at their next check. Call with tasks_lock held.
    Returns True when a watcher's saved state changed."""
    now = now or time.time()
    changed = False
    owed = []
    for task in tasks.values():
        if not task.get("ntfy_owed"):
            continue
        if (task.get("status") != "Active" or not task.get("ntfy_topic") or task.get("phase") != "open"
                or now - float(task["ntfy_owed"]) > MAX_AGE):
            task.pop("ntfy_owed", None)  # nothing true (or timely) to send now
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
# "ntfy_token") until its owner saves it again (the page sets ntfy up then), or adds Telegram or Discord (handlers.edit_watcher
# starts it again). Each topic is told once, by ntfy (with BookTick's notes key when there is one), as soon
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
                    "(its free service can't take every alert BookTick sends). Tap Resume on this watcher: "
                    "BookTick sets up ntfy for you and it starts watching again.",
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


RENEW_EVERY = 1800  # a new account for notes at most this often, so a broken ntfy can't make it loop


def renew_note_account():
    """BookTick's notes ran out of messages: sign up a new free ntfy account for them (ntfy's
    maintainer allowed a new account once one's allowance is used up). True if it did."""
    from . import alerts, engine

    if engine._thread is None or not engine._thread.is_alive():
        return False  # only the running app makes accounts (never a test)
    if time.time() - alerts._note["made_at"] < RENEW_EVERY:
        return False
    alerts._note["made_at"] = time.time()  # even if it fails: wait before trying again
    try:
        alerts.new_note_account()
    except Exception as e:
        add_log(f"⚠️ Couldn't make a new ntfy account for BookTick's notes: {e}", owners=())
        return False
    add_log("🔑 BookTick's notes had used up today's ntfy messages, so a new free ntfy account sends them now.",
            owners=())
    _status["at"] = 0.0  # ask ntfy about it soon
    return True


NOTE_TITLE = "⏸ BookTick paused your watcher"
NOTE_BODY = ("ntfy couldn't take all of BookTick's alerts, so yours might not reach you. To fix it, open BookTick "
             "and tap Resume on your watcher. That's it: it starts watching again straight away.")


def _tell(topic, ids):
    from .alerts import rate_limited, send_ntfy_notice
    from .config import PUBLIC_URL
    from .core import state, tasks_lock
    from .storage import save_tasks

    results = send_ntfy_notice(topic, NOTE_TITLE, NOTE_BODY, click=PUBLIC_URL or None)
    delivered = any(ok for _, ok, _ in results)
    if not delivered:  # why, for the admin's engine card (ntfy_status_rows)
        _state["note_error"] = (time.time(), next((str(detail) for _, ok, detail in results if not ok), "no answer"))
    if rate_limited(results) and renew_note_account():
        with tasks_lock:  # try these again at the next minute, with the new account
            for tid in ids:
                task = state["tasks"].get(tid)
                if task is not None:
                    task.pop("ntfy_telling", None)
        return
    with tasks_lock:
        for tid in ids:
            task = state["tasks"].get(tid)
            if task is not None and delivered:
                task["ntfy_told"] = True
        if delivered:
            save_tasks()
    heard(rate_limited(results), delivered)


# ---------------------------------------------------------------------------
# ntfy's own answer, for the admin's engine card
# ---------------------------------------------------------------------------
# How much of ntfy's allowance is left: for this Space's internet address (alerts and notes sent
# without a key) and for BookTick's notes account. Asked from the Space itself, in the
# background, at most once a minute, and only while the engine runs (so never from tests).
STATUS_EVERY = 60
_status = {"at": 0.0, "busy": False, "space": None, "note": None}


def _ask_ntfy():
    from .alerts import note_token, ntfy_account

    try:
        for name, token in (("space", None), ("note", note_token())):
            if name == "note" and not token:
                _status["note"] = None
                continue
            try:
                _status[name] = ntfy_account(token, timeout=6)
            except ValueError:
                _status[name] = {"error": "ntfy didn't accept the key"}
            except Exception as e:
                _status[name] = {"error": f"couldn't ask ntfy ({type(e).__name__})"}
        _status["at"] = time.time()
    finally:
        _status["busy"] = False


def refresh_status(now=None):
    """Ask ntfy again in the background, when the last answer is over a minute old."""
    import threading

    from . import engine

    now = now or time.time()
    running = engine._thread is not None and engine._thread.is_alive()
    if not running or _status["busy"] or now - _status["at"] < STATUS_EVERY:
        return
    _status["busy"] = True
    threading.Thread(target=_ask_ntfy, daemon=True, name="booktick-ntfy-status").start()


def describe_allowance(info, now=None):
    if info is None:
        return "Checking…"
    if info.get("error"):
        return info["error"]
    if info.get("left") is None or not info.get("limit"):
        return "ntfy didn't say"
    text = f"{info['left']} of {info['limit']} messages left"
    reset = info.get("reset_at")
    if reset:
        mins = max(0, int((reset - (now or time.time())) // 60))
        text += f" · resets in {mins // 60} h {mins % 60} min" if mins >= 60 else f" · resets in {mins} min"
    return text


def ntfy_status_rows(now=None):
    """[(label, value)] for the admin's engine card: what ntfy says is left, and why the last
    note didn't go (if one didn't). Never waits on ntfy: it shows the last answer."""
    from .alerts import note_token

    now = now or time.time()
    refresh_status(now)
    rows = [("BookTick's shared ntfy (sent without a key)", describe_allowance(_status["space"], now))]
    if note_token():
        rows.append(("BookTick's notes account", describe_allowance(_status["note"], now)))
    error = _state.get("note_error")
    if error:
        mins = int((now - error[0]) // 60)
        rows.append(("Last note that didn't go", f"{mins} min ago: {error[1]}" if mins else f"just now: {error[1]}"))
    return rows


# Each person's own ntfy allowance (their key), for their watcher card: asked in the background,
# one key at a time, at most every KEY_EVERY seconds per key, and only while the engine runs.
KEY_EVERY = 600
_keys = {}         # key -> {"at": when ntfy was asked, "info": its answer}
_key_queue = []    # keys waiting to be asked
_key_worker = {"busy": False}


def _ask_keys():
    from .alerts import ntfy_account

    try:
        while _key_queue:
            key = _key_queue.pop(0)
            try:
                info = ntfy_account(key, timeout=6)
            except ValueError:
                info = {"error": "ntfy doesn't accept this key any more"}
            except Exception:
                info = _keys.get(key, {}).get("info")  # keep the last answer
            _keys[key] = {"at": time.time(), "info": info}
            time.sleep(1)  # gently: one key a second
    finally:
        _key_worker["busy"] = False


def key_allowance(key, now=None):
    """What ntfy last said about this key's account (None until it's been asked). Asks again
    in the background when that's over KEY_EVERY old. Never waits on ntfy."""
    import threading

    from . import engine

    from . import keys
    from .alerts import auth_paused

    if not key:
        return None
    now = now or time.time()
    entry = _keys.get(key)
    if not keys.usable(key) or auth_paused():
        return entry["info"] if entry else None  # never ask ntfy with a key it may refuse (alerts.AUTH_PAUSE)
    stale = not entry or now - entry["at"] > KEY_EVERY
    running = engine._thread is not None and engine._thread.is_alive()
    if stale and running and key not in _key_queue:
        _key_queue.append(key)
        if not _key_worker["busy"]:
            _key_worker["busy"] = True
            threading.Thread(target=_ask_keys, daemon=True, name="booktick-ntfy-keys").start()
    return entry["info"] if entry else None
