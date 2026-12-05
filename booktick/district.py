"""Reading District: fetching pages, parsing shows, and the city/cinema/movie directory.

District has no public API. BookTick reads the JSON its pages embed for the browser
(Next.js's __NEXT_DATA__), with Schema.org events as a backup on cinema pages. For a cinema,
the same data comes first from the request District's own cinema page makes for it (its
sessions request, a sixth of the size), and the page itself is the fallback when that fails.
"""
import json
import re
import secrets
import threading
import time
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import requests

from .config import DISTRICT_PER_SECOND
from .core import IST, add_log, parse_time, to_float, to_int

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    # requests adds "Accept-Encoding: gzip, deflate": pages arrive about 10x smaller.
}
TIMEOUT = (3, 12)  # seconds to connect (normally ~50 ms), seconds to wait for the page
# District's edge drops idle connections without telling us, and a request on a dropped
# connection hangs until the timeout. So a connection is reused only for quick bursts
# (several dates checked back to back), never after sitting idle.
MAX_IDLE = 8
_local = threading.local()


_pace = {"next": 0.0}
_pace_lock = threading.Lock()


def take_turn():
    """Every request to District waits its turn: at most DISTRICT_PER_SECOND a second, pages,
    sessions requests and seat reads together. So a restart's first round (every page due at once)
    is spread out instead of a burst, which District refused for 5 minutes on 26 Nov."""
    with _pace_lock:
        now = time.time()
        at = max(now, _pace["next"])
        _pace["next"] = at + 1.0 / DISTRICT_PER_SECOND
    if at > now:
        time.sleep(at - now)


def http(fresh=False):
    """This thread's session, reused for bursts of requests and replaced after MAX_IDLE seconds.
    Every request to District gets its session here, once its turn has come (take_turn)."""
    take_turn()
    session = getattr(_local, "session", None)
    if session is not None and (fresh or time.time() - _local.last_used > MAX_IDLE):
        session.close()
        session = None
    if session is None:
        session = _local.session = requests.Session()
        session.headers.update(HEADERS)
    _local.last_used = time.time()
    return session


def fetch_html(url, timeout=TIMEOUT):
    """The page's text. Raises requests.HTTPError (with .response.status_code) on 4xx/5xx."""
    try:
        res = http().get(url, timeout=timeout)
    except (requests.ConnectionError, requests.Timeout):
        res = http(fresh=True).get(url, timeout=timeout)  # one more try on a new connection
    _local.last_used = time.time()
    res.raise_for_status()
    return res.content.decode("utf-8", errors="replace")


NEXT_DATA_TAG = '<script id="__NEXT_DATA__" type="application/json">'


def next_data(page):
    start = page.find(NEXT_DATA_TAG)  # a plain search: much quicker than a regex over a 500 KB page
    if start < 0:
        match = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.DOTALL)
        return json.loads(match.group(1)) if match else {}
    start += len(NEXT_DATA_TAG)
    end = page.find("</script>", start)
    return json.loads(page[start:end]) if end > start else {}


def dig(node, *keys):
    for key in keys:
        node = node.get(key) if isinstance(node, dict) else None
    return node


# ---------------------------------------------------------------------------
# Links
# ---------------------------------------------------------------------------
def clean_cinema_url(value):
    """Return a usable district.in link (adding https:// if it's missing), or None."""
    url = (value or "").strip()
    if url and not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    host = (urlparse(url).hostname or "").lower()
    if host == "district.in" or host.endswith(".district.in"):
        return url
    return None


def cinema_name_from_url(url):
    slug = str(url or "").split("?")[0].rstrip("/").split("/")[-1]
    slug = re.sub(r"-CD\d+$", "", slug, flags=re.I)
    return slug.replace("-", " ").title() or "Cinema"


def cinema_id_from_url(url):
    match = re.search(r"-CD(\d+)", str(url or ""), re.I)
    return match.group(1) if match else None


def query_url(page_url, date):
    base = page_url.split("?")[0].strip()
    return f"{base}?fromdate={date}" if date else base


def city_movie_url(movie_url, city, date=None):
    """A movie's page for one city, which lists every cinema's shows there, or None."""
    base, count = re.subn(r"-movie-tickets-MV(\d+)$", rf"-movie-tickets-in-{city}-MV\1",
                          str(movie_url or "").split("?")[0].rstrip("/"))
    return query_url(base, date) if count else None


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-") or "cinema"


