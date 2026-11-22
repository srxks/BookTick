"""Seats released in the rows you want: a watcher can pick rows per screen, and then its "seats
released" alerts only come when seats free up there.

District's seat counts (what every check reads) don't say which seats are free, so rows come from
a show's seat layout: the same seat page the seat maps and the Seat tracker read, through the one
background browser (seatmap.py). It's read only when it's needed:

- in the form, once, to draw each screen's rows (screens_preview; kept SCREEN_KEEP per screen);
- after bookings open, for each show on a picked screen: once, quietly, to note which seats in
  the picked rows are free already (baseline);
- whenever a check sees that show's free-seat count go up (check): then the seats now free in
  the picked rows are compared with the last read, and the watcher is alerted when at least its
  "seats released" number of them are free next to each other, including at least one that wasn't
  free before.

So checks stay as fast as ever; a row alert follows a few seconds after the count goes up.
"""
import json
import threading
import time

from . import seatmap

SCREEN_KEEP = 12 * 3600   # a screen's rows don't change: the form's preview is kept this long
READ_REUSE = 15           # watchers on the same show share a seat read this recent
MAX_SCREENS = 8
PREVIEW_TRIES = 3         # shows tried per screen for the form's preview

_screens = {}             # (cinema id, screen) -> {"sections": [(section, [rows])], "at": when}
_reads = {}               # show link -> {"layout": seat data, "at": when}
_waiting = {}             # show link -> [callbacks]: a read queued, and who's waiting for it
_free_before = {}         # (watcher id, show link) -> seats free in its rows at the last read
_asked = set()            # (watcher id, show link): a first read queued
_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Reading seats
# ---------------------------------------------------------------------------
def read_layout(url, then, priority=2):
    """Read a show's seat layout in the background; then(layout or None, error or None). Watchers
    asking for the same show share one read, and a read under READ_REUSE seconds old is reused."""
    with _lock:
        recent = _reads.get(url)
        if recent and time.time() - recent["at"] <= READ_REUSE:
            layout = recent["layout"]
        else:
            layout = None
            if url in _waiting:
                _waiting[url].append(then)
                return True
            _waiting[url] = [then]
    if layout is not None:
        then(layout, None)
        return True

    def job(browser):
        try:
            got, error = browser.layout(url), None
            seatmap.keep_layout(url, got)  # a seat map of this show can use it too
        except Exception as e:
            got, error = None, e
            browser.close()
        with _lock:
            if got is not None:
                _reads[url] = {"layout": got, "at": time.time()}
                for key in [k for k, v in _reads.items() if time.time() - v["at"] > 600]:
                    del _reads[key]
            callbacks = _waiting.pop(url, [])
        for callback in callbacks:
            try:
                callback(got, error)
            except Exception as e:  # one watcher's trouble doesn't stop the others'
                print(f"Row check failed: {e}", flush=True)
    if seatmap.submit(priority, job):
        return True
    with _lock:
        _waiting.pop(url, None)
    return False


def free_seats(layout, rows):
    """{(section, row, column): seat number} of the free seats in these rows."""
    wanted = set(rows)
    return {(section, row, column): number
            for section, lines in seatmap.seat_rows(layout) for row, seats in lines if row in wanted
            for column, is_free, number in seats if is_free}


def runs(free):
    """Free seats next to each other: [(section, row, [seat numbers])], one per unbroken run (an
    aisle or a taken seat breaks it)."""
    by_row = {}
    for (section, row, column), number in free.items():
        by_row.setdefault((section, row), []).append((column, number))
    out = []
    for (section, row), seats in by_row.items():
        seats.sort()
        run = [seats[0]]
        for column, number in seats[1:]:
            if column == run[-1][0] + 1:
                run.append((column, number))
            else:
                out.append((section, row, run))
                run = [(column, number)]
        out.append((section, row, run))
    return [(section, row, [(c, n) for c, n in run]) for section, row, run in out]


