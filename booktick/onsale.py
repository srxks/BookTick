"""Is District really taking bookings where a page first shows seats?

District can list a cinema's shows with seats before the cinema takes bookings: tapping one
says "This showtime isn't available right now". So before a page counts as open for the
first time, BookTick reads one listed show's seats (seatmap.py: District's own seat request,
as a guest) and holds the alert until District answers. What it learns is kept per cinema and day.

When no answer comes (or District turns BookTick away), the alert waits and the same show is
read once more a minute later (RETRY_AFTER). If that fails too, no alert: the cinema's day counts
as not taking bookings, and is asked about again when its seat counts move, or after NO_FOR.
Only with no way to ask at all (seat reads off, no seat page link) do its shows count as open.
"""
import threading
import time

from . import district, seatmap
from .core import add_log, shorten

YES_FOR = 1800      # a cinema's day that took bookings isn't asked about again for this long
NO_FOR = 180        # one that didn't is asked again after this, or as soon as its seat counts move
UNKNOWN_FOR = 600   # couldn't tell: counts as on sale, and isn't asked about again for this long
ASKING_FOR = 150    # an answer that never came is given up on after this (a retry included)
RETRY_AFTER = 60    # a seat read that brought no answer is tried once more after this
DIDNT_LOAD = "its seats didn't come twice"  # why no alert, when that try failed too
ASK_AT_ONCE = 2     # cinemas on one page (a city's listings) asked about at the same time

_lock = threading.Lock()
_known = {}  # (cinema, date) -> {"state", "ts", "why", "seats", "pages"}


def cinema_of(show):
    return district.cinema_id_from_url(show.get("cinema_url")) or str(show.get("cinema") or "").strip().lower()


def seat_counts(shows):
    return {s["url"]: s.get("avail") for s in shows}


def moved(entry, shows):
    """Have any of these shows' seat counts changed since District said no? That's people booking.
    (Watchers with other filters see other shows of the same cinema, so only shows seen before count.)"""
    seats = entry.get("seats") or {}
    if any(s["url"] in seats and seats[s["url"]] != s.get("avail") for s in shows):
        return True
    for s in shows:
        seats.setdefault(s["url"], s.get("avail"))  # so a change in these counts later, too
    return False


def current(entry, shows, now):
    """The entry's state while it still holds, else None (time to ask again)."""
    if not entry:
        return None
    age = now - entry["ts"]
    state = entry["state"]
    if state == "yes":
        return state if age < YES_FOR else None
    if state == "unknown":
        return state if age < UNKNOWN_FOR else None
    if state == "asking":
        return state if age < ASKING_FOR else None
    hold = UNKNOWN_FOR if entry.get("why") == DIDNT_LOAD else NO_FOR  # a page that didn't load: less often
    return state if age < hold and not moved(entry, shows) else None


def verdict(shows, date, page, check_again):
    """For a page's shows with seats, on a page that had none at the watcher's last check:
    ("yes", "") when a cinema among them takes bookings (or BookTick can't tell), ("asking", "")
    while it finds out, or ("no", District's words) when none does. `check_again(pages)` runs
    when an answer comes, so the pages that asked are checked again straight away."""
    if not seatmap.enabled():
        return "yes", ""
    if seatmap.struggling():  # BookTick's own seat reader in trouble: holding alerts would hold them all
        note_struggling()
        return "yes", ""
    by_cinema = {}
    for s in sorted(shows, key=lambda s: s["start"].timestamp() if s.get("start") else float("inf")):
        by_cinema.setdefault(cinema_of(s), []).append(s)
    links = {c: next((s["url"] for s in group if "/seat-layout/" in s.get("url", "")), None)
             for c, group in by_cinema.items()}
    if not any(links.values()):
        return "yes", ""  # no seat page link to read, so no way to tell
    now = time.time()
    ask = []
    with _lock:
        states = {c: current(_known.get((c, date)), by_cinema[c], now) if links[c] else "unknown" for c in by_cinema}
        if any(s in ("yes", "unknown") for s in states.values()):
            return "yes", ""
        asking = [c for c, s in states.items() if s == "asking"]
        for c in asking:
            _known[(c, date)]["pages"].add(page)
        for c in [c for c, s in states.items() if s is None][:max(0, ASK_AT_ONCE - len(asking))]:
            _known[(c, date)] = {"state": "asking", "ts": now, "why": "", "seats": None, "pages": {page}}
            ask.append(c)
        refused = [_known[(c, date)]["why"] for c, s in states.items() if s == "no"]
    for c in ask:
        show = next(s for s in by_cinema[c] if s.get("url") == links[c])
        ask_seat_page((c, date), show, seat_counts(by_cinema[c]), check_again)
    if asking or ask:
        return "asking", ""
    return "no", next((w for w in refused if w), "")