# ---------------------------------------------------------------------------
# Shows
# ---------------------------------------------------------------------------
def build_movie_lookup(movies):
    """Map every ID District uses for a movie (movie code, contentId) to its details."""
    lookup = {}
    for m in movies:
        if not isinstance(m, dict):
            continue
        name = m.get("name") or m.get("label")
        if not name:
            continue
        info = {
            "name": name,
            "content_id": m.get("contentId"),
            "format": m.get("scrnFmt") if isinstance(m.get("scrnFmt"), str) else None,
        }
        keys = [m.get("id"), m.get("contentId")]
        for group in m.get("languageFormatGroups") or []:
            for fmt in group.get("screenFormats") or []:
                keys.append(fmt.get("movieCode"))
        for key in keys:
            if key not in (None, ""):
                lookup.setdefault(str(key), info)
    return lookup


def lowest_price(areas):
    prices = [to_float(a.get("price")) for a in (areas or []) if isinstance(a, dict)]
    prices = [p for p in prices if p > 0]
    return min(prices) if prices else 0.0


def session_booking_url(session, content_id, fallback):
    """Deep link to the seat picker for one show.

    District shows "Booking is now closed" unless the movie's format code is in the path and
    ends the session id, and the show's date is included. City pages call that code "mcd", and
    their own encSessionId ends in the cinema's id instead, so it can't be used as it is.
    """
    s = session
    fid = str(s.get("fid") or s.get("mcd") or "").lower()
    if not fid:
        return fallback
    if all(s.get(k) for k in ("cid", "sid", "mid")):
        enc = f"{s['cid']}-{s['sid']}-{str(s['mid']).lower()}-{fid}"
    elif s.get("encSessionId"):
        enc = s["encSessionId"]
    else:
        return fallback
    start = parse_time(s.get("showTime"), naive_is_utc=True)
    date = f"&fromdate={start.strftime('%Y-%m-%d')}" if start else ""
    url = f"https://www.district.in/movies/seat-layout/{fid}?encsessionid={enc}{date}&freeseating=false&fromsessions=true&type=CINEMAS"
    if content_id:
        url += f"&contentid={content_id}"
    return url


def cinema_page_url(entity_url):
    """City pages link a cinema as /<slug>-c/<id>; its own page is /movies/<slug>-CD<id>."""
    match = re.fullmatch(r"/(.+)-c/(\d+)", str(entity_url or ""))
    return f"https://www.district.in/movies/{match.group(1)}-CD{match.group(2)}" if match else None


def make_show(session, title, cinema, content_id, fallback_url, fmt=None, cinema_url=None):
    s = session
    return {
        "title": title,
        "cinema": cinema,
        "cinema_url": cinema_url,
        "format": s.get("scrnFmt") or fmt or s.get("premiumLabel") or "2D",
        "lang": s.get("lang") or "",
        # District's session times are UTC with no timezone marker.
        "start": parse_time(s.get("showTime"), naive_is_utc=True),
        "audi": s.get("audi", ""),
        "avail": to_int(s.get("avail")),
        "total": to_int(s.get("total")),
        # District greys out a show it won't sell ("D"), whatever its seat count says.
        "closed": str(s.get("statusColor") or "").upper() == "D",
        "price": lowest_price(s.get("areas")),
        "url": session_booking_url(s, content_id, fallback_url),
    }


def sort_shows(shows):
    shows.sort(key=lambda s: s["start"].timestamp() if s["start"] else float("inf"))
    return shows


def has_session_list(data):
    """Does the page carry District's session list for its day (even an empty one)? Pages always
    have; a page without one would mean District changed its layout."""
    if "sessions" in (data.get("pageData") or {}):
        return True
    return any(isinstance(b, dict) and "sessions" in (b.get("pageData") or {})
               for b in (data.get("serverState") or {}).values())


def find_sessions(data):
    """District files a cinema's shows under a key that changes with the URL
    (the cinema ID, or cinema ID + date), so take whichever block has them."""
    sessions = (data.get("pageData") or {}).get("sessions") or []
    if sessions:
        return sessions, list(data.get("groupedMovies") or [])
    for block in (data.get("serverState") or {}).values():
        if not isinstance(block, dict):
            continue
        found = (block.get("pageData") or {}).get("sessions") or []
        if found:
            meta = block.get("meta") or {}
            return found, list(meta.get("movies") or []) + list(meta.get("groupedMovies") or [])
    return [], []


