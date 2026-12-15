"""Temporary private collection. One pinned reservation only."""
import hashlib
import json
import os
import signal
import time
import requests
from .daily_credit import SAFE, RUN_MAX, utc_day
from .monitor_pairs import PAIRS

# SHA256 of private parent, UTC target epoch, inclusive remaining regular slots.
PIN = ('08859d284069b5730b4fd0cee678a3a794198661e8dc1c71aab813168da11052', 1797307200, 15)
EXTRA = 18
FILE = 'recovery82.json'


def extend(parent, previous, ledger, now):
    if not PIN or not previous or previous.get('settled') is not True:
        return False
    digest, target, slots = PIN
    if (os.getenv('GITHUB_RUN_ATTEMPT') != '1'
            or os.getenv('GITHUB_EVENT_NAME') != 'workflow_dispatch'
            or hashlib.sha256(parent.encode()).hexdigest() != digest
            or not target-600 <= now < target-420 or target % 3600
            or previous['utc_day'] != utc_day(now) or utc_day(target) != utc_day(now)
            or not ledger['prior_usage_checked'] or not 1 <= slots <= 24
            or ledger['baseline'] + RUN_MAX + EXTRA + 18*(slots-1) > SAFE):
        return False
    ledger['credits'] += EXTRA
    return True


def _expired(*args):
    raise TimeoutError


def collect(root, budget, reservation, key):
    if not PIN or not key or len(set(PAIRS)) != len(PAIRS) or len(PAIRS) != 16:
        return
    target = PIN[1]
    if signal.getitimer(signal.ITIMER_REAL)[0] or reservation['credits']-reservation['baseline'] != RUN_MAX:
        return
    base = budget['credits']
    if (os.getenv('FX_COLLECTION_TARGET') != str(target)
            or budget['utc_day'] != utc_day(target) or base > reservation['credits']
            or budget.get('provider_daily_exhausted') or time.time()+370 > target):
        return
    path = root / FILE
    attempts = []
    # Keep 120s for sealing and delivery. A process crash retains the full reservation.
    prior = signal.signal(signal.SIGALRM, _expired)
    pending = path.with_suffix('.partial')
    if path.exists() or path.is_symlink():
        signal.signal(signal.SIGALRM, prior)
        return
    try:
        signal.alarm(max(1, int(target-time.time()-125)))
        with pending.open('xb') as out, requests.Session() as session:
            pending.chmod(0o600)
            session.trust_env = False
            time.sleep(65)
            for symbol in (None, *PAIRS, None):
                if attempts:
                    time.sleep(8.2)
                now = time.time()
                if now+145 >= target or utc_day(now) != budget['utc_day']:
                    break
                route = 'time_series' if symbol else 'api_usage'
                params = dict(symbol=symbol, interval='1h', timezone='UTC', outputsize=5000,
                              start_date='2025-12-21 22:00:00', end_date='2026-02-13 21:59:59') if symbol else {}
                row = dict(time=int(now), route=route, params=params)
                attempts.append(row)
                budget['credits'] += 1
                budget['requests'] += 1
                try:
                    response = session.get('https://api.twelvedata.com/'+route,
                        params=params, headers={'Authorization':'apikey '+key},
                        timeout=(2, 4), allow_redirects=False)
                    row['http'] = response.status_code
                    if response.status_code != 200 or response.headers.get('api-credits-request', '1') != '1':
                        break
                    raw = response.content
                    if len(raw)>1000000 or key.encode() in raw:
                        break
                    data = response.json()
                    if symbol:
                        meta = data['meta']
                        if meta['symbol'] != symbol or meta['interval'] != '1h' or not data['values']:
                            break
                        row['body'] = raw.decode()
                    else:
                        used = data['daily_usage']
                        if type(used) is not int or used < 0:
                            break
                        row['daily_usage'] = used
                        row['plan_limit'] = data['plan_limit']
                        row['daily_limit'] = data['plan_daily_limit']
                        if used > budget['credits']:
                            budget['credits'] = used
                            break
                        if (data['plan_daily_limit'] != 800 or data['plan_limit'] != 8
                                or (len(attempts)==1 and data['current_usage'] not in (0,1)) or used < budget['credits']-2):
                            break
                except Exception:
                    break
            out.write(json.dumps(dict(run=reservation['run_id'], attempts=attempts)).encode())
        pending.rename(path)
    except Exception:
        return
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, prior)
