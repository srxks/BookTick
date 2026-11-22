"""Sending alerts in the background, so a check never waits on ntfy, Telegram or Discord.

When bookings open on a page dozens of watchers follow, each of them is told at once: their
alerts go out side by side (ALERT_WORKERS at a time) instead of one after another. One
watcher's own alerts still go out in the order they were decided (bookings opened, then its
seat maps, then a reminder), one at a time.
"""
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from .config import ALERT_WORKERS

_pool = ThreadPoolExecutor(ALERT_WORKERS, thread_name_prefix="booktick-alert")
_lock = threading.Lock()
_queues = {}  # watcher id -> deque of (job, done): its alerts waiting, the first one going out now


def send(key, job):
    """Run job() in the background, after anything already queued for watcher `key`.
    Returns a threading.Event that's set once it has run."""
    done = threading.Event()
    with _lock:
        waiting = _queues.get(key)
        start = waiting is None
        if start:
            waiting = _queues[key] = deque()
        waiting.append((job, done))
    if start:
        _pool.submit(_drain, key)
    return done


def _drain(key):
    while True:
        with _lock:
            job, done = _queues[key][0]
        try:
            job()
        except Exception as e:  # an alert reports its own failures; this keeps the queue moving
            print(f"Alert failed: {e}", flush=True)
        finally:
            done.set()
        with _lock:
            waiting = _queues[key]
            waiting.popleft()
            if not waiting:
                del _queues[key]
                return


def idle(timeout=5.0):
    """Wait until every queued alert has gone out. True if they all did within `timeout`."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with _lock:
            if not _queues:
                return True
        time.sleep(0.01)
    return False


def backlog():
    """Alerts waiting to go out (for the admin panel)."""
    with _lock:
        return sum(len(q) for q in _queues.values())