def parse_cinema_page(page, url, data=None):
    """One cinema's page -> (cinema_name, shows). Each show has an IST `start` datetime.
    `data` is the page's __NEXT_DATA__, when it's been read already."""
    data = dig(next_data(page) if data is None else data, "props", "pageProps", "data") or {}
    # "cinemaName" is built from the link; the session block's meta has District's real name.
    real_names = [dig(block, "meta", "cinema", "name") for block in (data.get("serverState") or {}).values()
                  if isinstance(block, dict)]
    cinema_name = next((n for n in real_names if n), None) or data.get("cinemaName") or cinema_name_from_url(url)
    cinema_url = url.split("?")[0]
    shows = []

    # 1. Live session data (has seat counts)
    sessions, movies = find_sessions(data)
    lookup = build_movie_lookup(movies)
    for s in sessions:
        movie = lookup.get(str(s.get("mid"))) or lookup.get(str(s.get("contentId"))) or {}
        title = movie.get("name") or f"{s.get('lang', '')} movie".strip()
        shows.append(make_show(s, title, cinema_name, movie.get("content_id") or s.get("contentId"), url,
                               movie.get("format"), cinema_url))

    # 2. Schema.org events: District's own booking links for those shows, and the shows themselves
    # (with no seat counts) only when the page has no session list at all. With one, a show it
    # doesn't have has started or isn't sold any more, so it isn't counted: an unknown seat count
    # counts as open, and would keep a sold-out day looking open. This also keeps a cinema's shows
    # the same whether they came from its page or its sessions request (fetch_cinema_sessions).
    listed_live = has_session_list(data)
    for block in re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', page, re.DOTALL):
        try:
            item = json.loads(block)
        except ValueError:
            continue
        for ev in item if isinstance(item, list) else [item]:
            if not isinstance(ev, dict) or ev.get("@type") != "ScreeningEvent":
                continue
            name = ev.get("name", "")
            title = (ev.get("workPresented") or {}).get("name") or name
            start = parse_time(ev.get("startDate"), naive_is_utc=False)
            offers = ev.get("offers") or {}
            if isinstance(offers, list):
                offers = offers[0] if offers else {}
            book_url = offers.get("url") or url

            # The same show from the session data: by its session id, or by movie and time when
            # that's unambiguous. Two screens can show the same movie at the same time, and each
            # must keep its own link.
            sid = re.search(r"encsessionid=[^-&]+-([^-&]+)-", book_url)
            same = next((s for s in shows if f"-{sid.group(1)}-" in s["url"]), None) if sid else None
            if same is None:
                alike = [s for s in shows if s["title"].lower() == title.lower() and s["start"] == start]
                if len(alike) > 1:
                    continue
                same = alike[0] if alike else None
            if same:
                same["url"] = book_url
                continue
            if listed_live:
                continue
            sold_out = str(offers.get("availability", "")).endswith("SoldOut")
            shows.append({
                "title": title,
                "cinema": cinema_name,
                "cinema_url": cinema_url,
                "format": ev.get("videoFormat") or ("IMAX" if "IMAX" in name else "3D" if "3D" in name else "2D"),
                "start": start,
                "audi": "",
                "avail": 0 if sold_out else None,
                "total": None,
                "price": to_float(offers.get("price")),
                "url": book_url,
            })
    return cinema_name, sort_shows(shows)


