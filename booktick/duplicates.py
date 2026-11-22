"""One watcher per person for the same movie, cinemas, formats, show times and dates.

What a watcher looks for (WATCHES) is also what handlers.CHANGE_LABELS calls the changes that
start a watcher over. Two of a person's open watchers that look for the same thing would send
every alert twice, so a new one (or an edit) that matches another is turned down, and copies
already saved are merged into one (merge_all, from the engine's housekeeping):

- the copy that has sent the most alerts (the oldest, when they tie) is kept, with every
  alert channel any copy had, the most alerts any allowed and the fewest seats any needed;
- buttons in alerts the other copies sent keep working (merged_tokens, see actions.find);
- copies that send to different places on the same app (two Discord webhooks, say) are left
  as they are: merging would stop alerts reaching one of them.
"""
from . import district
from .config import MAX_ALERTS
from .core import add_log, seats_min, task_cinemas, task_dates, task_formats, to_int, today_ist

OPEN_STATUSES = ("Active", "Paused")

WATCHES = [
    ("movie", lambda t: str(t.get("movie_filter") or "").strip().lower()),
    ("cinemas", lambda t: (t.get("scope"), t.get("city") if t.get("scope") == "city" else None,
                         sorted(district.cinema_id_from_url(c["url"]) or c["url"] for c in task_cinemas(t)))),
    ("formats", lambda t: sorted(f.lower() for f in task_formats(t))),
    ("show times", lambda t: sorted(t.get("time_slots") or [])),
    ("dates", lambda t: (max(task_dates(t)[0], today_ist()), task_dates(t)[-1])),
]
# Where alerts go: each is one place, so two copies with different values can't become one.
CHANNELS = {"ntfy": ("ntfy_topic",), "Telegram": ("telegram_token", "telegram_chat_id"),
            "Discord": ("discord_webhook",)}


def is_open_watcher(task):
    return task.get("kind") != "tracker" and task.get("status") in OPEN_STATUSES


def watch_key(task):
    """Whose watcher, and what it looks for."""
    return (task.get("owner"),) + tuple(repr(read(task)) for _, read in WATCHES)


def twin_of(task, tasks, skip_id=None):
    """Another open watcher of the same person that looks for the same thing, or None.
    `tasks` is any iterable of watchers (call with tasks_lock held for the live ones)."""
    key = watch_key(task)
    for other in tasks:
        if other is task or other.get("id") in (skip_id, task.get("id")) or not is_open_watcher(other):
            continue
        if watch_key(other) == key:
            return other
    return None


def channel(task, name):
    values = tuple(str(task.get(k) or "").strip() for k in CHANNELS[name])
    return values if all(values) else None


def clashes(copies):
    """The apps the copies send to different places on (["Discord"]), or []."""
    return [name for name in CHANNELS if len({channel(t, name) for t in copies} - {None}) > 1]


def merge(copies):
    """Fold copies of one watcher into the one kept. Returns (kept, removed)."""
    kept = max(copies, key=lambda t: (to_int(t.get("alert_count")) or 0, -(t.get("created_ts") or 0)))
    others = [t for t in copies if t is not kept]
    for name, keys in CHANNELS.items():
        if channel(kept, name) is None:
            found = next((channel(t, name) for t in others if channel(t, name)), None)
            if found:
                kept.update(zip(keys, found))
    if not kept.get("ntfy_token"):  # a copy that had the key to the same ntfy topic
        kept["ntfy_token"] = next((t["ntfy_token"] for t in others if t.get("ntfy_token")
                                   and (t.get("ntfy_topic") or "").lower() == (kept.get("ntfy_topic") or "").lower()), "")
        if not kept["ntfy_token"]:
            kept.pop("ntfy_token")
    kept["max_alerts"] = min(MAX_ALERTS, max(to_int(t.get("max_alerts")) or MAX_ALERTS for t in copies))
    kept["seats_min"] = min(seats_min(t) for t in copies)
    kept["alert_count"] = max(to_int(t.get("alert_count")) or 0 for t in copies)
    if any(t.get("status") == "Active" for t in copies):
        kept["status"] = "Active"
    tokens = list(kept.get("merged_tokens") or [])
    for t in others:
        tokens += [tok for tok in [t.get("action_token")] + list(t.get("merged_tokens") or []) if tok]
    if tokens:
        kept["merged_tokens"] = sorted(set(tokens))
    return kept, others


def merge_all(tasks):
    """Merge every person's copies of the same watcher in `tasks` ({id: watcher}, changed in
    place). Call with tasks_lock held. Returns how many watchers were removed."""
    groups = {}
    for tid, task in tasks.items():
        if is_open_watcher(task):
            groups.setdefault(watch_key(task), []).append(task)
    ids = {id(task): tid for tid, task in tasks.items()}
    removed = 0
    for copies in groups.values():
        if len(copies) < 2 or clashes(copies):
            continue
        kept, others = merge(copies)
        for task in others:
            tasks.pop(ids[id(task)], None)
        removed += len(others)
        what = kept.get("movie_filter") or "any movie"
        add_log(f"🧹 [{kept.get('user_label') or 'Watcher'}] You had {len(copies)} copies of the {what} watcher, so "
                f"they're one now, with every alert channel they had. Each alert comes once.", (kept.get("owner"),))
    return removed


def settings_key(task):
    """What a watcher looks for, whoever it belongs to."""
    return watch_key(dict(task, owner=None))


def topic_clash(task, tasks):
    """Another person's open watcher on the same ntfy topic that looks for something else, or None.
    An ntfy topic is just a name: everyone subscribed to it gets every message sent to it. Friends
    sharing one for the same watcher is fine; a different watcher would send each its alerts."""
    topic = (task.get("ntfy_topic") or "").strip().lower()
    if not topic:
        return None
    wants = settings_key(task)
    for other in tasks:
        if other is task or other.get("id") == task.get("id") or not is_open_watcher(other):
            continue
        if other.get("owner") == task.get("owner") or (other.get("ntfy_topic") or "").strip().lower() != topic:
            continue
        if settings_key(other) != wants:
            return other
    return None