def describe(found):
    """'H7–H8, K12–K14 (EL)'"""
    parts, sections = [], []
    for section, row, run in found:
        first, last = run[0][1], run[-1][1]
        parts.append(f"{row}{first}" if len(run) == 1 else f"{row}{first}–{row}{last}")
        if section and section not in sections:
            sections.append(section)
    return ", ".join(parts) + (f" ({', '.join(sections)})" if sections else "")


# ---------------------------------------------------------------------------
# A watcher's rows, while it watches
# ---------------------------------------------------------------------------
def picked(task, show):
    """The rows this watcher picked for the show's screen ([] when none were)."""
    return list(((task.get("rows") or {}).get(show.get("audi") or "")) or [])


def needs_baseline(task_id, url):
    """No read of this show for this watcher yet, and none queued."""
    with _lock:
        return (task_id, url) not in _free_before and (task_id, url) not in _asked


def baseline(task_id, show, rows):
    """A show on a picked screen not read yet (bookings just opened, it was just added, or the app
    restarted): note which seats in the rows are free, without alerting."""
    key = (task_id, show["url"])

    def then(layout, error):
        with _lock:
            _asked.discard(key)
            if layout is not None:
                _free_before[key] = set(free_seats(layout, rows))
    with _lock:
        _asked.add(key)
    if not read_layout(show["url"], then, priority=3):
        with _lock:
            _asked.discard(key)


def check(task_id, show, rows, need, alert):
    """The show's free-seat count went up: alert(text) when at least `need` seats are free next to
    each other in the rows, at least one of them newly free."""
    key = (task_id, show["url"])

    def then(layout, error):
        if layout is None:
            return
        free = free_seats(layout, rows)
        with _lock:
            before = _free_before.get(key)
            _free_before[key] = set(free)
            _asked.discard(key)
        if before is None:
            return  # the first read of it: what's free now is where it starts
        newly = set(free) - before
        found = [(section, row, run) for section, row, run in runs(free)
                 if len(run) >= need and any((section, row, column) in newly for column, _ in run)]
        if found:
            alert(describe(found))
    read_layout(show["url"], then, priority=1)


def forget(task_id):
    with _lock:
        for key in [k for k in _free_before if k[0] == task_id]:
            del _free_before[key]
        _asked.difference_update({k for k in _asked if k[0] == task_id})


# ---------------------------------------------------------------------------
# The form: each screen's rows, to pick from
# ---------------------------------------------------------------------------
def screens(shows, formats_match):
    """A cinema's screens from its shows on sale: [{"screen", "formats", "shows"}], in screen order,
    just those formats_match(screen) keeps."""
    by_screen = {}
    for show in shows:
        screen = (show.get("audi") or "").strip()
        if not screen or "/seat-layout/" not in show.get("url", ""):
            continue
        entry = by_screen.setdefault(screen, {"screen": screen, "formats": [], "shows": []})
        entry["shows"].append(show)
        if show.get("format") and show["format"] not in entry["formats"]:
            entry["formats"].append(show["format"])
    found = [s for s in by_screen.values() if formats_match(s)]
    found.sort(key=lambda s: [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in s["screen"].replace("-", " ").split()])
    return found[:MAX_SCREENS]


def shape(layout):
    """[(section, [(row, [columns with a seat])])]: what the form draws, seat by seat."""
    return [(name, [(row, [column for column, _, _ in seats]) for row, seats in lines])
            for name, lines in seatmap.seat_rows(layout)]


