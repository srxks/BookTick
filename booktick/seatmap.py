"""Reading District's seats: which seats of a show are free, and (when the admin switches seat
maps on) a picture of them.

District's seat page draws its map from one request its own script makes, select-seat. BookTick
makes that same request itself, as a guest (fetch_seats): about 0.3 s and 110 KB a show from the
Space, with no browser and no login. Until 25 Nov a browser opened the whole seat page instead
(about 2 s, and 250 MB a browser), and from the Space that stopped working: District works out a
visitor's city from their internet address, the Space's is outside India, and without a city the
page never asks for the seats. Asked directly, District needs no city.

Seats are read only when something needs them, never on every check: the "is it really selling?"
check when bookings open (onsale.py), rows picked on a watcher (rows.py), the seat tracker, and
seat maps. SEAT_READERS threads take the queue side by side, alerts first. Reads are shared
(read_seats): everyone asking about the same show gets one read, as long as it began after the
page that made them ask, so nobody gets seats from before a change. At most SEAT_READS_PER_SECOND
reads go to District, and when District turns one away (401/403/429) reads pause for
REFUSED_PAUSE. Only a seat map picture needs a browser (draw): one, started the first time a
picture is wanted, so without seat maps no browser runs at all.
"""
import collections
import concurrent.futures
import html
import itertools
import json
import os
import queue
import secrets
import threading
import time
import uuid
from urllib.parse import parse_qs, urlparse

from .config import PUBLIC_URL, SEAT_READERS, SEAT_READS, SEAT_READS_PER_SECOND
from .core import add_log, shorten
from .district import guest_token, http

BROWSER_PATHS = [
    os.environ.get("CHROMIUM_PATH", ""),
    "/usr/bin/chromium",  # installed on the Space from packages.txt
    "/usr/bin/chromium-browser",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",  # for running locally on Windows
]
IMAGE_TTL = 2 * 24 * 3600  # how long a seat map image stays available
MAX_IMAGES = 200
REUSE_FOR = 120            # watchers on the same show share one seat map picture taken this recently
SHARE_FOR = 15             # a read this recent answers everyone else asking about the same show
REFUSED_PAUSE = 60         # seat reads pause this long when District turns one away
READ_TIMEOUT = (3, 12)     # seconds to connect, seconds for District's answer

_images = {}               # image id -> {"png", "expires", "show", "free", "total", "taken_at"}
_images_lock = threading.Lock()
_jobs = queue.PriorityQueue(maxsize=400)  # (priority, order, job): alerts 0, rows 1-3, seat trackers 5
_order = itertools.count()
_workers = []              # the reader threads (SEAT_READERS of them)
_worker_lock = threading.Lock()
_reads = collections.deque(maxlen=12)  # (when, answered): the latest reads, and whether District answered
_pace = {"next": 0.0, "paused_until": 0.0, "said": 0.0}  # the next read's turn; reads paused until
_pace_lock = threading.Lock()
STRUGGLING_QUEUE = 100     # this many reads waiting means the readers can't keep up
HEALTH_WINDOW = 900        # reads this recent say how the readers are doing


def note_read(answered):
    _reads.append((time.time(), answered))


