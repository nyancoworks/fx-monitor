"""Compact notification projection of private evaluation evidence."""
import json

IMPORTANT = frozenset({
    'confirmed', 'simulated_entry', 'protection', 'exit', 'expired',
    'expired_before_entry', 'reentry', 'censored', 'trend_exit_confirmed',
    'shadow_exit_confirmed',
})
FIELDS = ('event', 'slot', 'id', 'model', 'rule', 'at', 'observed_at',
          'action_from', 'price', 'stop', 'gross_pips', 'reason')


def summarize(shard, delivery):
    source = delivery.get('source')
    blob = delivery.get('snapshot_git_blob_sha')
    result = dict(schema='fx_delivery_evidence_v1', source=source, snapshot_git_blob_sha=blob,
                  target_scheduled_for=delivery.get('target_scheduled_for'),
                  status='unavailable', event_count=0, events=[])
    if (delivery.get('status') != 'saved' or not isinstance(shard, dict)
            or shard.get('schema') != 'murphy_exit_research_v1'
            or shard.get('source') != source or shard.get('snapshot_blob') != blob
            or shard.get('isolated_pairs', []) != delivery.get('isolated_pairs', [])):
        return result
    for series, family in (('events', 'current'), ('isolated_exit_research_v1', 'exit_research'),
                           ('initial_stop_research_v1', 'initial_stop_research')):
        for event in shard.get(series, []):
            if event['event'] not in IMPORTANT:
                continue
            row = {key: event[key] for key in FIELDS if key in event}
            row['family'] = family
            kind = event['event']
            if kind in ('protection', 'trend_exit_confirmed') and 'model' not in row:
                row['model'] = 'candidate'
            if kind in ('confirmed', 'reentry') and event.get('plan', {}).get('stop') is not None:
                row['initial_stop'] = event['plan']['stop']
            result['events'].append(row)
    if delivery.get('isolated_pairs'):
        result['isolated_pairs'] = delivery['isolated_pairs']
    result.update(status='saved', event_count=len(result['events']))
    return result


def encode_summary(summary):
    """Keep each event on its own line for bounded connector reads."""
    def encode(value):
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))

    header = encode({key: value for key, value in summary.items() if key != 'events'})
    return header[:-1] + ',"events":[\n' + ',\n'.join(map(encode, summary['events'])) + '\n]}\n'