def parse_city_movie_page(page, url, data=None):
    """A movie's city page -> (movie_name, shows across every cinema in the city)."""
    state = dig(next_data(page) if data is None else data, "props", "pageProps", "data", "serverState") or {}
    shows, movie_name = [], None
    for block in (state.get("movieSessions") or {}).values():
        if not isinstance(block, dict):
            continue
        meta = block.get("meta") or {}
        movie = meta.get("movie") or {}
        movie_name = movie_name or movie.get("name")
        content_id = movie.get("content_id")
        for cinema in block.get("arrangedSessions") or []:
            name = cinema.get("entityName") or "Cinema"
            cinema_url = cinema_page_url(cinema.get("entityUrl"))
            for s in cinema.get("sessions") or []:
                shows.append(make_show(s, movie_name or "Movie", name, content_id, url, cinema_url=cinema_url))
    return movie_name, sort_shows(shows)


ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def listed_dates(data, kind):
    """The dates District lists shows on, for a page's cinema (or its movie across the city),
    whatever date the page itself is for: the row of dates its page lets you pick from.
    A frozenset of "YYYY-MM-DD", or None when the page doesn't say."""
    state = dig(data, "props", "pageProps", "data", "serverState") or {}
    blocks = (state.get("movieSessions") or {}).values() if kind == "city" else state.values()
    for block in blocks:
        if not isinstance(block, dict):
            continue
        dates = dig(block, "data", "sessionDates")
        if dates is None and kind == "city":
            dates = dig(block, "meta", "showDates")
        if isinstance(dates, list) and all(isinstance(d, str) and ISO_DATE.fullmatch(d) for d in dates):
            return frozenset(dates)
    return None


# ---------------------------------------------------------------------------
# A cinema's shows from District's own sessions request
# ---------------------------------------------------------------------------
SESSIONS_API = "https://www.district.in/gw/consumer/movies/v1/cinema/sessions"
SESSIONS_QUERY = {"meta": 1, "reqData": 1, "version": 3, "site_id": 1, "channel": "web", "child_site_id": 1,
                  "platform": "district"}
API_FAILS_BEFORE_REST = 3  # sessions requests failing in a row before cinema pages are loaded alone
API_REST = 600             # for this long, then the sessions request is tried again
_api = {"failed": 0, "rest_until": 0.0, "used": 0, "fell_back": 0, "last_error": ""}
_api_lock = threading.Lock()


def guest_token():
    """A guest's token, made as District's pages make one for each of their requests: the time,
    then random. (District only checks that there is one.)"""
    tail = "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(11))
    return f"{int(time.time() * 1000)}_{secrets.randbelow(10 ** 17)}_{tail}"


def api_headers():
    """What District's pages send with their own requests (no login: a guest's)."""
    return {"Accept": "application/json", "x-app-type": "ed_web", "api_source": "district", "x-guest-token": guest_token()}


def sessions_query(url):
    """(cinema id, date) a cinema page link names, for its sessions request, or None."""
    cinema_id = cinema_id_from_url(url)
    date = (parse_qs(urlparse(str(url or "")).query).get("fromdate") or [""])[0]
    return (cinema_id, date) if cinema_id and ISO_DATE.fullmatch(date) else None


def fetch_cinema_sessions(url, timeout=TIMEOUT):
    """One cinema's shows for one date from the sessions request its cinema page's script makes:
    the same data the page carries (shows, seats, prices, the dates listed), about 7 KB instead of
    46 KB. Shaped like the page's __NEXT_DATA__, so the page's parser reads it unchanged. Raises
    when it can't be asked (no cinema id or date in the link), doesn't come, or looks different."""
    query = sessions_query(url)
    if not query:
        raise ValueError("the link doesn't say which cinema and date")
    cinema_id, date = query
    res = http().get(SESSIONS_API, params=dict(SESSIONS_QUERY, cinemaId=cinema_id, date=date),
                     headers=api_headers(), timeout=timeout)
    res.raise_for_status()
    answer = res.json()
    if not isinstance(answer, dict) or not isinstance((answer.get("pageData") or {}).get("sessions"), list):
        raise ValueError("District's sessions answer looked different")
    return {"props": {"pageProps": {"data": {"serverState": {"sessions": answer}}}}}


def api_ready():
    """Ask the sessions request first? Only in the running app (never a test), and not while it's
    resting after failing several times in a row."""
    from . import engine

    running = engine._thread is not None and engine._thread.is_alive()
    with _api_lock:
        return running and time.time() >= _api["rest_until"]


def api_went(ok, error=None):
    with _api_lock:
        if ok:
            _api["failed"] = 0
            _api["used"] += 1
            return
        _api["failed"] += 1
        _api["fell_back"] += 1
        _api["last_error"] = str(error)[:160]
        rest = _api["failed"] >= API_FAILS_BEFORE_REST
        if rest:
            _api.update(failed=0, rest_until=time.time() + API_REST)
    if rest:
        add_log(f"⚠️ District's sessions request failed {API_FAILS_BEFORE_REST} times in a row ({str(error)[:100]}), "
                f"so cinema pages are loaded instead for {API_REST // 60} min.", owners=())