def health():
    """{"waiting", "recent", "opened", "struggling", "paused"}: how the seat readers are doing.
    Struggling is trouble on BookTick's side, not one show's: its queue backed up, or nearly every
    recent read not answered at all. "paused": seconds until reads start again after District
    turned one away (0 when they aren't paused)."""
    now = time.time()
    recent = [answered for at, answered in list(_reads) if now - at <= HEALTH_WINDOW]
    opened = sum(1 for answered in recent if answered)
    waiting = _jobs.qsize()
    struggling = waiting >= STRUGGLING_QUEUE or (len(recent) >= 4 and opened <= len(recent) // 4)
    return {"waiting": waiting, "recent": len(recent), "opened": opened, "struggling": struggling,
            "paused": max(0, round(_pace["paused_until"] - now))}


def enabled():
    """Can seats be read? Yes, unless the SEAT_READS variable on the Space turns reads off."""
    return SEAT_READS


def struggling():
    return enabled() and health()["struggling"]


_diagnosed = {"at": 0.0}


def diagnose(url, status, body, error=None):
    """A read that brought no seats: print what District said, at most every 5 minutes (the
    Space's log), so a refusal, a changed request or a slow answer can be told apart."""
    if time.time() - _diagnosed["at"] < 300:
        return
    _diagnosed["at"] = time.time()
    said = json.dumps(body, ensure_ascii=False)[:300] if body is not None else ""
    why = shorten(error, 120) if error is not None else f"HTTP {status}"
    print(f"SEAT READ DIAGNOSIS: {why} | show={str(url)[:160]} | answer={said!r}", flush=True)


# ---------------------------------------------------------------------------
# Reading District's seat layout
# ---------------------------------------------------------------------------
def seat_rows(layout):
    """[(section, [(row, [(column, is_free, seat number)]), ...]), ...] from District's seat data.

    A seat's SeatStatus is "0" when it's free and "1" when it's sold or blocked.
    """
    names = {a.get("code"): a.get("label") for a in layout.get("areas") or []}
    sections = []
    for area in (layout.get("seatLayout") or {}).get("colAreas", {}).get("objArea") or []:
        rows = []
        for row in area.get("objRow") or []:
            seats = [(s.get("GridSeatNum") or 0, str(s.get("SeatStatus")) == "0", s.get("displaySeatNumber") or "")
                     for s in row.get("objSeat") or []]
            if seats:
                rows.append((row.get("PhyRowId") or "", seats))
        if rows:
            sections.append((names.get(area.get("AreaCode")) or area.get("AreaDesc") or "", rows))
    return sections


def counts(sections):
    seats = [seat for _, rows in sections for _, row in rows for seat in row]
    return sum(1 for seat in seats if seat[1]), len(seats)


def render_html(sections, title, subtitle):
    """BookTick's drawing of the seats: outlined = free, grey = sold or blocked; screen at the bottom."""
    free, total = counts(sections)
    width = max((col for _, rows in sections for _, row in rows for col, _, _ in row), default=1)
    cell, gap = 14, 3
    parts = []
    for name, rows in sections:
        if len(sections) > 1 and name:
            parts.append(f'<div class="area">{html.escape(name)}</div>')
        for row_id, seats in rows:
            cells = ['<i class="none"></i>'] * width
            for col, is_free, number in seats:
                if 1 <= col <= width:
                    cells[col - 1] = f'<i class="{"free" if is_free else "taken"}"></i>'
            label = html.escape(str(row_id))
            parts.append(f'<div class="row"><b>{label}</b>{"".join(cells)}<b>{label}</b></div>')
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
  body {{ margin: 0; padding: 20px; background: #fff; font: 13px system-ui, "DejaVu Sans", sans-serif; color: #161729; display: inline-block; }}
  h1 {{ font-size: 15px; margin: 0 0 2px; }} p {{ margin: 0 0 14px; color: #686a82; }}
  .area {{ margin: 10px 0 6px 26px; font-size: 11px; font-weight: 700; letter-spacing: .08em; color: #686a82; }}
  .row {{ display: flex; align-items: center; gap: {gap}px; margin-bottom: {gap}px; }}
  .row b {{ width: 20px; text-align: center; font-size: 11px; color: #686a82; }}
  i {{ width: {cell}px; height: {cell}px; border-radius: 3px; display: inline-block; box-sizing: border-box; }}
  i.free {{ border: 1.5px solid #15803d; }} i.taken {{ background: #c9cad6; }} i.none {{ visibility: hidden; }}
  .screen {{ margin: 12px 0 0 26px; width: {width * (cell + gap)}px; text-align: center; color: #686a82; font-size: 11px;
            letter-spacing: .3em; border-bottom: 3px solid #c9cad6; border-radius: 0 0 50% 50% / 0 0 12px 12px; padding-bottom: 4px; }}
  .key {{ margin-top: 12px; color: #686a82; }} .key i {{ vertical-align: -2px; margin: 0 4px 0 12px; }}
</style></head><body><h1>{html.escape(title)}</h1><p>{html.escape(subtitle)}</p>{"".join(parts)}
<div class="screen">SCREEN THIS WAY</div>
<div class="key"><i class="free"></i>{free} free<i class="taken"></i>{total - free} sold or blocked</div></body></html>"""


# ---------------------------------------------------------------------------
# Reading seats: the one request District's seat page makes for them
# ---------------------------------------------------------------------------
SEAT_API = "https://www.district.in/gw/consumer/movies/v1/select-seat"
SEAT_QUERY = {"version": 3, "site_id": 1, "channel": "web", "child_site_id": 1, "platform": "district"}


def seat_request(url):
    """(cinema id, body) of District's seat request for a seat page link, from the link alone
    (encsessionid = cinema-session-movie-..., the format code at the end of the path, the date),
    or None when the link doesn't say."""
    parsed = urlparse(str(url or ""))
    query = parse_qs(parsed.query)
    parts = (query.get("encsessionid") or [""])[0].split("-")
    fid = parsed.path.rstrip("/").split("/")[-1]
    date = (query.get("fromdate") or [""])[0]
    if "/seat-layout/" not in parsed.path or len(parts) < 3 or not parts[0].isdigit() or not fid or not date:
        return None
    # fetchSessions False: without the movie's other showtimes, which were two thirds of the answer
    # (3.7 KB over the wire instead of 28 KB, the same seats).
    return parts[0], {"cinemaId": int(parts[0]), "sessionId": parts[1], "screenOnTop": True, "freeSeating": "false",
                      "moviecode": parts[2].upper(), "config": {"socialDistancing": 1}, "retrieve": False,
                      "contentId": (query.get("contentid") or [""])[0], "cityKey": "", "sessionDate": date,
                      "fetchSessions": False, "movieFormatCode": fid}


def fetch_seats(url, timeout=READ_TIMEOUT):
    """District's answer to its seat request for one show, asked as its seat page asks it, as a
    guest: (HTTP status, JSON or None). No browser and no login. Use read_seats, which shares
    reads and keeps to District's pace; this asks every time."""
    found = seat_request(url)
    if not found:
        raise ValueError("that isn't a seat page link District can be asked about")
    cinema_id, body = found
    headers = {"Accept": "application/json", "x-app-type": "ed_web", "api_source": "district",
               "paytmcinemaid": cinema_id, "x-guest-token": guest_token(),
               "x-request-id": str(uuid.uuid4()), "x-trace-id": str(uuid.uuid4())}
    res = http().post(SEAT_API, params=SEAT_QUERY, json=body, headers=headers, timeout=timeout)
    try:
        return res.status_code, res.json()
    except ValueError:
        return res.status_code, None


class Refused(Exception):
    """District turned seat reads away: they're paused for a moment (REFUSED_PAUSE)."""


def take_turn():
    """Wait for this read's turn: at most SEAT_READS_PER_SECOND start each second, and none while
    District has turned reads away (that raises Refused)."""
    with _pace_lock:
        now = time.time()
        if now < _pace["paused_until"]:
            raise Refused(f"District turned seat reads away: trying again in {round(_pace['paused_until'] - now)} s")
        at = max(now, _pace["next"])
        _pace["next"] = at + 1.0 / SEAT_READS_PER_SECOND
    if at > now:
        time.sleep(at - now)


def pause(status):
    """District turned a read away: no reads for REFUSED_PAUSE, said in the log (at most every 10 min)."""
    with _pace_lock:
        now = time.time()
        _pace["paused_until"] = now + REFUSED_PAUSE
        say = now - _pace["said"] >= 600
        if say:
            _pace["said"] = now
    if say:
        add_log(f"⏸️ District turned a seat read away (HTTP {status}), so seat reads pause for a minute. "
                "Alerts still go out meanwhile, as when seats can't be read.", owners=())


def read_now(url):
    """One read from District, in its turn: (status, body). Raises when no answer came, or when
    District turned it away."""
    take_turn()
    try:
        status, body = fetch_seats(url)
    except Exception as e:
        note_read(False)
        diagnose(url, None, None, e)
        raise
    if status in TURNED_AWAY:
        note_read(False)
        diagnose(url, status, body)
        pause(status)
        raise Refused(f"District turned the seat read away (HTTP {status})")
    note_read(isinstance(body, dict))
    if not isinstance(body, dict):
        diagnose(url, status, body)
    return status, body


_answers = {}   # show link -> {"from": when its read began, "status", "body"}: the latest answer
_reading = {}   # show link -> {"from", "done": Event, "result", "error"}: a read on its way
_share_lock = threading.Lock()
_listeners = []  # told of every fresh read: (show link, District's answer, when the read began)


def on_read(listener):
    """Have `listener(url, body, began)` called after every fresh read of a show's seats (released.py
    compares each with the one before)."""
    _listeners.append(listener)


def read_seats(url, newer_than=None):
    """(HTTP status, District's answer) for one show's seats, shared with everyone asking about it.

    An answer under SHARE_FOR old whose read began at or after `newer_than` is given again, and a
    read already on its way that began then is waited for, instead of asking District again. A
    check that saw a show's seats change passes when its page came (the show's "seen_at"), so the
    seats it gets are never from before the change."""
    floor = time.time() - SHARE_FOR
    if newer_than:
        floor = max(floor, newer_than)
    with _share_lock:
        hit = _answers.get(url)
        if hit and hit["from"] >= floor:
            return hit["status"], hit["body"]
        going = _reading.get(url)
        mine = not (going and going["from"] >= floor)
        if mine:
            going = {"from": time.time(), "done": threading.Event(), "result": None, "error": None}
            _reading[url] = going
    if not mine:
        if not going["done"].wait(sum(READ_TIMEOUT) + 30):
            raise TimeoutError("District's answer about these seats didn't come")
        if going["error"] is not None:
            raise going["error"]
        return going["result"]
    try:
        going["result"] = read_now(url)
        with _share_lock:
            now = time.time()
            for key in [k for k, v in _answers.items() if now - v["from"] > SHARE_FOR]:
                del _answers[key]
            _answers[url] = {"from": going["from"], "status": going["result"][0], "body": going["result"][1]}
        if isinstance(going["result"][1], dict):
            for listener in _listeners:
                try:
                    listener(url, going["result"][1], going["from"])
                except Exception as e:  # a listener's trouble never loses the read
                    print(f"Seat read listener failed: {e}", flush=True)
        return going["result"]
    except Exception as e:
        going["error"] = e
        raise
    finally:
        with _share_lock:
            if _reading.get(url) is going:
                del _reading[url]
        going["done"].set()


class Reader:
    """What a seat job works with: a show's seats (read_seats) and pictures of them (draw)."""

    def seat_response(self, url, newer_than=None):
        return read_seats(url, newer_than)

    def layout(self, url, newer_than=None):
        """District's seat data for one show (raises when it didn't come)."""
        status, body = read_seats(url, newer_than)
        if not isinstance(body, dict):
            raise ValueError(f"District's seat data didn't come (HTTP {status})")
        return body

    def png(self, page_html):
        return draw(page_html)


READER = Reader()


# ---------------------------------------------------------------------------
# Drawing a seat map: the one browser, only for pictures
# ---------------------------------------------------------------------------
def browser_path():
    return next((p for p in BROWSER_PATHS if p and os.path.exists(p)), None)


class Browser:
    """The browser that draws seat map pictures. Used only from the drawing thread."""

    def __init__(self):
        self.playwright = self.browser = None

    def ensure(self):
        if self.browser and self.browser.is_connected():
            return self.browser
        self.close()
        from playwright.sync_api import sync_playwright  # only needed when pictures are drawn

        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(
            executable_path=browser_path(), args=["--no-sandbox", "--disable-dev-shm-usage"])
        return self.browser

    def png(self, page_html):
        page = self.ensure().new_page()
        try:
            page.set_content(page_html)
            return page.locator("body").screenshot()
        finally:
            page.close()

    def close(self):
        try:
            if self.browser:
                self.browser.close()
        except Exception:
            pass
        try:
            if self.playwright:
                self.playwright.stop()
        except Exception:
            pass
        self.playwright = self.browser = None


_draws = queue.Queue()
_drawer = {"thread": None}


def draw(page_html, timeout=60):
    """A picture (PNG) of a seat map page. One browser draws them all, on its own thread; it starts
    the first time a picture is wanted (seat maps on), so without seat maps no browser runs."""
    if not browser_path():
        raise RuntimeError("there's no browser on this server to draw seat maps with")
    done = concurrent.futures.Future()
    with _worker_lock:
        if _drawer["thread"] is None or not _drawer["thread"].is_alive():
            _drawer["thread"] = threading.Thread(target=drawing, daemon=True, name="booktick-seatmap-drawer")
            _drawer["thread"].start()
    _draws.put((page_html, done))
    try:
        return done.result(timeout=timeout)
    except concurrent.futures.TimeoutError:
        done.cancel()
        raise TimeoutError("the seat map took too long to draw")


def drawing():
    browser = Browser()
    while True:
        page_html, done = _draws.get()
        if not done.set_running_or_notify_cancel():
            continue
        try:
            done.set_result(browser.png(page_html))
        except Exception as e:
            browser.close()  # a fresh browser next time
            done.set_exception(e)


# ---------------------------------------------------------------------------
# Is the show really on sale?
# ---------------------------------------------------------------------------
# District can list a show with seats before the cinema takes bookings for it: its seat page
# then says "This showtime isn't available right now" (or the show has just expired).
CLOSED_CODES = {"SHOW_CLOSED_ERR": "This showtime isn't available right now",
                "OL_BK_UNA": "The showtime is no longer available"}
TURNED_AWAY = (401, 403, 407, 429)  # District refusing BookTick, which says nothing about the show


def error_text(body):
    """District's own words for a seat request it refused, if it gave any."""
    code = str(body.get("mCode") or "")
    status = body.get("status") if isinstance(body.get("status"), dict) else {}
    msg = status.get("message")
    if isinstance(msg, dict):
        msg = msg.get("title") or msg.get("message")
    msg = msg or body.get("message") or body.get("errorMessage") or (body.get("error") if isinstance(body.get("error"), str) else "")
    return shorten(msg or CLOSED_CODES.get(code) or code, 140)


def on_sale(status, body):
    """("yes" | "no" | "unknown", why) from District's answer to a seat page's seat request.

    "no" only when District answered and refused: anything else (turned away, no answer,
    seat data BookTick can't read) is "unknown", so a show that is on sale is never held back.
    """
    if isinstance(body, dict) and seat_rows(body):
        return "yes", ""
    if not isinstance(body, dict) or status in TURNED_AWAY:
        return "unknown", f"HTTP {status}" if status else "no answer"
    if (status or 0) >= 400 or body.get("error") or body.get("mCode"):
        return "no", error_text(body) or f"HTTP {status}"
    return "unknown", "no seat layout in District's answer"


def check_on_sale(url, done, newer_than=None):
    """Queue a look at one show's seats, ahead of seat trackers. `done("yes"|"no"|"unknown", why)`
    runs on a reader thread. A read of the show that began at or after `newer_than` is shared
    (read_seats). False if it couldn't be queued."""
    def job(reader):
        try:
            status, body = reader.seat_response(url, newer_than)
            verdict, why = on_sale(status, body)
        except Exception as e:
            verdict, why = "unknown", shorten(e, 120)
        done(verdict, why)
    return submit(0, job)


# ---------------------------------------------------------------------------
# Seat maps, images and the readers
# ---------------------------------------------------------------------------
def store_image(png, show, free, total):
    image_id = secrets.token_urlsafe(16)
    now = time.time()
    with _images_lock:
        for key in [k for k, v in _images.items() if v["expires"] < now]:
            del _images[key]
        while len(_images) >= MAX_IMAGES:
            del _images[min(_images, key=lambda k: _images[k]["expires"])]
        _images[image_id] = {"png": png, "expires": now + IMAGE_TTL, "show": show.get("url"),
                             "free": free, "total": total, "taken_at": now}
    return image_id


def image(image_id):
    with _images_lock:
        hit = _images.get(str(image_id or ""))
        return hit if hit and hit["expires"] > time.time() else None


def image_url(image_id):
    return f"{PUBLIC_URL}/seatmap/{image_id}.png" if PUBLIC_URL and image_id else None


def recent_image(show_url):
    """A snapshot of this show taken in the last REUSE_FOR seconds, if any."""
    now = time.time()
    with _images_lock:
        hits = [(k, v) for k, v in _images.items() if v["show"] == show_url and now - v["taken_at"] < REUSE_FOR]
    return max(hits, key=lambda kv: kv[1]["taken_at"], default=(None, None))[0]


def snapshot(reader, show, place):
    """Draw one show's seats. Returns the stored image id. A read since the show's page came is
    shared: the opening check's read, usually."""
    reuse = recent_image(show["url"])
    if reuse:
        return reuse
    sections = seat_rows(reader.layout(show["url"], show.get("seen_at")))
    if not sections:
        raise ValueError("District's seat data had no seats")
    free, total = counts(sections)
    when = show["start"].strftime("%a %d %b, %I:%M %p").replace(" 0", " ") if show.get("start") else ""
    title = " · ".join(x for x in (show.get("title"), when) if x)
    subtitle = " · ".join(x for x in (shorten(place, 70), str(show.get("format") or "")) if x)
    return store_image(reader.png(render_html(sections, title, subtitle)), show, free, total)


def work():
    while True:
        _, _, job = _jobs.get()
        try:
            job(READER)
        except Exception as e:  # a job reports its own errors; this only keeps the reader going
            print(f"Seat job failed: {e}", flush=True)


def running():
    """Only the running app reads seats (never a test): the engine's thread is going."""
    from . import engine

    return engine._thread is not None and engine._thread.is_alive()


def submit(priority, job):
    """Queue `job(reader)` for the readers. Never blocks; False if it couldn't be queued."""
    if not enabled() or not running():
        return False
    with _worker_lock:
        _workers[:] = [w for w in _workers if w.is_alive()]
        while len(_workers) < SEAT_READERS:  # side by side: each read is quick, and shared (read_seats)
            worker = threading.Thread(target=work, daemon=True, name=f"booktick-seatmap-{len(_workers) + 1}")
            worker.start()
            _workers.append(worker)
    try:
        _jobs.put_nowait((priority, next(_order), job))
        return True
    except queue.Full:
        return False


_asked = {}  # show link -> [(task, place, done)]: a snapshot queued, and everyone waiting for it
_asked_lock = threading.Lock()


def request(task, show, place, done):
    """Queue a snapshot; `done(task, show, place, image_id)` runs when it's ready. Never blocks.
    Watchers asking for a show that's already queued share its one snapshot (and queue slot)."""
    key = show.get("url")
    with _asked_lock:
        if key in _asked:
            _asked[key].append((task, place, done))
            return True
        _asked[key] = [(task, place, done)]

    def job(reader):
        try:
            image_id, error = snapshot(reader, show, place), None
        except Exception as e:
            image_id, error = None, e
        with _asked_lock:
            waiting = _asked.pop(key, [])
        for who, where, then in waiting:
            if error is None:
                then(who, show, where, image_id)
            else:
                add_log(f"⚠️ [{who.get('user_label', 'Watcher')}] couldn't take the seat map: {shorten(error, 120)}",
                        (who.get("owner"),))
    if submit(0, job):
        return True
    with _asked_lock:
        _asked.pop(key, None)
    return False


def request_layout(url, done):
    """For the seat tracker: queue a read of one show's seats, after any alert snapshots.

    `done(layout, error)` runs on a reader thread with District's seat data, or None and why not.
    """
    def job(reader):
        try:
            layout = reader.layout(url)
        except Exception as e:
            done(None, e)
            return
        done(layout, None)
    return submit(5, job)


def waiting():
    return _jobs.qsize()


def register(app):
    """Serve the seat map images (ntfy shows them from these links)."""
    from fastapi.responses import Response

    @app.get("/seatmap/{image_id}.png")
    def seatmap_image(image_id: str):
        hit = image(image_id)
        if not hit:
            return Response(status_code=404)
        return Response(hit["png"], media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})
