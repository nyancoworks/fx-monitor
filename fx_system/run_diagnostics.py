"""Small private diagnostics bound to the exact saved snapshot; no network."""
from collections import Counter
import hashlib
import json
import re

LIMIT = 64 * 1024
PREFIX = 'SNAPSHOT_VALIDATION '


def independent_sb_counts(snapshot):
    """Count each pair/timeframe once across overlapping strategy inputs."""
    counts = Counter()
    seen = set()
    rows = (snapshot.get('scheduled_outlook') or {}).get('strategy_assessments', [])
    for row in rows:
        for tf, frame in row.get('murphy_inputs', {}).items():
            obs = frame.get('sb_observation_v1')
            key = (row.get('pair'), tf)
            if not isinstance(obs, dict) or key in seen:
                continue
            span = obs.get('span_status')
            eligibility = obs.get('eligibility')
            if span in ('available', 'unavailable', 'error', 'invalid') and eligibility in ('available', 'unverified'):
                seen.add(key)
                counts[eligibility + '_span_' + span] += 1
    return dict(counts)


def failure_code(reason):
    normalized = reason.lower()
    for pattern, code in (
        (r'not_ready', 'not_ready'),
        (r'history insufficient', 'history_insufficient'),
        (r'stale', 'stale_or_missing'),
        (r'(?:latest .*missing|missing latest)', 'latest_closed_missing'),
        (r'window has .*gaps', 'recent_gaps'),
        (r'ny incoming source batch rejected', 'ny_input_rejected'),
        (r'(?:archive|ny17|ny d1)', 'ny_archive_or_input'),
        (r'(?:strategy|scenario)', 'strategy_validation'),
    ):
        if re.search(pattern, normalized):
            return code
    return 'other'


def acquisition_event(row):
    safe = {key: row[key] for key in ('http_status', 'rows')
            if type(row.get(key)) is int}
    for key in ('status', 'reason'):
        value = row.get(key)
        if isinstance(value, str) and re.fullmatch(r'[A-Za-z_]{1,48}', value):
            safe[key] = value
    return safe


