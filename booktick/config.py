"""Brand, settings and limits. Secrets come from the environment (Space secrets)."""
import os

APP_NAME = "BookTick"
APP_TAGLINE = "Get pinged the second tickets open for your movie on District."
AUTHOR_NAME = "Sabarish SB"
GITHUB_USER = "sabarishh14"
GITHUB_URL = f"https://github.com/{GITHUB_USER}"
GITHUB_AVATAR = f"https://github.com/{GITHUB_USER}.png?size=96"
BRAND_DISCORD_COLOR = 0xF9573A

# --- Secrets --------------------------------------------------------------------
# Postgres connection string. Without it, watchers go to a local JSON file.
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
# Unlocks the admin controls (engine pause, check interval, every watcher). Without it,
# nobody can use them.
ADMIN_KEY = os.environ.get("ADMIN_KEY", "").strip()
# Where this app can be reached from the internet, for the buttons in alerts. Hugging Face
# sets SPACE_HOST by itself; anywhere else, set PUBLIC_URL. Without either, alerts have no buttons.
PUBLIC_URL = (os.environ.get("PUBLIC_URL", "").strip()
              or (f"https://{os.environ['SPACE_HOST'].strip()}" if os.environ.get("SPACE_HOST") else "")).rstrip("/")
# The website (frontend/, on Vercel) once it's live. This page then shows a banner that opens
# it with this browser's key in the link, so the same watchers show there. Links in alerts keep
# pointing here: this page is what carries each person's key across. Empty: no banner.
WEBSITE_URL = os.environ.get("WEBSITE_URL", "").strip().rstrip("/")
# An ntfy.sh access token (tk_…) from your own ntfy account, used only for the one-time
# "your watcher is paused" notes (catchup.tell_paused). Alerts never use it: each person's
# alerts go out with their own free ntfy key (static/ntfy_connect.js). NTFY_TOKEN is read too.
NTFY_NOTE_TOKEN = (os.environ.get("NTFY_NOTE_TOKEN", "") or os.environ.get("NTFY_TOKEN", "")).strip()
# A person's ntfy key with this many messages or fewer left today is swapped for a new free
# account's, by their browser, the next time they open BookTick (static/ntfy_connect.js). ntfy's
# maintainer allowed making a new account once one's daily allowance is used up (Nov 2026).
NTFY_LOW_LEFT = 10

# --- A note for everyone ------------------------------------------------------------
# Shown at the top of the page for a few seconds each time it opens (it stays while you hover
# or touch it). Set NOTICE = None to stop showing it.
NOTICE = {
    "title": "Didn't expect the tweet to be a hit 😭",
    # One paragraph per line.
    "body": [
        "So many of you joined that BookTick's free setup couldn't keep up.",
        "Your watchers kept tracking tickets the whole time. But ntfy only takes so many alerts a day for free, "
        "and we went way past that, so a lot of ntfy alerts never reached you. Sorry!",
        "Using ntfy? Your watcher is paused for now. Just tap Resume on it: it starts watching again right away.",
    ],
    # District's posters (its CDN), beside the title
    "posters": [
        ["Avengers: Doomsday", "https://cdn.district.in/movies-assets/images/cinema/"
                               "avenger-%20(1)-3e6ab470-d6ae-11f1-9d08-63dbb7fa7e8c.jpg"],
        ["Dune: Part Three", "https://cdn.district.in/movies-assets/images/cinema/"
                             "dune-3-b6b76310-d2a3-11f1-8420-573362bdcd46.jpg"],
    ],
    "seconds": 15,
}

# --- Checking -------------------------------------------------------------------
DEFAULT_INTERVAL = 6         # seconds between checks of the same District page
MIN_INTERVAL, MAX_INTERVAL = 5, 60
CITY_LIST_MAX_AGE = 60       # city-wide watchers re-read a city's cinema list at most this often
FETCH_WORKERS = 8            # District pages fetched at the same time
ALERT_WORKERS = 16           # watchers alerted at the same time (outbox.py)
DATES_TRUSTED_FOR = 90       # a place's list of dates with shows counts for this long after it was read…
DORMANT_RECHECK = 180        # …and a page for a date it doesn't list is still loaded this often, to be sure
MAX_BACKOFF = 600            # longest wait before retrying a page that keeps failing (seconds)
MAX_BLOCK_BACKOFF = 1800     # longest pause for everyone when District turns requests away
MAX_RANGE_DAYS = 7           # longest date range one watcher can cover


