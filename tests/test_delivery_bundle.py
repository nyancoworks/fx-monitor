import copy
import json
import unittest
from unittest.mock import Mock

from fx_system.delivery_bundle import build_bundle, encode_bundle, read_for_slot, read_with_retry


class DeliveryBundleTest(unittest.TestCase):
    def setUp(self):
        identity = {
            'source': {'source_repository': 'nyancoworks/fx-monitor', 'source_commit': 'a' * 40,
                       'run_id': 12, 'evaluated_at': 1_796_691_181},
            'snapshot_git_blob_sha': 'b' * 40, 'target_scheduled_for': 1_796_691_600,
        }
        self.report = dict(identity, schema='saved_delivery_report_v1', status='saved',
                           report_text='# FX監視候補\n\n## スイング TOP3\n\n- 候補')
        self.events = [
            {'family': 'current', 'event': 'exit', 'model': 'baseline',
             'slot': 'USDJPY/swing', 'gross_pips': -3.875},
            {'family': 'current', 'event': 'protection', 'model': 'candidate',
             'slot': 'USDJPY/swing', 'stop': 123.45},
            {'family': 'exit_research', 'event': 'shadow_exit_confirmed', 'slot': 'USDJPY/swing'},
            {'family': 'initial_stop_research', 'event': 'simulated_entry', 'slot': 'USDJPY/swing'},
        ]
        self.evidence = dict(identity, schema='fx_delivery_evidence_v1', status='saved',
                             events=self.events, event_count=len(self.events))

    def test_deterministic_projection_preserves_original_and_separates_events(self):
        original = copy.deepcopy((self.report, self.evidence))
        bundle = build_bundle(self.report, self.evidence)
        raw = encode_bundle(bundle)
        self.assertEqual(read_for_slot(raw, self.report['target_scheduled_for']), bundle)
        self.assertEqual(bundle['report_text'], self.report['report_text'])
        self.assertEqual((self.report, self.evidence), original)
        self.assertEqual(bundle['monitoring']['event_count'], 4)
        body = bundle['monitoring']['text']
        self.assertIn('仮想撤退｜費用前 -3.88 pips', body)
        self.assertIn('利益保護 1件', body)
        self.assertIn('撤退方式の比較｜撤退条件確認 1件', body)
        self.assertIn('初期損切りの比較｜仮想仕掛け 1件', body)

    def test_zero_events_is_verified(self):
        monitor = build_bundle(self.report, dict(self.evidence, events=[], event_count=0))['monitoring']
        self.assertEqual(monitor['status'], 'verified')
        self.assertIn('0件', monitor['text'])

    def test_incomplete_or_wrong_evidence_keeps_normal_body_without_asserting_no_events(self):
        for changes in ({'event_count': 3}, {'source': {}}, {'snapshot_git_blob_sha': 'c' * 40},
                        {'target_scheduled_for': 123}, {'events': [None], 'event_count': 1},
                        {'status': 'unavailable'}, {'schema': 'unexpected'}, {'event_count': True}):
            with self.subTest(changes=changes):
                bundle = build_bundle(self.report, self.evidence | changes)
                self.assertEqual(bundle['status'], 'saved')
                self.assertEqual(bundle['report_text'], self.report['report_text'])
                self.assertEqual(bundle['monitoring'],
                                 {'status': 'unavailable', 'event_count': None, 'text': None})

    def test_partial_delivery_requires_complete_matching_evidence(self):
        report = self.report | {'isolated_pairs': ['USDJPY']}
        self.assertEqual(build_bundle(report, self.evidence)['status'], 'unavailable')
        evidence = self.evidence | {'isolated_pairs': ['USDJPY']}
        self.assertEqual(build_bundle(report, evidence)['status'], 'saved')
        self.assertEqual(build_bundle(report, evidence | {'event_count': 0})['status'], 'unavailable')

    def test_burst_keeps_complete_counts_in_bounded_payload(self):
        events = self.events * 1500
        monitor = build_bundle(self.report, self.evidence | {'events': events,
                               'event_count': len(events)})['monitoring']
        self.assertEqual(monitor['event_count'], 6000)
        self.assertIn('仮想撤退 1500件', monitor['text'])
        self.assertIn('件数で表示', monitor['text'])
        self.assertLess(len(monitor['text'].encode()), 4096)

    def test_consumer_rejects_other_slot_and_bad_payloads(self):
        target = self.report['target_scheduled_for']
        bundle = build_bundle(self.report, self.evidence)
        for raw in ('{', 'null', json.dumps(bundle | {'status': 'unavailable'}),
                    json.dumps(bundle | {'target_scheduled_for': target - 3600}),
                    json.dumps(bundle | {'target_scheduled_for': target + 3600}),
                    json.dumps(bundle | {'monitoring': {'status': 'verified', 'event_count': True}})):
            with self.subTest(raw=raw[:40]), self.assertRaises(ValueError):
                read_for_slot(raw, target)

    def test_retry_recovers_same_slot_and_stops_after_two_reads(self):
        target = self.report['target_scheduled_for']
        bundle = build_bundle(self.report, self.evidence)
        raw = encode_bundle(bundle)
        stale = encode_bundle(bundle | {'target_scheduled_for': target - 3600})
        for failure in (OSError('timeout'), stale, '{'):
            fetch = Mock(side_effect=[failure, raw])
            self.assertEqual(read_with_retry(fetch, target), bundle)
            self.assertEqual(fetch.call_count, 2)
        fetch = Mock(side_effect=[OSError('timeout'), stale])
        with self.assertRaises(ValueError):
            read_with_retry(fetch, target)
        self.assertEqual(fetch.call_count, 2)
        fetch = Mock(return_value=raw)
        read_with_retry(fetch, target)
        self.assertEqual(fetch.call_count, 1)
