"""Has BookTick been helpful? A one-tap yes or no from each person who has had an alert.

- Asked once per person (not per watcher), on their own alert channels, a few people a minute
  (engine housekeeping, ask). On ntfy the 👍/👎 buttons answer straight from the notification;
  on Telegram and Discord they're links to a small page that records the answer.
- On the website, someone who has had an alert and hasn't answered sees the same question at the
  top of their Watchers (views.feedback_html), until they answer.
- The answer is kept on each of their watchers ("feedback": {"answer", "ts", "via"}), so it's
  saved with them; a later "tell us more" can go to just the ones who said no.
- The admin sees the count in Settings (counts).

A watcher's action token (actions.py) says whose answer a button press is, so no new secrets.
"""
import html
import time
from urllib.parse import urlparse

import requests

from .config import APP_NAME, BRAND_DISCORD_COLOR, PUBLIC_URL
from .core import add_log, redact, state, tasks_lock

ANSWERS = ("yes", "no")
ASK_PER_MINUTE = 8      # people asked per housekeeping minute, so ntfy and Telegram aren't hit all at once
ASK_RETRY = 600         # a question that reached none of their channels is tried again after this
TITLE = "Has BookTick been helpful for you?"
BODY = "One tap is enough 👇"


def people(tasks):
    """{owner: [their watchers]} for everyone with a watcher (seat trackers aside). `tasks` is the
    watchers by id, or a list of them."""
    out = {}
    for task in (tasks.values() if isinstance(tasks, dict) else tasks):
        if task.get("owner") and task.get("kind") != "tracker":
            out.setdefault(task["owner"], []).append(task)
    return out


def answer_of(watchers):
    """The person's latest answer ("yes" / "no") or None."""
    found = [w["feedback"] for w in watchers if isinstance(w.get("feedback"), dict) and w["feedback"].get("answer")]
    return max(found, key=lambda f: f.get("ts", 0))["answer"] if found else None


def alerted(watchers):
    return any(int(w.get("alert_count") or 0) > 0 for w in watchers)


def should_ask(watchers):
    """Had an alert, hasn't answered, and the website card or a message is due."""
    return alerted(watchers) and answer_of(watchers) is None


def counts(tasks):
    """{"yes", "no", "asked", "waiting"}: people who said yes / no, were asked and haven't
    answered, and have had an alert but haven't been asked yet."""
    out = {"yes": 0, "no": 0, "asked": 0, "waiting": 0}
    for watchers in people(tasks).values():
        answer = answer_of(watchers)
        if answer:
            out[answer] += 1
        elif alerted(watchers):
            out["asked" if any(w.get("feedback_asked") for w in watchers) else "waiting"] += 1
    return out


def ask_again(tasks):
    """Put everyone who was asked and hasn't answered back in line (ask sends it, a few a minute).
    Call with tasks_lock held. Returns how many people."""
    again = 0
    for watchers in people(tasks).values():
        if answer_of(watchers) is None and any(w.get("feedback_asked") for w in watchers):
            for w in watchers:
                w.pop("feedback_asked", None)
                w.pop("feedback_asking", None)
            again += 1
    return again


def record(token_or_owner, answer, via, by_owner=False):
    """Save someone's answer on all their watchers. (ok, message for them)."""
    from .actions import find
    from .storage import save_tasks

    if answer not in ANSWERS:
        return False, "That answer isn't one of the choices."
    with tasks_lock:
        if by_owner:
            owner = token_or_owner
        else:
            task = find(token_or_owner)
            owner = (task or {}).get("owner")
        watchers = people(state["tasks"]).get(owner) if owner else None
        if not watchers:
            return False, "That watcher no longer exists, but thanks for answering!"
        before = answer_of(watchers)
        for w in watchers:
            w["feedback"] = {"answer": answer, "ts": time.time(), "via": via}
        save_tasks()
        name = watchers[0].get("user_label") or "Someone"
    if before != answer:
        add_log(f"🗳️ [{name}] BookTick has been helpful: {'yes 👍' if answer == 'yes' else 'no 👎'} ({via}).",
                owners=())
    return True, ("Thanks, that's great to hear! 🙌" if answer == "yes"
                  else "Thanks for telling us. We'll use it to make BookTick better.")


def ask(tasks, now=None):
    """Ask the next few people who've had an alert and haven't been asked (or whose question didn't
    reach them, a while ago). Call with tasks_lock held; the questions go in the background."""
    from . import engine, outbox

    if engine._thread is None or not engine._thread.is_alive():
        return  # only the running app asks people (never a test)
    now = now or time.time()
    due = []
    for owner, watchers in people(tasks).items():
        if not should_ask(watchers) or any(w.get("feedback_asked") for w in watchers):
            continue
        if now - max((w.get("feedback_asking") or 0) for w in watchers) < ASK_RETRY:
            continue
        due.append((owner, watchers))
    for owner, watchers in due[:ASK_PER_MINUTE]:
        for w in watchers:
            w["feedback_asking"] = now
        snapshots = [dict(w) for w in watchers]
        outbox.send(f"feedback:{owner}", lambda owner=owner, snapshots=snapshots: _ask(owner, snapshots))


def channels(watchers):
    """Each distinct place their alerts go, once: [(kind, watcher it's on)]."""
    seen, out = set(), []
    for w in watchers:
        for kind, key in (("ntfy", (w.get("ntfy_topic") or "").strip().lower()),
                          ("telegram", f"{(w.get('telegram_token') or '').strip()}|{(w.get('telegram_chat_id') or '').strip()}"),
                          ("discord", (w.get("discord_webhook") or "").strip())):
            if key and key != "|" and (kind, key) not in seen:
                seen.add((kind, key))
                out.append((kind, w))
    return out[:4]


