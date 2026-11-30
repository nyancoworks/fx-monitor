"""Track missing source bars independently of the moving decision cache."""
from datetime import datetime
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


def open_slot(stamp):
    local = datetime.fromtimestamp(stamp, NY)
    return (local.weekday() < 4 or local.weekday() == 4 and local.hour < 17
            or local.weekday() == 6 and local.hour >= 17)


def reconcile(cache, tf, now):
    step = {"m5": 300, "h1": 3600}[tf]
    latest = (now // step - 1) * step
    present = {row["timestamp"] for row in cache.get(tf, [])}
    state = cache.setdefault("gap_recovery_v1", {}).setdefault(tf, {})
    pending = state.setdefault("pending", {})
    if not present:
        return
    # Scan legacy cache once, then advance the cursor even on quota exhaustion.
    start = state.get("next", min(present))
    stop = min(latest + step, start + 4096 * step)
    for stamp in range(start, stop, step):
        if stamp not in present and open_slot(stamp):
            pending.setdefault(str(stamp), 0)
    state["next"] = max(start, stop)
    for stamp in present:
        pending.pop(str(stamp), None)


def request_window(cache, tf, limit, now, retained):
    step = {"m5": 300, "h1": 3600}[tf]
    latest = (now // step - 1) * step
    pending = cache["gap_recovery_v1"][tf]["pending"]
    # One existing request only. A weekend may occupy 49 UTC hours.
    eligible = [key for key, attempts in pending.items()
                if attempts < 3 and 0 <= latest - int(key) < (retained + 49 * 3600 // step) * step]
    if not eligible:
        return limit
    for key in eligible:
        pending[key] += 1
    return max(limit, 1 + (latest - min(map(int, eligible))) // step)
