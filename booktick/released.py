"""Which seats came free, for "seats released" alerts.

Theatres often hold whole rows back (usually the back ones) and release them before the show, and
seats people were holding come back when they don't pay. The seat counts every check reads say how
many came back, not where; a show's seats (seatmap.read_seats) say where.

Every read of a show's seats, whatever it was for, is compared with the read before it, and the
seats that came free in between are kept for a while (KEEP). A "seats released" alert names the
seats that came free around the time its page showed the count going up: "rows M–R (60 seats)"
for whole rows, "H5–H6, K12 (Elite)" for a few seats.

There's only something to compare with once a show has been read before the release, so shows on
cinema watchers' pages each get one quiet read when they're first seen (want), at most
BASELINES_PER_MINUTE, behind every read an alert is waiting for.
"""
import collections
import threading
import time

from . import rows, seatmap

KEEP = 15 * 60               # what came free is kept this long (alerts behind priority people wait)
LOOKBACK = 60                # an alert names what came free from this long before its page came
FORGET = 2 * 24 * 3600       # a show not read for this long is forgotten
FEW = 8                      # up to this many seats are named one by one; more, by row
NAMED_SHOWS = 4              # shows named in one alert at most (it lists a few more without seats)
BASELINES_PER_MINUTE = 120   # quiet first reads: ~500 shows in 4 min, alerts' own reads first
STARTUP_QUIET = 180          # none in the first minutes after a restart, while every page is checked
BASELINE_QUEUE = 20         # and never more than this many waiting, so the seat reader never looks backed up

_shows = {}       # show link -> {"at", "free": {(section, row): column bits}, "order", "came"}
_asked = set()    # show links with a quiet first read queued
_budget = {"minute": 0, "used": 0}
_lock = threading.Lock()
_started = time.time()  # the app started (this is imported when it does)


def free_bits(layout):
    """({(section, row): bits of the free columns}, [(section, row) in the layout's order],
    {(section, row, column): seat number} of the free seats) from District's seat data."""
    bits, order, numbers = {}, [], {}
    for section, lines in seatmap.seat_rows(layout):
        for row, seats in lines:
            mask = 0
            for column, is_free, number in seats:
                if is_free and column > 0:
                    mask |= 1 << column
                    numbers[(section, row, column)] = number
            bits[(section, row)] = mask
            order.append((section, row))
    return bits, order, numbers


def note(url, layout, at):
    """A read of a show's seats (seatmap calls this after each one): what came free since the
    read before it. `at` is when the read began; a slower, older read finishing late is ignored."""
    bits, order, numbers = free_bits(layout)
    if not order:
        return
    with _lock:
        entry = _shows.get(url)
        if entry is not None and at < entry["at"]:
            return
        came = {}
        if entry is not None:
            for key, mask in bits.items():
                new = mask & ~entry["free"].get(key, 0)
                while new:
                    column = new.bit_length() - 1
                    new &= ~(1 << column)
                    came[(key[0], key[1], column)] = numbers.get((key[0], key[1], column), "")
        history = [(t, c) for t, c in (entry or {}).get("came", []) if at - t <= KEEP]
        if came:
            history.append((at, came))
        _shows[url] = {"at": at, "free": bits, "order": order, "came": history[-20:]}
        if len(_shows) > 1000:
            for key in [k for k, v in _shows.items() if at - v["at"] > FORGET]:
                del _shows[key]


seatmap.on_read(note)


def came_free(url, since):
    """{(section, row, column): seat number} of this show's seats that came free in reads begun at
    or after `since` (each compared with the read before it), and are still free at the latest
    read. None when the show was never read."""
    with _lock:
        entry = _shows.get(url)
        if entry is None:
            return None
        found = {}
        for t, came in entry["came"]:
            if t >= since:
                found.update(came)
        free = entry["free"]
        return {k: n for k, n in found.items() if free.get((k[0], k[1]), 0) >> k[2] & 1}


def order_of(url):
    with _lock:
        return list((_shows.get(url) or {}).get("order") or [])


