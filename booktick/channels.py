"""Alert channels that can't reach their person: a Telegram bot token that was rejected, a chat id
that's wrong, a bot they blocked, a Discord webhook that was deleted, an ntfy topic refused.

They're found two ways:
- note: every alert, note and question sent says how each channel did. A refusal that only the
  person can fix (classify) marks that channel on the watcher ("channel_problems"); the next one
  that goes through clears it.
- check: once a day per channel, quietly, without sending anything: Telegram's getMe (is the bot
  token still good?) and getChat (can the bot reach that chat?), and a GET of the Discord webhook.

A marked channel shows in red on the watcher's card, the person is told once on another of their
channels that works (when they have one), and the admin hears about new ones (health.py).
"""
import threading
import time
from urllib.parse import urlparse

import requests

from .core import redact, state, tasks_lock

CHECK_EVERY = 24 * 3600   # each channel is checked quietly this often
CHECK_PER_MINUTE = 10     # channels checked per housekeeping minute
NAMES = {"ntfy": "ntfy", "Telegram": "Telegram", "Discord": "Discord"}
_checked = {}             # (channel, key) -> when it was last checked
_found = []               # new problems since the admin was last told: (person, watcher, channel, why)
_lock = threading.Lock()


def classify(channel, detail):
    """(kind, what to tell the person) when a refusal is something only they can fix, else None
    (a timeout, a rate limit, anything that may pass by itself)."""
    d = str(detail or "").lower().strip()
    if channel == "Telegram":
        if d in ("unauthorized", "not found", "http 401", "http 404"):
            return "token", "the bot token was rejected (the bot may have been deleted, or the token is wrong)"
        if "chat not found" in d:
            return "chat", "that chat wasn't found: open your bot in Telegram, tap Start, and check the chat id"
        if "bot was blocked" in d:
            return "blocked", "the bot is blocked in Telegram: unblock it"
        if "can't send messages to the bot" in d or "bots can't send messages to bots" in d:
            return "bot_chat", "the chat id belongs to a bot, not to you: use your own chat id"
        if "kicked" in d or "not a member" in d or "not enough rights" in d or "have no rights" in d:
            return "rights", "the bot can't post in that chat any more: add it back, with permission to post"
        if "deactivated" in d:
            return "gone", "that Telegram account was deleted"
        return None
    if channel == "Discord":
        if "unknown webhook" in d or "invalid webhook token" in d or d in ("http 401", "http 404"):
            return "webhook", "the webhook was deleted or its link is wrong: make a new one in Discord"
        return None
    if channel == "ntfy":
        if d in ("unauthorized", "http 401"):
            return "key", "ntfy rejected the key: tap Edit and save the watcher again to set ntfy up afresh"
        if d in ("forbidden", "http 403"):
            return "topic", "ntfy refused the topic (someone may have reserved it): pick another topic"
    return None


def note(task, results):
    """After something was sent on a watcher's channels: mark the ones only the person can fix,
    clear the ones that worked. Call with tasks_lock held. Returns the newly marked [(channel, why)]."""
    problems = dict(task.get("channel_problems") or {})
    new = []
    for channel, ok, detail in results:
        if channel not in NAMES:
            continue
        if ok:
            problems.pop(channel, None)
            continue
        found = classify(channel, detail)
        if found and (problems.get(channel) or {}).get("kind") != found[0]:
            problems[channel] = {"kind": found[0], "why": found[1], "since": time.time()}
            new.append((channel, found[1]))
    if problems != (task.get("channel_problems") or {}):
        if problems:
            task["channel_problems"] = problems
        else:
            task.pop("channel_problems", None)
    if new:
        with _lock:
            _found.extend((task.get("user_label") or "Someone", task.get("movie_filter") or "any movie", c, why)
                          for c, why in new)
    return new


def working_channels(task):
    """The person's other channels with no problem marked: {"ntfy_topic": …} style targets."""
    problems = task.get("channel_problems") or {}
    out = []
    if (task.get("ntfy_topic") or "").strip() and "ntfy" not in problems:
        out.append({k: task.get(k) for k in ("ntfy_topic", "ntfy_token", "ntfy_key_kept", "ntfy_key_dead")})
    if task.get("telegram_token") and task.get("telegram_chat_id") and "Telegram" not in problems:
        out.append({k: task.get(k) for k in ("telegram_token", "telegram_chat_id")})
    if task.get("discord_webhook") and "Discord" not in problems:
        out.append({"discord_webhook": task.get("discord_webhook")})
    return out