def env_int(name, default, low, high):
    """A whole number from an environment variable (a Space variable), kept between low and high."""
    try:
        return max(low, min(high, int(os.environ.get(name, "").strip())))
    except ValueError:
        return default


# Most "bookings open" alerts (the first, then reminders) a watcher can ask for. The MAX_ALERTS
# variable on the Space sets it; watchers saved with more are brought down to it.
MAX_ALERTS = env_int("MAX_ALERTS", 3, 1, 20)
KEEP_FINISHED_DAYS = 7       # finished watchers are removed this many days after their last date
SEATS_MIN_DEFAULT = 5        # seats a show must get back (from sold out too) for a "seats released" alert…
SEATS_MIN_SAVED = 1          # watchers saved before there was a choice keep alerting for any seat
SEATS_MIN_MAX = 20           # …or what the watcher sets, 0 (off) to this; a seat or two back is usually a failed payment
SEATS_MIN_CHOICES = [("Any seat", 1), ("2 or more", 2), ("5 or more", 5), ("10 or more", 10), ("20 or more", 20),
                     ("Off", 0)]  # the quick picks on a watcher's card
MORE_SEATS_GAP = 900         # a cinema that opens, closes and opens again is announced at most this often
SEATS_BACK_GAP = 600         # "seats released" alerts at most this often per watcher (what comes between waits)
NEW_SHOWS_GAP = 180          # "new shows" alerts at most this often per watcher (shows added between wait too)
DAY_END_MARGIN = 1800        # shows leaving a page within this long of its last show's start: the day ending, not a close
CINEMA_FLAP_GAP = 600        # "closed at <cinema>" at most this often per cinema (seats can blink 0 -> 1 -> 0)
CITY_SPREAD_GAP = 180        # a city-wide watcher names the cinemas that opened since, at most this often
ALERT_LOG_KEEP = 12          # alerts a watcher's card lists (the newest)
MAX_SEATMAPS = 8             # seat maps sent when bookings open: one per matching show, earliest first
# Seat maps after an alert: off unless the SEATMAPS variable on the Space is "on" (the admin can
# also switch them on or off in Settings, until the next restart).
SEATMAPS = os.environ.get("SEATMAPS", "").strip().lower() in ("1", "on", "true", "yes")
# Seat reads (seatmap.py: District's own seat request, no browser) for on-sale checks, rows, seat
# trackers and seat maps. SEAT_READERS read side by side (light threads, about 0.3 s a read), at
# most SEAT_READS_PER_SECOND a second in all, so District sees no more than a few visitors would
# send. SEAT_READS=off on the Space stops them (alerts then go out as when seats can't be read).
SEAT_READERS = env_int("SEAT_READERS", 8, 1, 16)
SEAT_READS_PER_SECOND = env_int("SEAT_READS_PER_SECOND", 10, 1, 30)
SEAT_READS = os.environ.get("SEAT_READS", "on").strip().lower() not in ("0", "off", "false", "no")
# Every request to District (pages, sessions requests, seat reads) waits its turn: at most this
# many a second in all. Right after a restart every page is due at once, and fast answers turned
# that into a burst District refused for 5 minutes (26 Nov). The DISTRICT_PER_SECOND variable sets it.
DISTRICT_PER_SECOND = env_int("DISTRICT_PER_SECOND", 20, 2, 60)
# Priority people (the admin marks them on a watcher card) hear first: everyone else's alerts wait
# this many seconds, while a priority person watches the same movie. The admin changes it in
# Settings until the next restart; the PRIORITY_DELAY variable on the Space sets where it starts.
PRIORITY_DELAY = env_int("PRIORITY_DELAY", 60, 0, 600)
PRIORITY_DELAY_CHOICES = [0, 15, 30, 60, 90, 120, 180, 300]
RELEASE_GAP_DAYS = 45        # show dates this far from the movie's release get a warning (release.py)

