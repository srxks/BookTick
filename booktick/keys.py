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

FAILED_WAIT = 120  # after ntfy refuses a key: it allows about one failed login a minute per address
_lock = threading.Lock()
_worker = {"busy": False}
TITLE = "🔑 Open BookTick to reconnect ntfy"
BODY = ("The free ntfy connection BookTick set up for you expired after 3 days (our mistake, now fixed). "
        "Open BookTick once on the phone or browser you used before, and it reconnects by itself.")


def usable(key):
    """Has ntfy confirmed this key works (and it hasn't expired since)? Only such keys are sent."""
    key = str(key or "").strip()
    ws = [t for t in list(state["tasks"].values()) if str(t.get("ntfy_token") or "").strip() == key]
    return bool(key and ws and any(t.get("ntfy_key_kept") for t in ws) and not any(t.get("ntfy_key_dead") for t in ws))


def keep(tasks):
    """Housekeeping: confirm (and make permanent) the keys not known to work, one worker at a time,
    newest first (likeliest to still work). Call with tasks_lock held. Each key ntfy refuses counts
    as a failed login from this Space, so after one the worker waits FAILED_WAIT, and while ntfy is
    refusing logins (alerts.auth_paused) it waits that out: failures never outrun ntfy's refill."""
    from . import engine

    if engine._thread is None or not engine._thread.is_alive() or _worker["busy"]:
        return
    newest = {}
    for task in tasks.values():
        key = str(task.get("ntfy_token") or "").strip()
        if key and task.get("status") in ("Active", "Paused") and not task.get("ntfy_key_kept") \
                and not task.get("ntfy_key_dead"):
            newest[key] = max(newest.get(key, 0), float(task.get("created_ts") or 0))
    due = sorted(newest, key=lambda k: -newest[k])
    if due:
        _worker["busy"] = True
        threading.Thread(target=_keep, args=(due,), daemon=True, name="booktick-ntfy-keys").start()


def _keep(keys):
    from .alerts import auth_paused, ntfy_keep_key
    from .storage import save_tasks

    try:
        for key in keys:
            while auth_paused():
                time.sleep(10)
            lasts = ntfy_keep_key(key)
            if lasts is None:
                time.sleep(5)  # ntfy didn't answer (or is refusing logins): this key's turn comes again later
                continue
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
            time.sleep(1 if lasts else FAILED_WAIT)
    finally:
        _worker["busy"] = False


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