def tell(task_id, channel, why):
    """Tell the person once, on another channel of theirs that works, that this one doesn't."""
    from .alerts import send_report
    from .config import PUBLIC_URL

    with tasks_lock:
        task = state["tasks"].get(task_id)
        if task is None:
            return
        problem = (task.get("channel_problems") or {}).get(channel) or {}
        if problem.get("told"):
            return
        snapshot = dict(task)
    others = working_channels(snapshot)
    if not others:
        return  # no other way to reach them: their card says it
    movie = snapshot.get("movie_filter") or "your"
    results = []
    for target in others:
        results += send_report(target, f"⚠️ Your {channel} alerts aren't reaching you",
                               [f"BookTick couldn't send your {movie} watcher's alert to {channel}: {why}.",
                                "Open BookTick, tap Edit on the watcher and fix it, then tap Send test alert."],
                               PUBLIC_URL or None, tags=("warning",))
    if any(ok for _, ok, _ in results):
        with tasks_lock:
            task = state["tasks"].get(task_id)
            if task is not None and channel in (task.get("channel_problems") or {}):
                task["channel_problems"][channel]["told"] = True


def after_send(task_id, results):
    """note() a watcher's results and, for a new problem, tell the person (in the background)."""
    from . import outbox
    from .storage import save_tasks

    with tasks_lock:
        task = state["tasks"].get(task_id)
        if task is None:
            return
        before = task.get("channel_problems")
        new = note(task, results)
        if new or before != task.get("channel_problems"):
            save_tasks()
    for channel, why in new:
        outbox.send(f"channel-note:{task_id}", lambda c=channel, w=why: tell(task_id, c, w))


def taken_found():
    """The new problems since the last call, for the admin's health alert."""
    with _lock:
        found = list(_found)
        _found.clear()
    return found


def summary(tasks):
    """(watchers, people) with a channel marked, for the admin's engine card."""
    marked = [t for t in tasks if t.get("channel_problems") and t.get("status") in ("Active", "Paused")]
    return len(marked), len({t.get("owner") for t in marked})


# --- The quiet daily check ----------------------------------------------------------
def probe(channel, key):
    """Check one channel without sending anything: [("Telegram"/"Discord", ok, detail)] (empty when
    it couldn't tell, e.g. no connection)."""
    from .alerts import response_error

    try:
        if channel == "Telegram":
            token, chat = key
            res = requests.get(f"https://api.telegram.org/bot{token}/getMe", timeout=10)
            if not res.ok:
                return [("Telegram", False, response_error(res))] if res.status_code in (401, 404) else []
            res = requests.get(f"https://api.telegram.org/bot{token}/getChat", params={"chat_id": chat}, timeout=10)
            if res.ok:
                return [("Telegram", True, "reachable")]
            return [("Telegram", False, response_error(res))] if res.status_code in (400, 403) else []
        res = requests.get(key, timeout=10)
        if res.ok:
            return [("Discord", True, "reachable")]
        return [("Discord", False, response_error(res))] if res.status_code in (401, 404) else []
    except Exception as e:
        secret = key[0] if channel == "Telegram" else key
        print(f"Channel check failed: {redact(e, secret, urlparse(str(secret)).path)}", flush=True)
        return []


def check(tasks, now=None):
    """Housekeeping: the next few channels due a quiet check, in the background. Call with
    tasks_lock held. Only the running app checks (never a test)."""
    from . import engine

    if engine._thread is None or not engine._thread.is_alive():
        return
    now = now or time.time()
    due = {}
    for tid, task in tasks.items():
        if task.get("status") not in ("Active", "Paused") or task.get("kind") == "tracker":
            continue
        if task.get("telegram_token") and task.get("telegram_chat_id"):
            key = ("Telegram", (str(task["telegram_token"]).strip(), str(task["telegram_chat_id"]).strip()))
            due.setdefault(key, []).append(tid)
        if task.get("discord_webhook"):
            due.setdefault(("Discord", str(task["discord_webhook"]).strip()), []).append(tid)
    picked = [(k, ids) for k, ids in due.items() if now - _checked.get(k, 0) >= CHECK_EVERY][:CHECK_PER_MINUTE]
    for k, _ in picked:
        _checked[k] = now
    if picked:
        threading.Thread(target=_check, args=(picked,), daemon=True, name="booktick-channel-check").start()


def _check(picked):
    for (channel, key), ids in picked:
        results = probe(channel, key)
        if not results:
            continue
        ok = results[0][1]
        for tid in ids:
            if ok:
                # getChat can't tell a blocked bot or a bot's own chat id: those clear on a real send.
                with tasks_lock:
                    task = state["tasks"].get(tid)
                    problem = ((task or {}).get("channel_problems") or {}).get(channel) or {}
                if problem.get("kind") not in ("token", "chat", "webhook"):
                    continue
            after_send(tid, results)