# --- Seat tracker ---------------------------------------------------------------
TRACK_DAYS_AHEAD = 7         # how far ahead a tracker's day can be
MAX_TRACKED_SHOWS = 60       # shows one tracker follows (seat counts for all; seat snapshots soonest first)
TRACK_SAVE_EVERY = 600       # seconds between saving a tracker's history to storage
TRACK_MAP_GAP = 300          # least time between seat snapshots of one show in its last 3 hours…
TRACK_MAP_GAP_FAR = 1200     # …and before that
TRACK_MAP_SPACING = 30       # least time between any two tracker snapshots, across everyone
RELEASE_MIN = 6              # seats that must come back in one go to count as released by the cinema
BLOCK_MIN = 10               # seats gone in one go to count as held back by the cinema (or a big group)
HOLD_WINDOW = 1200           # seats free again this soon after being taken were an unfinished booking
HOLD_MAX = 10                # …but only up to one booking's worth of seats at once
REPORT_AFTER = 600           # the report goes out this long after the last tracked show starts

# --- Limits (admins are exempt) -------------------------------------------------
MAX_WATCHERS_PER_PERSON = 5   # open watchers (watching or paused) per browser
MAX_WATCHERS_PER_NETWORK = 10  # per IP address, so new browsers don't get around the limit above
MAX_WATCHERS_TOTAL = 500
MAX_TRACKERS_PER_PERSON = 2   # seat trackers going at once per browser (each takes seat snapshots)
MAX_TRACKERS_TOTAL = 30
TEST_COOLDOWN = 60            # seconds between test alerts to the same ntfy topic / chat / webhook
TEST_ALERTS_PER_MINUTE = 20   # across everyone
PREVIEW_CACHE = 15            # seconds a preview reuses a page it just fetched

# --- Defaults and choices -------------------------------------------------------
DEFAULT_URL = "https://www.district.in/movies/inox-phoenix-market-city-formerly-jazz-cinemas-velachery-chennai-CD1020779"
DEFAULT_CITY = "chennai"
DEFAULT_CINEMA_LABEL = "INOX Phoenix Market City (formerly Jazz Cinemas), Velachery"
FORMAT_CHOICES = ["ANY", "IMAX", "4DX", "3D", "2D"]       # the seat tracker's format list
# A watcher's formats: (chip, words to look for, where). District's format field only says things
# like "2D", "3D" or "IMAX 3D"; premium screens show up in the screen's or the cinema's name
# ("4K RGB LASER DOLBY ATMOS"). "format" looks at the format and the screen's name; "any" also
# at the cinema's name. Words match whole, so "ICE" doesn't match "SERVICE".
FORMATS = [
    ("IMAX", ["IMAX"], "format"),
    ("4DX", ["4DX"], "format"),
    ("3D", ["3D"], "format"),
    ("2D", ["2D"], "format"),
    ("Dolby Atmos", ["ATMOS"], "any"),
    ("Laser", ["LASER"], "any"),
    ("4K", ["4K"], "any"),
    ("PLF", ["PLF"], "any"),
    ("ICE", ["ICE"], "format"),
    ("ScreenX", ["SCREENX", "SCREEN X"], "format"),
    ("MX4D", ["MX4D"], "format"),
    ("EPIQ", ["EPIQ"], "format"),
    ("P[XL]", ["P[XL]", "PXL"], "format"),
    ("Insignia", ["INSIGNIA"], "format"),
    ("Onyx", ["ONYX"], "format"),
    ("Dolby Cinema", ["DOLBY CINEMA"], "format"),
]
BASE_FORMATS = ["IMAX", "4DX", "3D", "2D"]  # always offered; the rest when a city's cinemas have them
MAX_CINEMAS_PER_WATCHER = 5   # cinemas one watcher can follow…
MAX_CINEMA_DAYS = 15          # …and cinemas × days, since each is a page checked every few seconds
# (key, label, from hour, to hour). Hours past 24 run into the next morning, so a
# 1 AM show counts as Night.
TIME_SLOTS = [
    ("morning", "Morning", 5, 12),
    ("afternoon", "Afternoon", 12, 16),
    ("evening", "Evening", 16, 20),
    ("night", "Night", 20, 29),
]
MAX_LOG_LINES = 2000          # kept in memory across everyone; each person sees their own

# --- Storage --------------------------------------------------------------------
DB_TABLE = "booktick_watchers"
# Daily visitor counts for the admin's Traffic panel (traffic.py), next to the watchers.
VISITS_TABLE = DB_TABLE.replace("watchers", "visits") if "watchers" in DB_TABLE else DB_TABLE[:56] + "_visits"
TASKS_FILE = "booktick_watchers.json"
LEGACY_TASKS_FILE = "district_tasks.json"  # file name used before the BookTick rename
