"""ntfy keys that last.

A key ntfy hands out (POST /v1/account/token) expires 72 hours later unless it's asked for one
that doesn't ("expires": 0, ntfy's "never expires"), and using it doesn't extend it. Until 25 Nov
the page didn't ask, so every key it had made would stop working three days on. Now the page asks
for keys that never expire, and for the ones made before (keep, from housekeeping, a few a minute):

- still working: ntfy is asked to make it never expire (PATCH /v1/account/token);
- already expired: its watchers are marked ("ntfy_key_dead"). Their alerts go to ntfy without a
  key meanwhile (alerts.ntfy_token_of), so they still have a chance of arriving; the person's own
  card asks their browser for a new key the next time they open BookTick (the same swap as a key
  running low, static/ntfy_connect.js); and their topic is told once to open BookTick.

Only the running app does this (never a test).
"""
import threading
import time

from .core import add_log, state, tasks_lock

PER_MINUTE = 10
_busy = set()   # keys being looked at right now
_lock = threading.Lock()
TITLE = "🔑 Open BookTick to reconnect ntfy"
BODY = ("The free ntfy connection BookTick set up for you expired after 3 days (our mistake, now fixed). "
        "Open BookTick once on the phone or browser you used before, and it reconnects by itself.")


def keep(tasks):
    """Housekeeping: look at the next few keys not known to last. Call with tasks_lock held."""
    from . import engine

    if engine._thread is None or not engine._thread.is_alive():
        return
    due = []
    for task in tasks.values():
        key = str(task.get("ntfy_token") or "").strip()
        if (key and task.get("status") in ("Active", "Paused") and not task.get("ntfy_key_kept")
                and not task.get("ntfy_key_dead") and key not in due):
            due.append(key)
    with _lock:
        due = [k for k in due if k not in _busy][:PER_MINUTE]
        _busy.update(due)
    if due:
        threading.Thread(target=_keep, args=(due,), daemon=True, name="booktick-ntfy-keys").start()


def _keep(keys):
    from .alerts import ntfy_keep_key
    from .storage import save_tasks

    try:
        for key in keys:
            lasts = ntfy_keep_key(key)
            if lasts is None:
                continue  # ntfy didn't answer: looked at again later
            with tasks_lock:
                mine = [t for t in state["tasks"].values() if str(t.get("ntfy_token") or "").strip() == key]
                for t in mine:
                    if lasts:
                        t["ntfy_key_kept"] = True
                    else:
                        t["ntfy_key_dead"] = time.time()
                save_tasks()
            if not lasts and mine:
                tell(mine)
    finally:
        with _lock:
            _busy.difference_update(keys)


def tell(watchers):
    """Their key expired: tell each topic once (BookTick's notes key, as for other notes)."""
    from . import outbox
    from .alerts import send_ntfy_notice
    from .config import PUBLIC_URL

    topics = {}
    for t in watchers:
        topic = (t.get("ntfy_topic") or "").strip()
        if topic and not t.get("ntfy_key_told"):
            topics.setdefault(topic.lower(), (topic, []))[1].append(t)
    for topic, ts in topics.values():
        def send(topic=topic, ts=ts):
            results = send_ntfy_notice(topic, TITLE, BODY, click=PUBLIC_URL or None)
            if any(ok for _, ok, _ in results):
                with tasks_lock:
                    for t in ts:
                        t["ntfy_key_told"] = True
                add_log(f"🔑 [{ts[0].get('user_label') or 'Watcher'}] their ntfy key had expired: told to open "
                        "BookTick to reconnect.", owners=())
        outbox.send(f"ntfy-key-note:{topic.lower()}", send)


def replaced(task):
    """Another key swapped in or saved: the old one's marks go, and keep() looks at the new one
    (the page may have reused an older key that would still expire)."""
    for k in ("ntfy_key_kept", "ntfy_key_dead", "ntfy_key_told"):
        task.pop(k, None)
    problems = task.get("channel_problems") or {}
    if "ntfy" in problems:
        problems.pop("ntfy")
        if not problems:
            task.pop("channel_problems", None)
