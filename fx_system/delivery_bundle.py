"""Prepare the private notification input in the snapshot transaction."""
from collections import Counter
import json
import math
import re

PATH = 'data/delivery-bundle.json'
SCHEMA = 'fx_delivery_bundle_v1'
FIELD_NAMES = ('source', 'snapshot_git_blob_sha', 'target_scheduled_for')
LABELS = {
    'confirmed': '成立', 'simulated_entry': '仮想仕掛け', 'protection': '利益保護',
    'exit': '仮想撤退', 'expired': '失効', 'expired_before_entry': '仕掛け前失効',
    'reentry': '再仕掛け', 'censored': '追跡打ち切り',
    'trend_exit_confirmed': '撤退条件確認', 'shadow_exit_confirmed': '撤退条件確認',
}
GROUPS = ('現行（基準モデル・共通イベント）', '現行との比較', '撤退方式の比較', '初期損切りの比較')
MONITOR_TEXT_BYTES = 4096
SHA = re.compile(r'[0-9a-f]{40}')


def _valid_identity(bundle):
    source, blob = bundle.get('source'), bundle.get('snapshot_git_blob_sha')
    target = bundle.get('target_scheduled_for')
    return (isinstance(source, dict) and source.get('source_repository') == 'nyancoworks/fx-monitor'
            and isinstance(source.get('source_commit'), str) and SHA.fullmatch(source['source_commit'])
            and type(source.get('run_id')) is int and source['run_id'] > 0
            and type(source.get('evaluated_at')) is int and source['evaluated_at'] > 0
            and isinstance(blob, str) and SHA.fullmatch(blob)
            and type(target) is int and target > 0)


def _group(event):
    family, model = event.get('family'), event.get('model')
    if model not in (None, 'baseline', 'candidate'):
        raise ValueError('unknown model')
    if family == 'current':
        return GROUPS[1 if model == 'candidate' else 0]
    return {'exit_research': GROUPS[2], 'initial_stop_research': GROUPS[3]}[family]


def _detail(event, label):
    slot = re.fullmatch(r'([A-Z]{3})([A-Z]{3})/(swing|daytrade)', event['slot'])
    if slot is None:
        raise ValueError('invalid slot')
    first, second, strategy = slot.groups()
    parts = [f'{first}/{second} {"スイング" if strategy == "swing" else "デイトレ"} {label}']
    for key, name, digits in (('initial_stop', '初期撤退', 5), ('stop', '撤退水準', 5),
                              ('gross_pips', '費用前', 2)):
        if key in event:
            value = event[key]
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError('invalid event number')
            display = f'{value:+.{digits}f} pips' if key == 'gross_pips' else f'{value:.{digits}f}'
            parts.append(f'{name} {display}')
    return '｜'.join(parts)


def _monitoring(evidence, report):
    if (evidence.get('schema') != 'fx_delivery_evidence_v1'
            or evidence.get('status') != 'saved'
            or any(evidence.get(key) != report[key] for key in FIELD_NAMES)
            or evidence.get('isolated_pairs', []) != report.get('isolated_pairs', [])):
        raise ValueError('evidence unavailable or mismatched')
    events, count = evidence.get('events'), evidence.get('event_count')
    if not isinstance(events, list) or type(count) is not int or len(events) != count:
        raise ValueError('invalid event count')
    totals = {group: Counter() for group in GROUPS}
    details = []
    for event in events:
        group, label = _group(event), LABELS[event['event']]
        detail = _detail(event, label)
        totals[group][label] += 1
        if group == GROUPS[0]:
            details.append(f'- {detail}')
    lines = [f'**{GROUPS[0]}**']
    lines.append('、'.join(f'{label} {n}件' for label, n in totals[GROUPS[0]].items())
                 or '該当イベントなし')
    if any(totals[group] for group in GROUPS[1:]):
        lines.append('**隔離評価**')
        for group in GROUPS[1:]:
            if totals[group]:
                counts = '、'.join(f'{label} {n}件' for label, n in totals[group].items())
                lines.append(f'- {group}｜{counts}')
    if not count:
        lines.append('対象枠の証跡を全件確認（0件）。')
    # Keep all counts even during a burst. Detailed events remain in the original evidence.
    with_details = lines[:2] + details + lines[2:]
    text = '\n'.join(with_details)
    if len(text.encode('utf-8')) > MONITOR_TEXT_BYTES:
        text = '\n'.join(lines + ['現行の詳細は件数で表示。'])
    return {'status': 'verified', 'event_count': count, 'text': text}


def build_bundle(report, evidence):
    bundle = {key: report.get(key) for key in FIELD_NAMES}
    bundle.update(schema=SCHEMA, status='unavailable', report_text=None,
                  monitoring={'status': 'unavailable', 'event_count': None, 'text': None})
    body = report.get('report_text')
    if (report.get('schema') != 'saved_delivery_report_v1' or report.get('status') != 'saved'
            or not _valid_identity(bundle) or not isinstance(body, str) or not body.strip()
            or len(body.encode('utf-8')) > 16_000):
        return bundle
    try:
        monitoring = _monitoring(evidence, bundle | {'isolated_pairs': report.get('isolated_pairs', [])})
    except (AttributeError, KeyError, ValueError, TypeError, OverflowError):
        if report.get('isolated_pairs'):
            return bundle
    else:
        bundle['monitoring'] = monitoring
    bundle.update(status='saved', report_text=body)
    if report.get('isolated_pairs'):
        bundle['isolated_pairs'] = report['isolated_pairs']
    return bundle


def encode_bundle(bundle):
    return json.dumps(bundle, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n'


def read_for_slot(raw, target):
    """Offline reference for the task's single-file acceptance check."""
    bundle = json.loads(raw)
    if (not isinstance(bundle, dict) or bundle.get('schema') != SCHEMA
            or type(target) is not int or not _valid_identity(bundle)
            or bundle['target_scheduled_for'] != target or bundle.get('status') != 'saved'
            or not isinstance(bundle.get('report_text'), str) or not bundle['report_text'].strip()):
        raise ValueError('bundle unavailable or scheduled slot mismatch')
    monitor = bundle.get('monitoring')
    if not isinstance(monitor, dict) or monitor.get('status') not in ('verified', 'unavailable'):
        raise ValueError('invalid monitoring metadata')
    if monitor['status'] == 'verified':
        if (type(monitor.get('event_count')) is not int or monitor['event_count'] < 0
                or not isinstance(monitor.get('text'), str) or not monitor['text'].strip()):
            raise ValueError('invalid monitoring summary')
    elif bundle.get('isolated_pairs') or monitor.get('event_count') is not None or monitor.get('text') is not None:
        raise ValueError('invalid unavailable monitoring metadata')
    return bundle


def read_with_retry(fetch, target):
    """Reference recovery contract: fetch raises OSError for retryable transport errors."""
    try:
        return read_for_slot(fetch(), target)
    except (OSError, ValueError):
        return read_for_slot(fetch(), target)
