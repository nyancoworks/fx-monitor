"""Refresh public economic references inside the existing private FX run."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPException
import json
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
import urllib.request

from . import official_economic_sources as sources
from .economic_calendar_collection import _NoRedirect, _json, _persist, _private_path, _read, _write

PATH = Path('data/economic-background/official.json')
SCHEMA = 'saved_official_economic_v1'
LIMIT = 512 * 1024
RETRY_DELAY = 30 * 60
FORBIDDEN_COOLDOWN = 7 * 24 * 60 * 60


class ResponseLimitError(ValueError):
    pass


def _get(url):
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers={'User-Agent': 'FX-Monitor/1.0'})
    started = time.monotonic()
    with opener.open(request, timeout=8) as response:
        if response.status != 200:
            raise ValueError('official response unavailable')
        body = bytearray()
        while time.monotonic() - started < 16:
            chunk = response.read1(min(8192, LIMIT + 1 - len(body)))
            if not chunk:
                return bytes(body)
            body.extend(chunk)
            if len(body) > LIMIT:
                raise ResponseLimitError('official response limit')
    raise TimeoutError('official response deadline')


def load(root):
    try:
        result = json.loads(_read(_private_path(root, PATH), LIMIT))
        if result['schema'] == SCHEMA and isinstance(result['sources'], dict):
            return result['sources']
    except (OSError, ValueError, KeyError, TypeError, RecursionError, RuntimeError):
        pass
    return {}


def _failure(error, stage):
    detail = {'stage': stage, 'reason': 'invalid_response', 'retryable': False}
    if isinstance(error, HTTPError):
        with error:
            detail.update(reason='http', http_status=error.code,
                          retryable=(error.code in (408, 500, 502, 503, 504)
                                     and not (error.headers and error.headers.get('Retry-After'))))
    elif isinstance(error, ResponseLimitError):
        detail['reason'] = 'response_limit'
    elif isinstance(error, TimeoutError) or (
        isinstance(error, URLError) and isinstance(error.reason, TimeoutError)
    ):
        detail.update(reason='timeout', retryable=True)
    elif isinstance(error, (URLError, OSError, HTTPException)):
        detail.update(reason='transport', retryable=True)
    return detail


def _attempt_due(prior, day, now):
    failure = prior.get('failure', {})
    attempted = prior.get('attempted_at_utc')
    if (prior.get('status') == 'unavailable' and failure.get('reason') == 'http'
            and failure.get('http_status') == 403 and type(attempted) is int
            and now - attempted < FORBIDDEN_COOLDOWN):
        return False
    if prior.get('attempt_day') != day:
        return True
    if prior.get('status') != 'unavailable' or prior.get('attempt_count', 1) >= 2:
        return False
    # Older production records did not retain an error type or attempt clock.
    if 'failure' not in prior:
        return True
    return (prior['failure']['retryable'] is True
            and now - prior['attempted_at_utc'] >= RETRY_DELAY)


def prepare(root, *, clock=time.time, fetch=_get, persist=_persist):
    path = _private_path(root, PATH)
    previous = load(root)
    now = int(clock())
    today = datetime.fromtimestamp(now, timezone.utc).date()
    day = today.isoformat()
    registry = {'rates': (sources.BIS, lambda raw: sources.rates(raw, today))}
    for currency, template in sources.POLICY.items():
        url = template.format(year=today.year)
        registry['policy:' + currency] = (url, lambda raw, c=currency, u=url: sources.decision(raw, c, u, today))
    for name, (_, url) in sources.CALENDARS.items():
        registry['calendar:' + name] = (url, None)

    def update(item):
        name, (url, parse) = item
        prior = previous.get(name, {})
        attempt_count = prior.get('attempt_count', 1) + 1 if prior.get('attempt_day') == day else 1
        stage = 'primary'

        def parse_calendar(raw):
            def follow(link):
                nonlocal stage
                stage = 'linked'
                return fetch(link)

            return sources.calendar(raw, name.removeprefix('calendar:'), today, follow)

        parse = parse if parse is not None else parse_calendar
        try:
            try:
                data = parse(fetch(url))
            except Exception:
                if name != 'policy:EUR' or today.month != 1:
                    raise
                # An official, year-specific index can be empty in January.
                url = sources.POLICY['EUR'].format(year=today.year - 1)
                stage = 'previous_year'
                data = sources.decision(fetch(url), 'EUR', url, today)
            if name.startswith('policy:') and prior.get('data', {}).get('date', '') > data['date']:
                raise ValueError('older official decision')
            if name == 'rates' and any(
                currency in prior.get('data', {}) and max(series) < max(prior['data'][currency])
                for currency, series in data.items()
            ):
                raise ValueError('older BIS observations')
            # A successful partial BIS response cannot remove prior currencies.
            if name == 'rates':
                checked = int(clock())
                by_currency = {**prior.get('by_currency', {}), **{c: checked for c in data}}
                return name, {'status': 'saved', 'attempt_day': day, 'observed_at_utc': checked,
                              'url': url, 'data': {**prior.get('data', {}), **data},
                              'by_currency': by_currency, 'received': sorted(data)}
            return name, {'status': 'saved', 'attempt_day': day, 'observed_at_utc': int(clock()),
                          'url': url, 'data': data}
        except Exception as error:
            # Keep only fixed diagnostic metadata. Saved values and their
            # success clocks survive a failed fetch or parse.
            return name, {**prior, 'status': 'unavailable', 'attempt_day': day,
                          'attempt_count': attempt_count, 'attempted_at_utc': int(clock()),
                          'failure': _failure(error, stage),
                          'url': prior.get('url', url)}

    due = [item for item in registry.items() if _attempt_due(previous.get(item[0], {}), day, now)]
    if not due:
        return
    with ThreadPoolExecutor(max_workers=6) as pool:
        saved = {**previous, **dict(pool.map(update, due))}
    payload = _json({'schema': SCHEMA, 'sources': saved})
    if len(payload) > LIMIT:
        raise ValueError('official reference too large')
    _write(path, payload)
    persist(Path(root).resolve(), [path])


def for_pair(saved, pair, clock):
    currencies = (pair[:3], pair[3:])
    today = datetime.fromtimestamp(clock, timezone.utc).date()
    day = today.isoformat()

    def valid(row):
        stamp = row.get('observed_at_utc')
        return type(stamp) is int and 0 < stamp <= clock

    def status(row):
        if row.get('attempt_day') != day:
            return 'unverified'
        return row.get('status', 'unverified')

    rates = saved.get('rates', {})
    observations = {}
    result = {'rates': {}, 'policy': {}, 'calendars': {}, 'evaluated_at': clock}
    for _, (currency, bank, instrument) in sources.AREAS.items():
        if currency not in currencies:
            continue
        tick = rates.get('by_currency', {}).get(currency)
        series = rates.get('data', {}).get(currency, {})
        state = status(rates)
        if state == 'saved' and currency not in rates.get('received', []):
            state = 'unavailable'
        rate = {'status': state, 'bank': bank, 'instrument': instrument, 'url': sources.BIS}
        if type(tick) is int and 0 < tick <= clock and series:
            when = max(series)
            rate.update(date=when, value=series[when], observed_at_utc=tick,
                        observation_age_days=(today - datetime.fromisoformat(when).date()).days)
            if state == 'saved':
                observations[currency] = series
        result['rates'][currency] = rate
        row = saved.get('policy:' + currency, {})
        policy = {'status': status(row), 'bank': bank}
        if valid(row):
            policy.update(row['data'], observed_at_utc=row['observed_at_utc'])
        result['policy'][currency] = policy
    difference = sources.comparable_difference(*currencies, observations, today)
    if difference:
        result['difference'] = {'date': difference[0], 'points': str(difference[1])}
    for name, (currency, url) in sources.CALENDARS.items():
        if currency in currencies:
            row = saved.get('calendar:' + name, {})
            entry = {'currency': currency, 'url': url, 'status': status(row), 'events': []}
            if valid(row):
                entry.update(events=row['data'], observed_at_utc=row['observed_at_utc'])
            result['calendars'][name] = entry
    return result