def build_diagnostics(snapshot_bytes, source, *, validation_log='', returncode=None, env=None):
    snapshot = json.loads(snapshot_bytes)
    if snapshot.get('evaluated_at') != source.get('evaluated_at'):
        raise ValueError('diagnostic snapshot clock mismatch')
    if type(returncode) is not int:
        returncode = None
    secrets = [value for name, value in (env or {}).items()
               if isinstance(value, str) and len(value) >= 6
               and (name.endswith('_TOKEN') or name.endswith('_KEY'))]
    def redact(value):
        for secret in secrets:
            value = value.replace(secret, '[REDACTED]')
        return value
    def bounded(value):
        return redact(str(value))[:512]
    validation = {'outcome': 'success' if returncode == 0 else
                  'failure' if type(returncode) is int else 'unavailable',
                  'returncode': returncode, 'report_status': 'unavailable', 'passed': None,
                  'failures': [], 'failure_count': None}
    reports = [line[len(PREFIX):] for line in validation_log.splitlines() if line.startswith(PREFIX)]
    if len(reports) == 1:
        try:
            report = json.loads(reports[0])
            failures = report['failures']; passed = report['passed']
            if (type(passed) is not bool or not isinstance(failures, list)
                    or any(not isinstance(x, str) for x in failures)
                    or passed != (len(failures) == 0)
                    or type(returncode) is not int or passed != (returncode == 0)):
                raise ValueError('inconsistent validation report')
            isolated = report.get('isolated_pairs', {})
            from .monitor_pairs import PAIR_KEYS
            if (not isinstance(isolated, dict) or not set(isolated) <= set(PAIR_KEYS)
                    or len(isolated) == len(PAIR_KEYS) or (isolated and not passed)
                    or any(not isinstance(reasons, list) or not reasons
                           or any(not isinstance(reason, str) for reason in reasons)
                           for reasons in isolated.values())):
                raise ValueError('invalid isolated pairs')
            if isolated:
                validation['isolated_pairs'] = {pair: [bounded(reason) for reason in reasons]
                                                for pair, reasons in isolated.items()}
            validation.update(report_status='available', passed=passed,
                              failures=[bounded(x) for x in failures[:128]], failure_count=len(failures))
        except (ValueError, KeyError, TypeError):
            validation['report_status'] = 'invalid'
    elif len(reports) > 1:
        validation['report_status'] = 'ambiguous'
    if validation['report_status'] == 'available':
        validation['failure_counts_by_code'] = dict(Counter(map(failure_code, failures)))
        examples = {}
        for reason in failures:
            examples.setdefault(failure_code(reason), bounded(reason)[:180])
        validation['failure_examples_by_code'] = examples
    pairs = {}
    acquisition_summary = {}
    http_counts = Counter()
    allowed = ('attempted', 'status', 'reason', 'request_as_of', 'returned_closed_bars',
               'returned_latest_closed', 'catchup_request_as_of', 'catchup_returned_latest_closed', 'http_status', 'stage')
    from .monitor_pairs import PAIR_KEYS
    for pair in PAIR_KEYS:
        data = snapshot.get('pairs', {}).get(pair, {})
        quality = data.get('decision_quality', {})
        raw = data.get('decision_data', {}).get('raw', {})
        provenance = data.get('decision_data', {}).get('provenance', {})
        inventory = {}
        for tf in ('m5', 'h1'):
            rows = raw.get(tf, [])
            stamps = [b.get('timestamp') for b in rows[-24:]]
            inventory[tf] = {'retained_count': len(rows),
                'latest_timestamp': stamps[-1] if stamps else None,
                'latest_source': provenance.get(tf+':'+str(stamps[-1])) if stamps else None,
                'last_24_source_counts': dict(Counter(provenance.get(tf+':'+str(t), 'unknown') for t in stamps))}
        acquisition = data.get('acquisition', {})
        errors = snapshot.get('quality', {}).get(pair, {}).get('provider_errors', {})
        pairs[pair] = {'decision_ready': quality.get('ready'),
            'intraday_ready': quality.get('intraday_monitoring_ready'),
            'decision_reasons': [bounded(x) for x in quality.get('reasons', [])[:32]],
            'primary_errors': {tf: bounded(errors[tf]) for tf in ('m5','h1') if tf in errors},
            'acquisition': {tf: {k: v if type(v) in (int, bool, type(None)) else bounded(v)
                                for k, v in acquisition.get(tf, {}).items() if k in allowed}
                            for tf in ('m5', 'h1')},
            'sources': inventory,
            'closed_candle_freshness': quality.get('closed_candle_freshness', {})}
        streams = {}
        for tf in ('m5', 'h1'):
            attempt = acquisition.get(tf, {})
            event = acquisition_event(attempt)
            event['stage'] = ('h1_recovery' if tf == 'h1' else 'regular')
            if attempt.get('stage') == 'h1_bootstrap':
                event['stage'] = 'h1_bootstrap'
            for provider, key in (('yahoo', 'yahoo'), ('dukascopy', 'dukascopy'),
                                  ('twelve_data_catchup', 'catchup')):
                if key in attempt:
                    event[provider] = acquisition_event(attempt[key])
                    status = event[provider].get('http_status')
                    if status is not None:
                        http_counts[f'{provider}:{status}'] += 1
            if attempt.get('attempted'):
                status = event.get('http_status')
                if status is None and event.get('status') in ('received', 'received_empty'):
                    status = 200
                http_counts[f'twelve_data:{status if status is not None else "unavailable"}'] += 1
            streams[tf] = event
        freshness = quality.get('closed_candle_freshness', {})
        frames = snapshot.get('quality', {}).get(pair, {}).get('timeframes', {})
        acquisition_summary[pair] = {
            'streams': streams,
            'ny_reason_codes': sorted({failure_code(reason) for reason in quality.get('reasons', [])
                                       if isinstance(reason, str) and reason.startswith('ny17:')}),
            'required_closed': {tf: [freshness.get(tf, {}).get('expected_last_closed'),
                                     freshness.get(tf, {}).get('actual_last'),
                                     frames.get(tf, {}).get('count'), required]
                                for tf, required in (('m5', 24), ('m15', None), ('h1', 35), ('h4', 15), ('d1', 60))}}
        health = data.get('standard_technical_health')
        if isinstance(health, dict):
            pairs[pair]['standard_technicals'] = {
                tf: {k: v for k, v in health.get(tf, {}).items()
                     if k in ('input_count', 'sma200_required', 'slope_required', 'shortfall',
                              'sma200_available', 'slope_available', 'verified', 'sb_available',
                              'fresh', 'span_available', 'span_lag_zone_available', 'macd_available',
                              'rci9_available', 'rci26_available', 'rci52_available',
                              'time_input_count', 'time_available')
                     and type(v) in (int, bool)} for tf in ('w1', 'd1', 'h4', 'm15', 'h1', 'm5') if tf in health}
        if data.get('murphy_profile_version') == 2:
            pairs[pair]['macro_history'] = {
                tf: {k: v for k, v in row.items() if k in (
                    'retained_count', 'archive_candidates', 'target_count', 'input_count', 'prefix_excluded')
                    and type(v) is int}
                for tf, row in data.get('indicator_input_quality', {}).items() if tf in ('d1', 'w1')}
        reuse = data.get('indicator_history', {})
        if reuse:
            pairs[pair]['indicator_history'] = {
                k: bounded(v) if isinstance(v, str) else v for k, v in reuse.items()
                if k in ('status', 'retained_h1', 'input_h1', 'added_h1')
                and type(v) in (str, int)}
    result = {'schema': 'private_run_diagnostics_v1', 'source': dict(source),
        'snapshot_git_blob_sha': hashlib.sha1(b'blob '+str(len(snapshot_bytes)).encode()+b'\0'+snapshot_bytes).hexdigest(),
        'validation': validation, 'pairs': pairs, 'truncated': False,
        'acquisition_summary': acquisition_summary, 'http_counts': dict(http_counts)}
    clocks = snapshot.get('collection_diagnostics', {})
    result['collection_timing'] = {key: value for key, value in clocks.items()
                                   if key in ('rate_wait_seconds', 'deadline_remaining_seconds',
                                              'credit_baseline', 'credit_reserved_total')
                                   and type(value) in (int, float)}
    if type(snapshot.get('refresh_elapsed_seconds')) in (int, float):
        result['collection_timing']['refresh_elapsed_seconds'] = snapshot['refresh_elapsed_seconds']
    transport = snapshot.get('ny17_transport')
    if isinstance(transport, dict):
        capacity = {key: transport[key] for key in (
            'save_active_partition', 'save_partition_limit_bytes', 'save_remaining_partition_bytes',
            'save_total_partition_bytes', 'save_prepared_next_partition', 'save_capacity_warning',
            'save_object_count', 'save_reserved_bytes', 'save_compressed_bytes',
            'save_partition_count', 'restore_restore_elapsed_ms')
            if type(transport.get(key)) in (int, bool)}
        if capacity:
            result['ny17_capacity'] = capacity
    budget = snapshot.get('api_budget')
    if isinstance(budget, dict):
        result['api_budget'] = {key: budget[key] for key in (
            'requests', 'credits', 'daily_limit', 'reserve', 'remaining_safe_requests')
            if type(budget.get(key)) is int}
    def encode(value):
        def scrub(item):
            if isinstance(item, str): return redact(item)
            if isinstance(item, dict): return {redact(k): scrub(v) for k, v in item.items()}
            if isinstance(item, list): return [scrub(v) for v in item]
            return item
        return json.dumps(scrub(value), ensure_ascii=False, sort_keys=True,
                          allow_nan=False).encode('utf-8')+b'\n'
    encoded = encode(result)
    if len(encoded) > LIMIT:
        result['truncated'] = True
        result['pairs'] = {}
        validation['failures'] = validation['failures'][:32]
        encoded = encode(result)
    if len(encoded) > LIMIT:
        raise ValueError('private diagnostic exceeds limit')
    return encoded
