"""Memory and CPU, for the admin's engine card: BookTick's own (the app and the browsers it runs
for seat pages) and the whole machine's. Read with psutil when it's installed; without it, nothing
is shown."""
import os
import threading

try:
    import psutil
except ImportError:  # pragma: no cover - installed from requirements.txt
    psutil = None

_procs = {}  # pid -> psutil.Process, kept so each one's CPU is measured since the last look
_lock = threading.Lock()


def size(n):
    """'740 MB', '1.2 GB'."""
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def snapshot():
    """{"app", "browsers", "cpu", "machine_used", "machine_total", "machine_cpu"} (bytes and % of the
    whole machine), or None without psutil. CPU is since the last snapshot (the first reads 0)."""
    if psutil is None:
        return None
    try:
        me = psutil.Process(os.getpid())
        procs = [me] + me.children(recursive=True)
    except psutil.Error:
        return None
    app = browsers = 0
    cpu = 0.0
    with _lock:
        alive = set()
        for p in procs:
            kept = _procs.setdefault(p.pid, p)
            alive.add(p.pid)
            try:
                cpu += kept.cpu_percent(None)
                rss = kept.memory_info().rss
            except psutil.Error:
                continue
            if p.pid == me.pid:
                app += rss
            else:
                browsers += rss  # Chromium and Playwright's driver
        for pid in [pid for pid in _procs if pid not in alive]:
            del _procs[pid]
    vm = psutil.virtual_memory()
    return {"app": app, "browsers": browsers, "cpu": cpu / (psutil.cpu_count() or 1),
            "machine_used": vm.total - vm.available, "machine_total": vm.total,
            "machine_cpu": psutil.cpu_percent(None)}


def describe(snap):
    """('BookTick', 'Memory 1.1 GB (browsers 740 MB) · CPU 4%'), ('Machine', ...) rows."""
    if not snap:
        return []
    mine = f"Memory {size(snap['app'] + snap['browsers'])}"
    if snap["browsers"]:
        mine += f" (browsers {size(snap['browsers'])})"
    return [("BookTick uses", f"{mine} · CPU {snap['cpu']:.0f}%"),
            ("Whole machine", f"Memory {size(snap['machine_used'])} of {size(snap['machine_total'])} · "
                              f"CPU {snap['machine_cpu']:.0f}%")]
