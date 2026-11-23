"""A watcher whose dates are far from its movie's release (RELEASE_GAP_DAYS or more): District
won't list shows that early (or the movie may be gone by then), so it would just wait.

The release date comes from District's movie lists BookTick has loaded already (the coming-soon
list the movie picker shows, and the city lists), never fetched just for this. The form warns
when a watcher is saved like that, its card says so, and watchers made before this are told
once on their own alert channels (tell_far, from the engine's housekeeping).
"""
import time

from . import district
from .config import PUBLIC_URL, RELEASE_GAP_DAYS
from .core import add_log, to_date

TELL_RETRY = 600  # a note that didn't go is tried again after this


def gap(task):
    """(release date, days between the watcher's dates and it, "before" | "after") when that's
    RELEASE_GAP_DAYS or more, else None. Before: its dates end that long before the release;
    after: they start that long after it."""
    released = district.release_of(task.get("movie_filter"))
    start, end = task.get("target_date"), task.get("target_date_to") or task.get("target_date")
    if not released or not start:
        return None
    try:
        release, first, last = to_date(released), to_date(start), to_date(end)
    except (TypeError, ValueError):
        return None
    if last < release and (release - last).days >= RELEASE_GAP_DAYS:
        return released, (release - last).days, "before"
    if first > release and (first - release).days >= RELEASE_GAP_DAYS:
        return released, (first - release).days, "after"
    return None


def span_text(days):
    """'68 days', 'about 13 months'."""
    return f"{days} days" if days < 90 else f"about {round(days / 30.4)} months"


def day_text(day):
    d = to_date(day)
    return f"{d:%a} {d.day} {d:%b %Y}"


def warning(task):
    """(title, text) for a watcher far from its movie's release, or None."""
    found = gap(task)
    if not found:
        return None
    released, days, side = found
    movie = task.get("movie_filter") or "This movie"
    if side == "before":
        return (f"{movie} releases {day_text(released)}",
                f"That's {span_text(days)} after your show dates, according to District. Cinemas don't list shows "
                "that early, so this watcher would just wait. Pick dates near the release to catch bookings opening.")
    return (f"{movie} came out {day_text(released)}",
            f"That's {span_text(days)} before your show dates, according to District. It may have left most cinemas "
            "by then, so double-check the dates.")


def tell_far(tasks, now=None):
    """Tell each open watcher far from its movie's release, once, on its own alert channels (for
    watchers made before the form warned). Call with tasks_lock held; the notes go in the background."""
    from . import engine, outbox

    if engine._thread is None or not engine._thread.is_alive():
        return  # only the running app sends notes (never a test)
    now = now or time.time()
    for tid, task in tasks.items():
        if task.get("kind") == "tracker" or task.get("status") not in ("Active", "Paused"):
            continue
        found = gap(task)
        if not found:
            continue
        key = f"{found[0]}|{task.get('target_date')}|{task.get('target_date_to') or ''}"
        if task.get("release_told") == key or now - (task.get("release_telling") or 0) < TELL_RETRY:
            continue
        task["release_telling"] = now
        outbox.send(tid, lambda tid=tid, key=key, snapshot=dict(task): _tell(tid, key, snapshot))


def _tell(tid, key, snapshot):
    from .alerts import send_report
    from .core import state, tasks_lock
    from .storage import save_tasks

    title, text = warning(snapshot) or (None, None)
    if not title:
        return
    when = day_text(snapshot["target_date"])
    if snapshot.get("target_date_to") and snapshot["target_date_to"] != snapshot["target_date"]:
        when += f" to {day_text(snapshot['target_date_to'])}"
    lines = [f"Your BookTick watcher for {snapshot.get('movie_filter')} is set for {when}.", text,
             "To change it, open BookTick and tap Edit on the watcher."]
    results = send_report(snapshot, f"📅 {title}", lines, PUBLIC_URL or None, tags=["calendar"])
    delivered = any(ok for _, ok, _ in results)
    with tasks_lock:
        task = state["tasks"].get(tid)
        if task is None:
            return
        if delivered:
            task["release_told"] = key
            save_tasks()
    if delivered:
        add_log(f"📅 [{snapshot.get('user_label') or 'Watcher'}] told: {title}, far from its show dates.",
                (snapshot.get("owner"),))