def links(watcher, answer=None):
    token = watcher.get("action_token")
    if not PUBLIC_URL or not token:
        return None
    return f"{PUBLIC_URL}/helpful/{token}" + (f"/{answer}" if answer else "")


def send(kind, w):
    """One question to one channel: (ok, detail)."""
    from .alerts import ntfy_headers, response_error, shared_chat

    yes, no = links(w, "yes"), links(w, "no")
    if not yes:
        return False, "no public address for the buttons"
    try:
        if kind == "ntfy":
            res = requests.post("https://ntfy.sh", headers=ntfy_headers(w), timeout=10, json={
                "topic": w["ntfy_topic"].strip(), "title": TITLE, "message": BODY, "priority": 3, "tags": ["ballot_box"],
                "actions": [{"action": "http", "label": "👍 Yes", "url": yes, "method": "POST", "clear": True},
                            {"action": "http", "label": "👎 No", "url": no, "method": "POST", "clear": True}]})
            return res.ok, "sent" if res.ok else response_error(res)
        if kind == "telegram":
            chat = w["telegram_chat_id"].strip()
            if shared_chat(chat):
                return False, "a channel or group: one person's answer can't speak for everyone in it"
            res = requests.post(f"https://api.telegram.org/bot{w['telegram_token'].strip()}/sendMessage", timeout=10,
                                json={"chat_id": chat, "text": f"<b>{html.escape(TITLE)}</b>\n{html.escape(BODY)}",
                                      "parse_mode": "HTML", "reply_markup": {"inline_keyboard": [[
                                          {"text": "👍 Yes", "url": yes}, {"text": "👎 No", "url": no}]]}})
            return res.ok, "sent" if res.ok else response_error(res)
        res = requests.post(w["discord_webhook"].strip(), timeout=10, json={"embeds": [{
            "title": TITLE, "color": BRAND_DISCORD_COLOR, "footer": {"text": APP_NAME},
            "description": f"{BODY}\n\n[👍 Yes]({yes})　·　[👎 No]({no})"}]})
        ok = res.status_code in (200, 204)
        return ok, "sent" if ok else response_error(res)
    except Exception as e:
        secret = w.get("telegram_token") if kind == "telegram" else w.get("discord_webhook") if kind == "discord" else ""
        return False, redact(e, *(x for x in (secret, urlparse(secret or "").path) if x))


def _ask(owner, snapshots):
    from .storage import save_tasks

    results = [(kind, *send(kind, w)) for kind, w in channels(snapshots)]
    delivered = any(ok for _, ok, _ in results)
    with tasks_lock:
        watchers = people(state["tasks"]).get(owner) or []
        for w in watchers:
            if delivered:
                w["feedback_asked"] = time.time()
        if delivered:
            save_tasks()
    if delivered:
        name = snapshots[0].get("user_label") or "Someone"
        add_log(f"🗳️ [{name}] asked whether BookTick has been helpful "
                f"({', '.join(k for k, ok, _ in results if ok)}).", owners=())


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{app}</title>
<style>
  :root {{ color-scheme: light dark; --bg: #f4f4f9; --card: #fff; --text: #161729; --muted: #686a82; --line: #e6e6ef; }}
  @media (prefers-color-scheme: dark) {{ :root {{ --bg: #0b0c16; --card: #151624; --text: #ececf4; --muted: #9a9cb5; --line: #2c2d44; }} }}
  body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 16px; box-sizing: border-box;
         background: var(--bg); color: var(--text); font: 16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }}
  main {{ width: 100%; max-width: 420px; padding: 24px; border-radius: 18px; background: var(--card); border: 1px solid var(--line); }}
  h1 {{ margin: 0 0 6px; font-size: 1.2rem; }} p {{ margin: 0 0 16px; color: var(--muted); }}
  form {{ display: inline; }} button {{ height: 44px; padding: 0 18px; border-radius: 12px; border: 1px solid var(--line);
  background: var(--card); color: var(--text); font: inherit; font-weight: 650; cursor: pointer; margin-right: 8px; }}
  a {{ color: inherit; }}
</style></head><body><main><h1>{heading}</h1><p>{body}</p>{extra}</main></body></html>"""


def page_html(token, message, answer):
    other = "no" if answer == "yes" else "yes"
    change = (f'<form method="post" action="/helpful/{html.escape(token)}/{other}"><button type="submit">'
              f'Change to {"👎 No" if other == "no" else "👍 Yes"}</button></form>') if answer else ""
    home = f'<p style="margin-top:16px"><a href="{html.escape(PUBLIC_URL or "/")}">Open {APP_NAME}</a></p>'
    return PAGE.format(app=APP_NAME, heading=html.escape(message), body="", extra=change + home)


def register(app):
    """/helpful/<token>/<yes|no>: ntfy's buttons POST it; Telegram and Discord open it (a GET)."""
    from fastapi.responses import HTMLResponse

    def answer_page(token, answer, via):
        ok, message = record(token, answer, via)
        return HTMLResponse(page_html(token, message, answer if ok else None), status_code=200 if ok else 404)

    @app.post("/helpful/{token}/{answer}", response_class=HTMLResponse)
    def helpful_post(token: str, answer: str):
        return answer_page(token, answer, "button")  # ntfy's buttons, or the page's "change" button

    @app.get("/helpful/{token}/{answer}", response_class=HTMLResponse)
    def helpful_get(token: str, answer: str):
        return answer_page(token, answer, "link")
