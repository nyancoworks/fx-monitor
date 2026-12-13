"""Bind one committed credit reservation to one complete cache generation."""
from datetime import date
import hashlib
import json
import os
import tempfile
from .daily_credit import utc_day, RUN_MAX, SAFE


def checksum(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path, ledger, now):
    if path.is_symlink():
        raise ValueError('unsafe cache')
    raw = path.read_bytes()
    cache = json.loads(raw)
    if not isinstance(cache, dict):
        raise ValueError('invalid cache')
    budget = cache.get('_api_budget')
    if ledger is not None:
        if not isinstance(budget, dict) or not ledger.get('reservation_id'):
            raise ValueError('missing budget or reservation')
        day = ledger['utc_day']
        for value in (day, budget['utc_day']):
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError('invalid accounting day')
        if (day < budget['utc_day'] or day > utc_day(now) or budget['utc_day'] > utc_day(now)
                or any(type(x) is not int or x < 0 for x in
                       (ledger['credits'], ledger['run_id'], budget['credits'], budget['requests']))):
            raise ValueError('invalid accounting')
        if (budget['credits'] < budget['requests']
                or ledger['credits'] < ledger.get('baseline', 0)
                or (day == budget['utc_day'] and ledger['credits'] < budget['credits'])):
            raise ValueError('inconsistent credit history')
        if 'cache_sha256' in ledger and ledger['cache_sha256'] != checksum(raw):
            raise ValueError('cache changed since reservation or settlement')
    return cache, checksum(raw)


def reopen(path, ledger, now):
    cache, actual = read(path, ledger, now)
    base = ledger['baseline']
    if (ledger.get('settled') is not None or actual != ledger['cache_sha256'] or ledger['utc_day'] != utc_day(now)
            or type(base) is not int or base < 0
            or ledger['credits'] != max(base, min(SAFE, base + RUN_MAX))):
        raise ValueError('stale reservation')
    return cache


def replace(path, obj):
    if path.is_symlink():
        raise ValueError('unsafe output')
    raw = json.dumps(obj, separators=(',', ':'), allow_nan=False).encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            if f.write(raw) != len(raw):
                raise OSError('short write')
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(f.name, path)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)
    return checksum(raw)


def verify_pair(snapshot, raw, ledger):
    cache = json.loads(raw)
    if not isinstance(cache, dict) or not isinstance(cache.get('_api_budget'), dict):
        raise ValueError('missing settlement budget')
    b = cache['_api_budget']
    if (ledger.get('settled') is not None or type(b['credits']) is not int
            or type(b['requests']) is not int or not 0 <= b['requests'] <= b['credits']
            or b['utc_day'] != ledger['utc_day'] or b['credits'] < ledger['baseline']
            or snapshot.get('reserved_cache') != [ledger['reservation_id'], checksum(raw)]
            or any(cache['_api_budget'][k] != snapshot['api_budget'][k]
                   for k in ('utc_day', 'credits', 'requests'))):
        raise ValueError('partial reserved save')
