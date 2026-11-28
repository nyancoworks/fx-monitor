"""One-time private backfill. No market requests until the full plan fits."""
import argparse
from collections import defaultdict
import datetime as dt
import json
import os
import time

from .ny17_storage.sidecar import PartitionedSidecar
from diagnostics.issue43_ny_shadow import build_shadow, close_utc, latest_closed_date
from .core import ny17_frames
from .indicator_calendar import ny17_sequence_valid
from .ny_history_segments import WEEKDAY_WINDOW, encode_segment, joined_hours, read_manifest, read_segment
from .ny_observed_policy import supported_source, verify_originals
from .private_runtime import CODE_REPOSITORY, git, private_root, push_snapshot, verify_ready

HOUR = 3600
API = 'https://api.twelvedata.com'
BATCH = 5000


class BackfillResponseError(ValueError):
    pass


def response_data(response):
    try:
        payload = response.json()
    except ValueError:
        raise BackfillResponseError('response_not_json') from None
    if not isinstance(payload, dict):
        raise BackfillResponseError('response_not_object')
    code = payload.get('code')
    if response.status_code == 429 or code == 429:
        raise BackfillResponseError('provider_quota')
    if payload.get('status') == 'error' or response.status_code >= 400:
        message = str(payload.get('message', '')).casefold()
        if (response.status_code in (200, 400, 404) and code in (400, 404)
                and any(phrase in message for phrase in (
                    'no data is available on the specified dates',
                    'no data available for the specified date range',
                    'no data found for the specified date range'))):
            return None
        raise BackfillResponseError('provider_http_or_api_error')
    return payload


def missing_ranges(archived, clock):
    day = latest_closed_date(clock)
    missing = []
    remaining = WEEKDAY_WINDOW
    while remaining:
        if day.weekday() < 5:
            end = int(close_utc(day).timestamp())
            missing.extend(t for t in range(end - 24 * HOUR, end, HOUR) if str(t) not in archived)
            remaining -= 1
        day -= dt.timedelta(days=1)
    ranges = []
    for stamp in sorted(missing):
        # A short range may span a weekend. Retained observations split ranges.
        if (ranges and stamp - ranges[-1][1] <= 72 * HOUR
                and stamp - ranges[-1][0] < BATCH * HOUR
                and not any(str(t) in archived for t in range(ranges[-1][1]+HOUR, stamp, HOUR))):
            ranges[-1][1] = stamp
        else:
            ranges.append([stamp, stamp])
    return ranges


