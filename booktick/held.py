"""Shows listed before their seats are on sale.

District can list a show with seats a little before the cinema releases them: its seat map then
has every seat held, and nothing can be booked. An alert that announces shows (bookings open, a
show added, a cinema opening) still goes out straight away, and says which of its shows aren't
on sale yet (mark: "held"). Those are read again every RECHECK seconds (watch), and the moment
the cinema releases their seats, everyone who was told gets a "Seats on sale" alert
(engine.seats_on_sale).
"""
import threading
import time

from . import seatmap

RECHECK = 45                 # a held show's seats are read again this often
GIVE_UP = 3 * 3600           # one still held after this long is dropped quietly
MARKED = 4                   # shows read for one alert at most (the first ones it lists)
KINDS = ("opened", "reopened", "new_shows", "also_open", "spread", "cinema_reopened")  # alerts that announce shows

_held = {}       # show link -> {"show", "since", "next", "told": {watcher id: (place, date, cinema link)}}
_lock = threading.Lock()
_loop = {"thread": None}


def all_held(body):
    """A seat map that came back with seats, none of them free."""
    sections = seatmap.seat_rows(body) if isinstance(body, dict) else []
    return bool(sections) and seatmap.counts(sections)[0] == 0


def mark(task_id, shows, place, date, cinema_url):
    """An alert's shows, the first few read (shared with everyone else on them): one whose seats
    are all held gets "held": True, and is watched until they're released. Unchanged when seats
    can't be read: the alert never waits on this for long, and never doesn't go."""
    if not (seatmap.enabled() and seatmap.running()) or seatmap.struggling():
        return shows
    out = []
    for i, show in enumerate(shows):
        url = show.get("url") or ""
        if i < MARKED and "/seat-layout/" in url:
            try:
                _, body = seatmap.read_seats(url, show.get("seen_at"))
                if all_held(body):
                    show = dict(show, held=True)
                    # its own cinema, for the alert when they're released (a city's alert names several)
                    watch(task_id, show, show.get("cinema") or place, date, show.get("cinema_url") or cinema_url)
            except Exception as e:  # the alert goes out anyway
                print(f"Couldn't read a new show's seats: {e}", flush=True)
        out.append(show)
    return out


def watch(task_id, show, place, date, cinema_url):
    now = time.time()
    with _lock:
        entry = _held.setdefault(show["url"], {"show": show, "since": now, "next": now + RECHECK, "told": {}})
        entry["told"][task_id] = (place, date, cinema_url)
        if _loop["thread"] is None or not _loop["thread"].is_alive():
            _loop["thread"] = threading.Thread(target=loop, daemon=True, name="booktick-held")
            _loop["thread"].start()


def loop():
    while True:
        time.sleep(5)
        try:
            now = time.time()
            with _lock:
                due = [url for url, e in _held.items() if e["next"] <= now]
            for url in due:
                check(url)
        except Exception as e:  # the loop itself must keep going
            print(f"Held seats check: {e}", flush=True)


def check(url, now=None):
    """Read a held show again: when its seats are on sale, tell everyone who was told it was held."""
    from .engine import seats_on_sale

    now = now or time.time()
    with _lock:
        entry = _held.get(url)
        if entry is None:
            return
        start = entry["show"].get("start")
        if now - entry["since"] > GIVE_UP or (start is not None and start.timestamp() <= now):
            del _held[url]  # the show started, or it's been held for hours: nothing more to say
            return
        entry["next"] = now + RECHECK
    try:
        _, body = seatmap.read_seats(url, now)
    except Exception:
        return  # read again next time
    sections = seatmap.seat_rows(body) if isinstance(body, dict) else []
    if not sections or all_held(body):
        return
    free, total = seatmap.counts(sections)
    with _lock:
        entry = _held.pop(url, None)
    if entry is None:
        return
    show = dict(entry["show"], avail=free, total=total, held=False)
    for task_id, (place, date, cinema_url) in entry["told"].items():
        seats_on_sale(task_id, show, place, date, cinema_url)


def watching():
    with _lock:
        return len(_held)


def forget_all():
    with _lock:
        _held.clear()