def screens_preview(cinema_id, found, timeout=90):
    """Each screen (screens()) with its rows: "sections" [(section, [(row, [columns])])], or an
    "error". Read from one show on each, all queued at once; kept SCREEN_KEEP per screen."""
    out, waits = [], []
    for screen in found:
        entry = dict(screen, sections=[], error=None)
        out.append(entry)
        kept = _screens.get((cinema_id, screen["screen"]))
        if kept and time.time() - kept["at"] <= SCREEN_KEEP:
            entry["sections"] = kept["sections"]
            continue
        if not seatmap.enabled():
            entry["error"] = "seat layouts can't be read on this server"
            continue
        # A show about to start, or sold out, may not open its seat page: the latest ones with seats
        # come first, and the next is tried when one doesn't load.
        tries = sorted(screen["shows"], key=lambda s: (s.get("avail") == 0, -(s["start"].timestamp() if s.get("start")
                                                                                else 0)))[:PREVIEW_TRIES]
        done = threading.Event()

        def then(layout, error, entry=entry, done=done, tries=tries):
            try:
                if layout is not None and shape(layout):
                    entry["sections"] = shape(layout)
                    _screens[(cinema_id, entry["screen"])] = {"sections": entry["sections"], "at": time.time()}
                elif tries and read_layout(tries.pop(0)["url"], then, priority=1):
                    return  # the next show on this screen
                else:
                    entry["error"] = str(error or "District's seat page had no seats")
            except Exception as e:
                entry["error"] = str(e)
            done.set()
        if read_layout(tries.pop(0)["url"], then, priority=1):
            waits.append((entry, done))
        else:
            entry["error"] = f"BookTick's seat reader is busy ({seatmap.waiting()} waiting). Try again in a few minutes"
    deadline = time.time() + timeout
    for entry, done in waits:
        if not done.wait(max(0.0, deadline - time.time())):
            entry["error"] = "District's seat page took too long"
    return out


def layout_rows(cinema_id, screen):
    """A screen's rows in order, from the last preview (for checking what was picked)."""
    kept = _screens.get((cinema_id, screen))
    return [row for _, lines in kept["sections"] for row, _ in lines] if kept else None


def keep_only(task_ids):
    """Forget the reads of watchers that are gone."""
    with _lock:
        for key in [k for k in _free_before if k[0] not in task_ids]:
            del _free_before[key]
        _asked.difference_update({k for k in _asked if k[0] not in task_ids})


def clean(value, cinema_id=None):
    """The form's rows ({"SCREEN 3": ["H", "J", "K"]}) checked: screen names and row labels kept
    short, and only rows that screen has when its preview is known."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for screen, picks in list(value.items())[:MAX_SCREENS]:
        screen = str(screen).strip()[:40]
        if not screen or not isinstance(picks, list):
            continue
        known = layout_rows(cinema_id, screen) if cinema_id else None
        picks = [str(r).strip()[:4] for r in picks if str(r).strip()][:60]
        if known is not None:
            picks = [r for r in picks if r in known]
        if picks:
            out[screen] = list(dict.fromkeys(picks))
    return out


def row_key(label):
    """Rows in order: 1, 2 … 10; A … Z, then AA …"""
    label = str(label)
    return (0, int(label), "") if label.isdigit() else (1, len(label), label)


def summary(rows, span=None):
    """'rows J–P on 8 screens' or 'row H on Screen 3', for a watcher's card."""
    rows = {screen: picks for screen, picks in (rows or {}).items() if picks}
    if not rows:
        return ""
    if not (isinstance(span, (list, tuple)) and len(span) == 2 and all(span)):
        every = sorted({r for picks in rows.values() for r in picks}, key=row_key)
        span = (every[0], every[-1])
    first, last = sorted(span, key=row_key)
    what = f"row {first}" if first == last else f"rows {first}–{last}"
    where = next(iter(rows)).title() if len(rows) == 1 else f"{len(rows)} screens"
    return f"{what} on {where}"


def form_value(value):
    """The form's rows box ({"cinema": id, "span": [from, to], "screens": {screen: [rows]}}):
    (screens, cinema id, [from, to] or None)."""
    try:
        data = json.loads(value) if isinstance(value, str) and value.strip() else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        return {}, None, None
    cinema = str(data.get("cinema") or "").strip()[:40] or None
    span = data.get("span")
    span = [str(r).strip()[:4] for r in span] if isinstance(span, list) and len(span) == 2 and all(span) else None
    screens = clean(data.get("screens"), cinema)
    if screens and not span:  # rows picked per screen: their first and last
        every = sorted({r for picks in screens.values() for r in picks}, key=row_key)
        span = [every[0], every[-1]]
    return screens, cinema, span
