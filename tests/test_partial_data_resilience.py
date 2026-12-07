"""Regression tests for availability failures and isolated research state."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fx_system.catchup import needs_m5_catchup, retry_window_open
from fx_system.delivery_evidence import summarize
from fx_system.evaluation_evidence import write_evidence
from fx_system.monitor_pairs import PAIR_KEYS
from fx_system.private_runtime import PrivateGitError, push_snapshot
from fx_system.murphy_profile import selected
from fx_system.scheduled_outlook import build_murphy_outlook
from fx_system.task_report import build_delivery_report
from fx_system.validate_snapshot import validate
from test_evaluation_evidence import assessment
from test_murphy_profile import CLOCK, inputs


class PartialDataResilienceTest(unittest.TestCase):
    def test_same_boundary_gap_retries_only_when_required_and_time_is_available(self):
        first_request = 391
        self.assertFalse(needs_m5_catchup(first_request, 420, {}))
        self.assertTrue(needs_m5_catchup(first_request, 420, {}, missing_recent=[0]))
        self.assertFalse(needs_m5_catchup(None, 420, {}, missing_recent=[0]))
        self.assertTrue(needs_m5_catchup(first_request, 620, {}))
        self.assertFalse(needs_m5_catchup(first_request, 620, {'m5:300': 'Twelve Data'}))
        self.assertTrue(retry_window_open(50, 91, 20))
        self.assertFalse(retry_window_open(50, 90, 20))
        self.assertFalse(retry_window_open(71, 91, 0))

    @classmethod
    def setUpClass(cls):
        pair, quality = inputs()
        pairs = {p: deepcopy(pair) for p in PAIR_KEYS}
        quality = {p: deepcopy(quality) for p in PAIR_KEYS}
        for name, data in pairs.items():
            raw_h1 = data['standard_technical_frames']['h1']['bars']
            data['decision_data'] = {'raw': {'h1': raw_h1},
                                     'provenance': {f"h1:{b['timestamp']}": 'Twelve Data' for b in raw_h1}}
            data['m5'] = {'candles': [{'timestamp': CLOCK - 300*i} for i in range(12, 0, -1)]}
            data['h1'] = {'candles': [{'timestamp': CLOCK-3600}]}
            data['name'] = name
            quality[name]['ok'] = True
        cls.control = build_murphy_outlook(pairs, quality, evaluated_at=CLOCK)
        pairs['AUDNZD']['decision_quality'] = {'m5_publication': {'missing_timestamps': [CLOCK-600]}}
        pairs['AUDNZD']['m5']['candles'].pop(-2)
        quality['AUDNZD']['ok'] = False
        cls.snapshot = {'pairs': pairs, 'quality': quality, 'evaluated_at': CLOCK,
                        'generated_at': CLOCK, 'ny17_transport': {'restore_ok': True, 'save_ok': True},
                        'scheduled_outlook': build_murphy_outlook(pairs, quality, evaluated_at=CLOCK)}

    def test_pair_gap_keeps_32_assessments_and_verified_h1_strength(self):
        outlook = self.snapshot['scheduled_outlook']
        baseline = {(r['pair'], r['strategy']): r for r in self.control['strategy_assessments']}
        for row in outlook['strategy_assessments']:
            if row['pair'] == 'AUDNZD':
                self.assertEqual(row['assessment'], 'evaluation_pending')
                self.assertIsNone(row['price_plan']['entry'])
            else:
                self.assertEqual(row, baseline[row['pair'], row['strategy']])
        self.assertEqual(len(outlook['strategy_assessments']), 32)
        self.assertEqual(outlook['assessment_counts']['evaluation_pending'], 2)
        self.assertNotIn('AUDNZD', {row['pair'] for row in selected(outlook)})
        self.assertTrue(any('AUDNZD' in r['currency_strength_context']['contributing_pairs']
                            for r in outlook['strategy_assessments'] if r['pair'] != 'AUDNZD'))

    def test_damage_and_archive_failure_are_not_pair_isolation(self):
        def observed(data, *args, **kwargs):
            reasons = ['m5: recent 12-bar window has 1 gaps'] if data['name'] == 'AUDNZD' else []
            return {}, {'reasons': reasons, 'exclusions': {}}

        with patch('fx_system.validate_snapshot.evaluate_pair', side_effect=observed):
            isolated = {}
            self.assertEqual(validate(self.snapshot, CLOCK, isolated_pairs=isolated), [])
            self.assertEqual(list(isolated), ['AUDNZD'])
            broken = deepcopy(self.snapshot)
            broken['pairs']['AUDNZD']['m5']['candles'].append({'timestamp': 'bad'})
            self.assertTrue(validate(broken, CLOCK, isolated_pairs={}))
            broken = deepcopy(self.snapshot)
            broken['ny17_transport']['save_ok'] = False
            self.assertTrue(validate(broken, CLOCK, isolated_pairs={}))

    def test_delivery_refuses_bad_binding_evidence_and_deadline(self):
        report = dict(status='saved', source={'run_id': 1}, snapshot_git_blob_sha='a',
                      target_scheduled_for=CLOCK+300, report_text='partial', isolated_pairs=['AUDNZD'])
        diagnostic = dict(source=report['source'], snapshot_git_blob_sha='a',
                          validation={'passed': True, 'isolated_pairs': {'AUDNZD': ['missing']}},
                          pairs=dict.fromkeys(PAIR_KEYS), evaluation_evidence={'status': 'saved'})
        saved = build_delivery_report(report, diagnostic, now=CLOCK)
        self.assertEqual(saved['status'], 'saved')
        self.assertEqual(build_delivery_report(report, diagnostic, now=CLOCK+300)['status'], 'unavailable')
        for bad in (dict(diagnostic, snapshot_git_blob_sha='b'),
                    dict(diagnostic, evaluation_evidence={'status': 'unavailable'}),
                    dict(diagnostic, validation={'passed': False})):
            self.assertEqual(build_delivery_report(report, bad, now=CLOCK)['status'], 'unavailable')
        shard = dict(schema='murphy_exit_research_v1', source=report['source'], snapshot_blob='a',
                     isolated_pairs=['AUDNZD'], events=[])
        self.assertEqual(summarize(shard, saved)['isolated_pairs'], ['AUDNZD'])
        self.assertEqual(summarize(dict(shard, isolated_pairs=[]), saved)['status'], 'unavailable')

    def test_partial_push_uses_remaining_time_and_skips_expired_slot(self):
        with patch('fx_system.private_runtime.git', return_value='sha') as git:
            with patch('fx_system.private_runtime.time.time', return_value=20):
                push_snapshot(Path('.'), deadline=25)
                self.assertEqual(git.call_args.kwargs, {'timeout': 5})
                with self.assertRaises(PrivateGitError):
                    push_snapshot(Path('.'), deadline=20)
                self.assertEqual([call.args[1] for call in git.call_args_list].count('push'), 1)

    def test_isolation_pauses_identity_and_resume_is_idempotent(self):
        rows = [assessment(p, s, ready=(p, s) == ('AUDNZD', 'daytrade'))
                for p in PAIR_KEYS for s in ('swing', 'daytrade')]
        snapshot = {'scheduled_outlook': {'strategy_assessments': rows},
                    'pairs': {p: {} for p in PAIR_KEYS}}
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            paths, _ = write_evidence(root, snapshot, {'evaluated_at': CLOCK}, 'a')
            state_path = root/paths[1]
            state = json.loads(state_path.read_bytes())['state']
            original = state['slots']['AUDNZD/daytrade']
            later = CLOCK+300
            paths, _ = write_evidence(root, snapshot, {'evaluated_at': later}, 'b',
                                      isolated_pairs=['AUDNZD'])
            paused = json.loads(state_path.read_bytes())['state']
            self.assertEqual(paused['slots']['AUDNZD/daytrade'], original)
            self.assertEqual(paused['isolated_pair_clocks'], {'AUDNZD': CLOCK})
            self.assertFalse(any(e['slot'].startswith('AUDNZD/')
                                 for e in json.loads((root/paths[0]).read_bytes())['events']))
            stamp = original['cursor']
            snapshot['pairs']['AUDNZD']['decision_data'] = {
                'raw': {'m5': [{'timestamp': stamp, 'open': 1.2, 'high': 1.3,
                                'low': 1.1, 'close': 1.2}]},
                'provenance': {f'm5:{stamp}': 'Twelve Data'},
                'm5_observations': {str(stamp): {'received_at': later+300,
                                                   'kind': 'gap_recovery'}}}
            paths, _ = write_evidence(root, snapshot, {'evaluated_at': later+300}, 'c')
            resumed = json.loads(state_path.read_bytes())['state']
            self.assertEqual(resumed['slots']['AUDNZD/daytrade']['id'], original['id'])
            resumed_events = json.loads((root/paths[0]).read_bytes())['events']
            entries = [event for event in resumed_events if event['event'] == 'simulated_entry']
            self.assertEqual([event['id'] for event in entries], [original['id']])
            self.assertFalse(entries[0]['price_evidence']['prior_analysis_eligible_bar'])
            self.assertNotIn('isolated_pair_clocks', resumed)
            self.assertEqual(write_evidence(root, snapshot, {'evaluated_at': later+300}, 'c')[0], [])