def api_status():
    """{"used", "fell_back", "resting" (seconds), "last_error"} since the last restart, for the admin."""
    with _api_lock:
        return {"used": _api["used"], "fell_back": _api["fell_back"], "last_error": _api["last_error"],
                "resting": max(0, round(_api["rest_until"] - time.time()))}


def fetch_page(kind, url):
    """Fetch and parse one page: (place, shows, listed_dates). kind is "cinema" or "city".

    A cinema's shows come from its sessions request (fetch_cinema_sessions) when that works, else
    from its page, as before; both give the very same shows. Each show says when its data came
    ("seen_at"): a seat read asked for because of it must have started after that
    (seatmap.read_seats), so it never shows the seats from before a change."""
    page, data = "", None
    if kind == "cinema" and sessions_query(url) and api_ready():
        try:
            data = fetch_cinema_sessions(url)
            api_went(True)
        except Exception as e:  # the page, as before
            api_went(False, e)
    if data is None:
        page = fetch_html(url)
        data = next_data(page)  # read once: the shows and the dates both come from it
    seen_at = time.time()
    if kind == "city":
        place, shows = parse_city_movie_page(page, url, data)
    else:
        place, shows = parse_cinema_page(page, url, data)
    for show in shows:
        show["seen_at"] = seen_at
    return place, shows, listed_dates(data, kind)


def fetch_shows(kind, url):
    """Fetch and parse one page: (place, shows). kind is "cinema" or "city"."""
    place, shows, _ = fetch_page(kind, url)
    return place, shows


# ---------------------------------------------------------------------------
# Directory: cities, their cinemas, and what's showing
# ---------------------------------------------------------------------------
CITY_SITEMAP_URL = "https://cdn.district.in/sitemap/sitemap-cinema-city.xml"
UPCOMING_URL = "https://www.district.in/movies/upcoming-movies"
MOVIES_HOME_URL = "https://www.district.in/movies/"
POPULAR_CITIES = [
    "chennai", "bengaluru", "mumbai", "new-delhi", "hyderabad", "kolkata", "pune", "ahmedabad", "kochi",
    "coimbatore", "gurgaon", "noida", "jaipur", "lucknow", "chandigarh", "vizag", "madurai", "trivandrum",
    "mysuru", "indore",
]
_cache = {}
_cache_lock = threading.Lock()


def cached(key, ttl, loader, fallback=None, retry_after=300, max_age=None):
    """Return a cached value, reloading it after `ttl` seconds (or sooner, if the caller's
    `max_age` is shorter).

    If a reload fails, keep serving the last good value (or `fallback`) and try again
    after `retry_after` seconds. With nothing to fall back on, the error is raised.
    """
    with _cache_lock:
        hit = _cache.get(key)
    now = time.time()
    if hit and hit["expires"] > now and (max_age is None or now - hit["loaded"] < max_age or hit.get("failed")):
        return hit["value"]
    try:
        value, expires, failed = loader(), now + ttl, False
    except Exception:
        value = hit["value"] if hit else fallback
        if value is None:
            raise
        expires, failed = now + min(retry_after, max_age or retry_after), True
    with _cache_lock:
        _cache[key] = {"value": value, "expires": expires, "loaded": now, "failed": failed}
    return value


def peek(key):
    """A cached value and its age in seconds, without loading anything. None if not cached."""
    with _cache_lock:
        hit = _cache.get(key)
    return None if hit is None else {"value": hit["value"], "age": time.time() - hit["loaded"]}


def city_label(key):
    return str(key or "").replace("-", " ").title()


def load_cities():
    """Every city District lists cinemas for, from its public sitemap."""
    keys = set(re.findall(r"/movies/cinemas-in-([a-z0-9-]+)\s*</loc>", fetch_html(CITY_SITEMAP_URL)))
    if not keys:
        raise ValueError("no cities found in District's sitemap")
    return sorted(keys)


def city_choices():
    keys = set(cached("cities", 24 * 3600, load_cities, fallback=POPULAR_CITIES))
    top = [k for k in POPULAR_CITIES if k in keys]
    rest = sorted((k for k in keys if k not in top), key=city_label)
    return [(city_label(k), k) for k in top + rest]


