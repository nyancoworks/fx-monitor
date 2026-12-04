import json
import unittest

from fx_system.delivery_evidence import encode_summary, summarize


class DeliveryEvidenceTest(unittest.TestCase):
    def test_keeps_event_counts_and_separates_models(self):
        source = {'evaluated_at': 5}
        report = dict(source=source, snapshot_git_blob_sha='x', status='saved',
                      target_scheduled_for=10)
        shard = dict(schema='murphy_exit_research_v1', source=source, snapshot_blob='x',
                     events=[dict(event='confirmed', id='1', plan={'stop': 1.2}),
                             dict(event='open_valuation', id='1'),
                             dict(event='protection', id='1', stop=1.3),
                             dict(event='exit', id='1', model='baseline')],
                     isolated_exit_research_v1=[dict(event='exit', id='1', rule='shadow')],
                     initial_stop_research_v1=[dict(event='expired_before_entry', id='1')])
        summary = summarize(shard, report)
        self.assertEqual(summary['status'], 'saved')
        self.assertEqual(summary['event_count'], 5)
        rows = summary['events']
        self.assertEqual([row['family'] for row in rows],
                         ['current']*3 + ['exit_research', 'initial_stop_research'])
        self.assertEqual(rows[0]['initial_stop'], 1.2)
        self.assertEqual((rows[1]['model'], rows[1]['stop']), ('candidate', 1.3))
        self.assertEqual(json.loads(encode_summary(summary)), summary)
        self.assertEqual(len(encode_summary(summary).splitlines()), len(rows) + 2)
        self.assertEqual(summarize(dict(shard, snapshot_blob='old'), report)['status'], 'unavailable')
