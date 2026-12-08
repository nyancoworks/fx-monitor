"""Conservative credit reservations for the existing serialized collection."""
import time

LIMIT = 800
RESERVE = 80
SAFE = LIMIT - RESERVE
PATH = 'data/api-credit-reservation.json'
# 16 symbols, up to M5 + H1 + one M5 catch-up, and the existing usage probe.
RUN_MAX = 49


def utc_day(now):
    return time.strftime('%Y-%m-%d', time.gmtime(now))


def reserve(previous, cache, run_id, now):
    day = utc_day(now)
    if previous and run_id <= previous['run_id']:
        raise ValueError('credit reservation already exists or newer run reserved')
    # A pre-ledger day can contain unrecorded consumption. Start conservatively
    # until UTC resets, or the already scheduled daily usage probe reconciles it.
    before = SAFE if previous is None else 0
    usage_checked = False
    for record in (previous, cache):
        if record and record.get('utc_day') == day:
            credits = record.get('credits', record.get('requests'))
            if type(credits) is not int or credits < 0:
                raise ValueError('invalid saved credit counter')
            before = max(before, credits)
            usage_checked |= record.get('usage_checked') is True
    return dict(utc_day=day, run_id=run_id, baseline=before,
                credits=max(before, min(SAFE, before + RUN_MAX)),
                prior_usage_checked=usage_checked, usage_checked=True)


def can_request(budget, reservation, now):
    if reservation is not None:
        # Refuse requests close enough to midnight that a timeout could cross it.
        if (utc_day(now + 30) != reservation['utc_day']
                or budget['requests'] >= reservation['request_limit']
                or budget['credits'] >= reservation.get('credits', SAFE)):
            return False
    return not budget.get('provider_daily_exhausted') and budget['credits'] < SAFE


def reconcile_usage(budget, payload):
    used = payload.get('daily_usage')
    if (type(used) is int and 0 <= used <= LIMIT
            and payload.get('plan_daily_limit') == LIMIT):
        # Count the usage request conservatively even if the provider already did.
        budget['credits'] = max(budget['credits'], used + 1)