def movie_card(movie):
    """What the movie picker shows for one of District's movies: name, poster, languages, release date."""
    released = None
    try:
        stamp = int(movie.get("release_date") or 0)
        if stamp > 0:
            released = datetime.fromtimestamp(stamp, IST).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    if released and released >= "2080":
        released = None  # District's stand-in for "date not announced" (2090-01-01)
    langs = [str(x) for x in movie.get("languages") or [] if isinstance(x, str)]
    if not langs:
        langs = [v["language"] for v in movie.get("movie_variants") or [] if isinstance(v, dict) and v.get("language")]
    poster = movie.get("image") if str(movie.get("image") or "").startswith("https://") else None
    return {"id": str(movie.get("movie_id") or ""), "name": movie["name"], "url": movie.get("web_url"),
            "poster": poster, "langs": list(dict.fromkeys(langs)),
            "genres": [str(g) for g in movie.get("genres") or [] if isinstance(g, str)][:3],
            "censor": movie.get("censor") if movie.get("censor") not in (None, "", "TBA") else None,
            "released": released}


def parse_upcoming_page(page):
    """District's upcoming-movies page -> movies not out yet, soonest first (no date last)."""
    rails = dig(next_data(page), "props", "pageProps", "data", "serverState", "EDSResponse", "rails") or []
    movies = {}
    for rail in rails:
        for item in rail.get("items") or []:
            for node in [item] + list(item.get("children") or []):
                movie = dig(node, "ItemDetails", "MovieData") or {}
                if movie.get("name") and movie.get("movie_id"):
                    movies.setdefault(str(movie["movie_id"]), movie_card(movie))
    if not movies:
        raise ValueError("District's upcoming page didn't list any movies")
    return sorted(movies.values(), key=lambda m: (m["released"] or "9999", m["name"].lower()))