_struggle_said = {"at": 0.0}


def note_struggling():
    """Say in the log (at most every 10 minutes) why openings aren't being checked."""
    if time.time() - _struggle_said["at"] < 600:
        return
    _struggle_said["at"] = time.time()
    h = seatmap.health()
    add_log(f"⚠️ BookTick's seat reader is struggling ({h['waiting']} waiting, District answered {h['opened']} of the "
            f"last {h['recent']} seat reads), so bookings opening alert without the seat check until it recovers.",
            owners=())


def show_label(show):
    """'Dune: Part Three · Sun 22 Nov, 6:35 PM' for the log."""
    when = show["start"].strftime("%a %d %b, %I:%M %p").replace(" 0", " ") if show.get("start") else ""
    return " · ".join(x for x in (shorten(show.get("title") or "", 50), when) if x)


def ask_seat_page(key, show, seats, check_again, retry=False):
    """Read the show's seats in the background; answered() takes it from there. The first look
    may share a read that began after the show's page came; the retry, a minute later, reads afresh."""
    def done(state, why):
        answered(key, state, why, seats, show, check_again, retry)
    newer_than = time.time() if retry else show.get("seen_at")
    if not seatmap.check_on_sale(show["url"], done, newer_than=newer_than):
        done("unknown", "the seat reader's queue is full")


def answered(key, state, why, seats, show, check_again, retry=False):
    name = district.short_cinema_name(show.get("cinema") or "a cinema")
    what = show_label(show)
    if state == "unknown" and not retry:  # once more in a minute, the same show; the alert waits
        with _lock:
            entry = _known.get(key)
            if entry is not None:
                entry["ts"] = time.time()
        add_log(f"🔎 Couldn't read the seats at {name} ({shorten(why, 100)}) for {what}. Trying once more in a "
                "minute before alerting.", owners=())
        timer = threading.Timer(RETRY_AFTER, ask_seat_page, args=(key, show, seats, check_again, True))
        timer.daemon = True
        timer.start()
        return
    if state == "unknown":  # twice: no alert on a guess
        state, why = "no", DIDNT_LOAD
    with _lock:
        pages = (_known.get(key) or {}).get("pages") or set()
        _known[key] = {"state": state, "ts": time.time(), "why": why, "seats": seats, "pages": set()}
        for k in [k for k, e in _known.items() if time.time() - e["ts"] > 2 * YES_FOR]:
            del _known[k]
    if state == "no" and why == DIDNT_LOAD:
        add_log(f"🔎 Still couldn't read the seats at {name} for {what}, so no alert yet. Asking again when its "
                "seats move, or in a few minutes.", owners=())
    elif state == "no":
        add_log(f"⏳ {name}, {key[1]}: listed with seats, but District isn't taking bookings yet ({why}; "
                f"{what}). Asking again when its seats move.", owners=())
    elif retry:
        add_log(f"✅ {name}: the seats for {what} came on the second try. Taking bookings.", owners=())
    if check_again and pages:
        check_again(pages)


def reset():
    with _lock:
        _known.clear()