def describe(seats, order):
    """'rows M–R (60 seats)' when whole rows came back, 'H5–H6, K12 (Elite)' for a few seats."""
    if not seats:
        return ""
    if len(seats) <= FEW:  # in the seat map's order
        place = {key: i for i, key in enumerate(order)}
        ordered = {k: seats[k] for k in sorted(seats, key=lambda k: (place.get((k[0], k[1]), len(place)), k[2]))}
        return rows.describe(rows.runs(ordered))
    count = collections.Counter((section, row) for section, row, _ in seats)
    sections = list(dict.fromkeys(section for section, _ in order if any(section == s for s, _ in count)))
    parts = []
    for section in sections:
        lines = [row for s, row in order if s == section]
        spans, start, last = [], None, None
        for i, row in enumerate(lines):
            if count.get((section, row)):
                if start is None:
                    start = i
                last = i
            elif start is not None:
                spans.append((start, last))
                start = None
        if start is not None:
            spans.append((start, last))
        text = ", ".join(lines[a] if a == b else f"{lines[a]}–{lines[b]}" for a, b in spans)
        n = sum(c for (s, _), c in count.items() if s == section)
        word = "row" if len(spans) == 1 and spans[0][0] == spans[0][1] else "rows"
        label = f"{section}: " if section and len(sections) > 1 else ""
        parts.append(f"{label}{word} {text} ({n} seat{'s' if n != 1 else ''})")
    return " · ".join(parts)


def name_seats(shows):
    """A "seats released" alert's shows, each that can be told with the seats that came free
    ("released": text). A show is read once more when there's no read since the page that showed
    its count going up (shared with everyone else on it). Shows stay as they were when seats
    can't be read."""
    if not (seatmap.enabled() and seatmap.running()) or seatmap.struggling():
        return shows
    out = []
    for i, show in enumerate(shows):
        url = show.get("url") or ""
        if i < NAMED_SHOWS and "/seat-layout/" in url:
            seen = show.get("seen_at") or time.time()
            try:
                with _lock:
                    read_since = (_shows.get(url) or {}).get("at", 0) >= seen
                if not read_since:
                    seatmap.read_seats(url, seen)  # noted by note(), like every read
                seats = came_free(url, seen - LOOKBACK)
                if seats:
                    show = dict(show, released=describe(seats, order_of(url)))
            except Exception as e:  # the alert goes out anyway, with the count
                print(f"Couldn't name the seats released: {e}", flush=True)
        out.append(show)
    return out


def want(shows, now=None):
    """Shows a cinema watcher sees open: each not read yet gets one quiet read, so a release later
    can be compared with it. At most BASELINES_PER_MINUTE, a few at a time (BASELINE_QUEUE)."""
    if not (seatmap.enabled() and seatmap.running()) or seatmap.struggling():
        return
    now = now or time.time()
    if now - _started < STARTUP_QUIET:
        return  # a restart: every page is being checked first (District refused a burst once, 26 Nov)
    minute = int(now // 60)
    room = BASELINE_QUEUE - seatmap.waiting()
    if room <= 0:
        return
    due = []
    with _lock:
        if _budget["minute"] != minute:
            _budget.update(minute=minute, used=0)
        for show in shows:
            url = show.get("url") or ""
            start = show.get("start")
            if ("/seat-layout/" not in url or url in _shows or url in _asked
                    or (start is not None and start.timestamp() <= now)):
                continue
            if _budget["used"] >= BASELINES_PER_MINUTE or len(due) >= room:
                break
            _budget["used"] += 1
            _asked.add(url)
            due.append(url)
    for url in due:
        def job(reader, url=url):
            try:
                reader.seat_response(url)  # noted by note()
            except Exception:
                pass  # asked again when it's next seen
            finally:
                with _lock:
                    _asked.discard(url)
        if not seatmap.submit(4, job):
            with _lock:
                _asked.discard(url)


def forget_all():
    with _lock:
        _shows.clear()
        _asked.clear()
        _budget.update(minute=0, used=0)