def parse_movies_home(page):
    """District's movies home page -> the movies it lists, with advance bookings for big releases.

    That page is streamed (Next.js app router), so its movies are inside the script chunks
    that call self.__next_f.push.
    """
    chunks = re.findall(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', page)
    stream = "".join(json.loads(c) for c in chunks)
    decoder, movies = json.JSONDecoder(), {}
    for match in re.finditer(r'"MovieData":\s*', stream):
        try:
            movie, _ = decoder.raw_decode(stream, match.end())
        except ValueError:
            continue
        if isinstance(movie, dict) and movie.get("name") and movie.get("movie_id"):
            movies.setdefault(str(movie["movie_id"]), movie_card(movie))
    return list(movies.values())


def upcoming_movies():
    """Movies that may open for booking: District's upcoming list, plus its movies home page
    (big releases with advance bookings move there). Soonest first; cached for 3 hours."""
    def load():
        found = {m["name"].lower(): m for m in parse_upcoming_page(fetch_html(UPCOMING_URL))}
        try:
            for m in parse_movies_home(fetch_html(MOVIES_HOME_URL)):
                found.setdefault(m["name"].lower(), m)
        except Exception:
            pass  # the upcoming list alone is still useful
        return sorted(found.values(), key=lambda m: (m["released"] or "9999", m["name"].lower()))
    return cached("upcoming", 3 * 3600, load, fallback=[])


def parse_city_page(page):
    """District's 'cinemas in <city>' page -> {"cinemas": [...], "movies": [...]}."""
    rails = dig(next_data(page), "props", "pageProps", "data", "serverState", "EDSResponse", "rails") or []
    links = {cid: path for path, cid in re.findall(r"(/movies/[a-z0-9-]+-CD(\d+))", page)}
    cinemas, movies = {}, {}
    for rail in rails:
        for item in rail.get("items") or []:
            info = dig(item, "ItemDetails", "CinemaData") or {}
            cid, name = str(info.get("cinema_id") or ""), info.get("cinema_name")
            if not cid or not name or cid in cinemas:
                continue
            here = []
            for child in item.get("children") or []:
                movie = dig(child, "ItemDetails", "MovieData") or {}
                if not movie.get("name"):
                    continue
                here.append(movie["name"])
                if movie.get("movie_id") and movie.get("web_url"):
                    movies.setdefault(str(movie["movie_id"]), movie_card(movie))
            cinemas[cid] = {
                "id": cid,
                "name": name,
                # District takes the cinema's display name from the link, so prefer its own links.
                "url": "https://www.district.in" + links.get(cid, f"/movies/{slugify(name)}-CD{cid}"),
                "movies": list(dict.fromkeys(here)),
            }
    if not cinemas:
        raise ValueError("District's page didn't list any cinemas")
    return {"cinemas": sorted(cinemas.values(), key=lambda c: c["name"].lower()),
            "movies": sorted(movies.values(), key=lambda m: m["name"].lower())}


def valid_city(city):
    city = str(city or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9-]{1,60}", city):
        raise ValueError("Pick a city from the list")
    return city


def city_directory(city, max_age=None):
    """A city's cinemas and movies, cached for 30 minutes (or `max_age` seconds, if shorter)."""
    city = valid_city(city)
    return cached(f"city:{city}", 30 * 60,
                  lambda: parse_city_page(fetch_html(f"https://www.district.in/movies/cinemas-in-{city}")),
                  max_age=max_age)


def city_cinemas(city):
    return city_directory(city)["cinemas"]


def known_cinema_name(url):
    """District's name for a cinema, from any city list already loaded (no network)."""
    cid = cinema_id_from_url(url)
    with _cache_lock:
        lists = [hit["value"] for key, hit in _cache.items() if key.startswith("city:")]
    return next((c["name"] for d in lists for c in d["cinemas"] if cid and c["id"] == cid), None)


def city_of_cinema(url):
    """The city a cinema is in: from a city list already loaded, else from the end of its link
    (".../pvr-palazzo-the-nexus-vijaya-mall-chennai-CD123"). None if neither says. No network."""
    cid = cinema_id_from_url(url)
    with _cache_lock:
        lists = [(key[len("city:"):], hit["value"]) for key, hit in _cache.items() if key.startswith("city:")]
    for city, directory in lists:
        if cid and any(c.get("id") == cid for c in (directory or {}).get("cinemas") or []):
            return city
    slug = re.sub(r"-CD\d+$", "", str(url or "").split("?")[0].rstrip("/").split("/")[-1], flags=re.I).lower()
    hit = peek("cities")
    found = [c for c in (hit["value"] if hit else POPULAR_CITIES) if slug.endswith("-" + c)]
    return max(found, key=len) if found else None


def poster_for(name):
    """A movie's poster from the lists already loaded (cities and coming soon), or None. No network."""
    key = str(name or "").strip().lower()
    if not key:
        return None
    with _cache_lock:
        lists = [hit["value"] for k, hit in _cache.items() if k.startswith("city:") or k == "upcoming"]
    for value in lists:
        for m in (value.get("movies") if isinstance(value, dict) else value) or []:
            if isinstance(m, dict) and str(m.get("name", "")).lower() == key and m.get("poster"):
                return m["poster"]
    return None


def release_of(name):
    """A movie's release date ("2026-12-18") from the lists already loaded (coming soon and the
    cities), by its exact name, or None. No network."""
    key = str(name or "").strip().lower()
    if not key:
        return None
    with _cache_lock:
        lists = [hit["value"] for k, hit in _cache.items() if k.startswith("city:") or k == "upcoming"]
    for value in lists:
        for m in (value.get("movies") if isinstance(value, dict) else value) or []:
            if isinstance(m, dict) and str(m.get("name", "")).strip().lower() == key and m.get("released"):
                return m["released"]
    return None


def short_cinema_name(name):
    """How BookTick shows a cinema: District's name without the city it ends with ('PVR Grand Mall,
    Velachery, Chennai' -> 'PVR Grand Mall, Velachery'). Only a city District lists is cut, so
    'PVR Aerohub, Chennai (Audi 3)' and names without one stay whole."""
    name = str(name or "").strip()
    head, comma, last = name.rpartition(",")
    hit = peek("cities")
    cities = set(hit["value"]) if hit else set(POPULAR_CITIES)
    if comma and head.strip() and re.sub(r"\s+", "-", last.strip().lower()) in cities:
        return head.strip()
    return name


def cinema_label(cinema, city):
    """'PVR Grand Mall, Velachery, Chennai' -> 'PVR Grand Mall, Velachery' (the city is already picked)."""
    return re.sub(rf",\s*{re.escape(city_label(city))}\s*$", "", cinema["name"], flags=re.I) or cinema["name"]


def matching_movies(movies, keywords):
    """Movies in a city's list whose name contains any keyword."""
    return [m for m in movies if any(k in m["name"].lower() for k in keywords)]