def request_rows(session, key, pair, first, last):
    format_utc = lambda stamp: dt.datetime.fromtimestamp(stamp, dt.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    symbol = pair[:3] + '/' + pair[3:]
    response = session.get(API + '/time_series', headers={'Authorization': 'apikey ' + key},
                           params={'symbol': symbol, 'interval': '1h', 'timezone': 'UTC',
                                   'start_date': format_utc(first), 'end_date': format_utc(last + HOUR - 1),
                                   'outputsize': BATCH}, timeout=(5, 15))
    payload = response_data(response)
    if payload is None:
        return {}
    meta = payload.get('meta')
    if not isinstance(meta, dict):
        raise BackfillResponseError('missing_series_metadata')
    if (payload.get('status') != 'ok' or meta.get('symbol') != symbol
            or meta.get('interval') != '1h' or meta.get('exchange_timezone', 'UTC') != 'UTC'
            or int(response.headers.get('api-credits-request', '1')) != 1):
        raise BackfillResponseError('series_contract_mismatch')
    rows = {}
    for item in payload['values']:
        stamp = int(dt.datetime.strptime(item['datetime'], '%Y-%m-%d %H:%M:%S')
                    .replace(tzinfo=dt.timezone.utc).timestamp())
        if not first <= stamp <= last or stamp in rows:
            raise BackfillResponseError('series_timestamp_outside_request_or_duplicate')
        rows[stamp] = {'timestamp': stamp, **{field: float(item[field])
                       for field in ('open', 'high', 'low', 'close')}}
    return rows


def macro_counts(rows, clock):
    study = build_shadow(rows, clock, minimum=WEEKDAY_WINDOW)
    frames = ny17_frames(study, int(clock.timestamp()))
    counts = {}
    for tf, candles in frames.items():
        index = max(0, len(candles) - 1)
        while index > 0 and ny17_sequence_valid(candles[index-1:index+1], tf):
            index -= 1
        counts[tf] = {'complete': len(candles), 'latest_contiguous': len(candles) - index}
    return counts


def blocking_ranges(existing, clock):
    """Only the first missing session that breaks the live D1 or W1 suffix."""
    day = latest_closed_date(clock)
    sessions = 0
    while sessions < WEEKDAY_WINDOW:
        if day.weekday() < 5:
            sessions += 1
            end = int(close_utc(day).timestamp())
            ranges = []
            for stamp in range(end - 24 * HOUR, end, HOUR):
                if str(stamp) not in existing:
                    if ranges and ranges[-1][1] + HOUR == stamp:
                        ranges[-1][1] = stamp
                    else:
                        ranges.append([stamp, stamp])
            if ranges:
                return day.isoformat(), ranges
        day -= dt.timedelta(days=1)
    return None, []


def run(root, key, *, repair=False):
    import requests
    from .main import DAILY_LIMIT, DAILY_RESERVE

    directory = root / 'ny17-history'
    if directory.is_symlink():
        raise ValueError('unsafe history directory')
    manifest_path = directory / 'manifest.json'
    manifest = read_manifest(directory)
    if (repair and (not manifest or 'gap_repair' in manifest)) or (not repair and manifest):
        raise ValueError('invalid history operation for existing manifest')
    sidecar = PartitionedSidecar(root / '.private-ny17')
    pairs = sidecar.load()['pairs']
    originals = verify_originals(root / 'evidence' / 'issue43-h1-originals')
    clock = dt.datetime.now(dt.timezone.utc)
    plan, gaps, joined = [], {}, {}
    for pair in sorted(pairs):
        archive = sidecar.load_pair(pair)
        existing = archive['archive']['pairs'][pair]
        if not supported_source(archive, pair, originals) or pair in archive['blocked_pairs']:
            raise ValueError('unverified retained history')
        if repair:
            existing = joined_hours(directory, pair, existing, manifest, int(clock.timestamp()))
            day, ranges = blocking_ranges(existing, clock)
            gaps[pair] = {'ny_session': day, 'missing_h1': sum((end-start)//HOUR+1 for start, end in ranges)}
        else:
            ranges = missing_ranges(existing, clock)
        joined[pair] = existing
        plan.extend((pair, start, end) for start, end in ranges)
    if not plan or len(plan) > 250 or len(pairs) != 16:
        raise ValueError('history acquisition outside one-time request limit')
    with requests.Session() as session:
        response = session.get(API + '/api_usage', headers={'Authorization': 'apikey ' + key},
                               timeout=(5, 15))
        response.raise_for_status()
        usage = response.json()
        daily = usage['plan_daily_limit']
        if (type(daily) is not int or type(usage['daily_usage']) is not int
                or type(usage['plan_limit']) is not int or not 1 <= usage['plan_limit'] <= 1000
                or usage['daily_usage'] + len(plan) > min(daily, DAILY_LIMIT) - DAILY_RESERVE):
            raise ValueError('insufficient verified credit budget')
        interval = max(10, 65 / usage['plan_limit'])
        batches = defaultdict(dict)
        print(f'FX NY17 credit preflight passed; planned market requests={len(plan)}', flush=True)
        for index, (pair, start, end) in enumerate(plan, 1):
            time.sleep(interval)
            try:
                rows = request_rows(session, key, pair, start, end)
            except BackfillResponseError as error:
                print(f'FX NY17 market request {index} stopped: {error}', flush=True)
                raise
            except requests.RequestException:
                print(f'FX NY17 market request {index} stopped: transport_error', flush=True)
                raise
            except (ValueError, KeyError, TypeError, OverflowError):
                print(f'FX NY17 market request {index} stopped: invalid_series_row', flush=True)
                raise
            for stamp, row in rows.items():
                if str(stamp) not in joined[pair]:
                    if stamp in batches[pair]:
                        raise ValueError('overlapping acquisition results')
                    batches[pair][stamp] = row
    received_at = int(time.time())
    entries = {}
    blobs = {}
    for pair, bars in batches.items():
        years = defaultdict(list)
        for stamp, row in sorted(bars.items()):
            years[dt.datetime.fromtimestamp(stamp, dt.timezone.utc).year].append(row)
        entries[pair] = []
        for year, rows in sorted(years.items()):
            item, blob = encode_segment(pair, year, received_at, rows)
            entries[pair].append(item)
            blobs[f"{pair}-{year}-{item['sha256']}.json.gz"] = blob
    retained_size = sum(path.stat().st_size for path in directory.glob('*.json.gz')) if repair else 0
    if (not blobs and not repair) or retained_size + sum(map(len, blobs.values())) > 16 * 1024 * 1024:
        raise ValueError('backfill capacity or availability unverified')
    directory.mkdir(mode=0o700, exist_ok=repair)
    for name, blob in blobs.items():
        (directory / name).write_bytes(blob)
    for pair, items in entries.items():
        for item in items:
            read_segment(directory, pair, item, received_at)
    report = {}
    for pair, existing in joined.items():
        new = batches.get(pair, {})
        merged = {**existing, **{str(stamp): row for stamp, row in new.items()}}
        report[pair] = {'before': macro_counts(existing.values(), clock),
                        'after': macro_counts(merged.values(), clock)}
        if repair:
            next_day, next_ranges = blocking_ranges(merged, clock)
            gaps[pair]['remaining_ny_session'] = next_day
            gaps[pair]['remaining_missing_h1'] = sum(
                (end-start)//HOUR+1 for start, end in next_ranges)
    results = {'coverage': report, 'requests': len(plan)+1,
               'received_counts': {pair: len(batches.get(pair, {})) for pair in joined}}
    if repair:
        for pair, items in entries.items():
            manifest['pairs'].setdefault(pair, []).extend(items)
        manifest['gap_repair'] = {**results, 'blocking_sessions': gaps}
    else:
        manifest = {'schema': 1, 'pairs': entries, **results}
    if any(len(items) > 16 for items in manifest['pairs'].values()):
        raise ValueError('history segment inventory would exceed reader limit')
    packed_manifest = json.dumps(manifest, sort_keys=True)
    if len(packed_manifest.encode()) > 65536:
        raise ValueError('manifest would exceed reader limit')
    manifest_path.write_text(packed_manifest)
    git(root, 'add', '--', 'ny17-history')
    git(root, '-c', 'user.name=github-actions[bot]', '-c',
        'user.email=41898286+github-actions[bot]@users.noreply.github.com',
        'commit', '-m', 'Save NY17 history gap verification' if repair else 'Save verified initial NY17 history segments')
    push_snapshot(root)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--state', required=True)
    parser.add_argument('--repair', action='store_true')
    args = parser.parse_args()
    try:
        if (os.getenv('GITHUB_REPOSITORY') != CODE_REPOSITORY
                or os.getenv('GITHUB_REF') != 'refs/heads/main'
                or os.getenv('GITHUB_EVENT_NAME') != 'workflow_dispatch'):
            raise ValueError('trusted manual dispatch required')
        root = private_root(args.state)
        verify_ready(root)
        run(root, os.environ['TWELVE_DATA_API_KEY'], repair=args.repair)
    except Exception as error:
        print(f'FX NY17 initial backfill failed ({type(error).__name__})')
        return 1
    print('FX NY17 initial backfill saved')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
