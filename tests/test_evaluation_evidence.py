import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fx_system.evaluation_evidence import advance, track, write_evidence
from fx_system.monitor_pairs import PAIR_KEYS

CLOCK = 1764583201


def assessment(pair, strategy, ready=False):
    return {'pair': pair, 'strategy': strategy, 'assessment': 'review',
            'direction': 'long', 'grade': 'B', 'method_version': 'example',
            'price_plan': {'status': 'ready' if ready else 'waiting', 'stop': 1.0, 'target': 1.4},
            'ready_to_consider': ready, 'reference_timeframe': 'h1',
            'murphy_inputs': {'m5': {'direction': 'long', 'closed_at': CLOCK-1}}}


class EvaluationEvidenceTest(unittest.TestCase):
    def test_canonical_evidence_restart_and_corruption(self):
        rows = [assessment(p, s) for p in PAIR_KEYS for s in ('swing', 'daytrade')]
        snap = {'scheduled_outlook': {'strategy_assessments': rows},
                'pairs': {p: {} for p in PAIR_KEYS}}
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            paths, stats = write_evidence(root, snap, {'evaluated_at': CLOCK}, 'a')
            self.assertEqual(stats['event_count'], 32)
            self.assertEqual(write_evidence(root, snap, {'evaluated_at': CLOCK}, 'a')[0], [])
            with self.assertRaises(ValueError):
                write_evidence(root, snap, {'evaluated_at': CLOCK}, 'b')
            _, later = write_evidence(root, snap, {'evaluated_at': CLOCK+300}, 'b')
            self.assertEqual(later['event_count'], 0)
            marker = json.loads((root/paths[1]).read_bytes())
            (root/marker['state']['last']).write_text('{}')
            with self.assertRaises(ValueError):
                write_evidence(root, snap, {'evaluated_at': CLOCK+600}, 'c')

    def test_stop_priority_and_no_retroactive_protection(self):
        slots, events = {}, []
        advance(slots, events, assessment('EURUSD', 'daytrade', True), {}, CLOCK)
        state = slots['EURUSD/daytrade']
        stamp = state['cursor']
        state.update(prior_stop=1.0, research_stop=1.19, action_from=stamp+300)
        bars = [{'timestamp': stamp, 'open': 1.2, 'low': 1.1, 'high': 1.3},
                {'timestamp': stamp+300, 'open': 1.2, 'low': .9, 'high': 1.5}]
        seen = []
        track(state, lambda kind, **event: seen.append((kind, event)),
              {'raw': {'m5': bars},
               'provenance': {f"m5:{b['timestamp']}": 'Twelve Data' for b in bars}},
              {}, [], stamp+600)
        exits = [x for kind, x in seen if kind == 'exit']
        self.assertEqual([x['reason'] for x in exits], ['stop_priority']*2)
        self.assertEqual([x['price'] for x in exits], [1, 1.19])
        self.assertTrue(all(x['at'] == stamp+600 for x in exits))


    def test_nonpositive_open_is_expired_before_either_model_enters(self):
        for direction, open_price in (('long', .99), ('long', 1), ('short', 1), ('short', 1.01)):
            with self.subTest(direction=direction, open_price=open_price):
                state = {'direction': direction, 'cursor': (CLOCK+299)//300*300,
                         'stop': 1., 'entry': None}
                stamp = state['cursor']
                bar = {'timestamp': stamp, 'open': open_price, 'high': 1.3,
                       'low': .8, 'close': 1.1}
                seen = []
                track(state, lambda kind, **event: seen.append((kind, event)),
                      {'raw': {'m5': [bar]}, 'provenance': {f'm5:{stamp}': 'Twelve Data'}},
                      {}, [], stamp+300)
                self.assertEqual([kind for kind, _ in seen], ['expired_before_entry'])
                self.assertIsNone(state['entry'])
                self.assertEqual(state['baseline'], 'not_entered')
                self.assertEqual(state['candidate'], 'not_entered')

    def test_open_valuation_and_ambiguous_stop_target_use_same_initial_risk(self):
        slots, events = {}, []
        advance(slots, events, assessment('USDJPY', 'daytrade', True), {}, CLOCK)
        state = slots['USDJPY/daytrade']
        stamp = state['cursor']
        bars = [{'timestamp': stamp, 'open': 1.2, 'low': 1.1, 'high': 1.3, 'close': 1.25},
                {'timestamp': stamp+300, 'open': 1.2, 'low': .95, 'high': 1.45, 'close': 1.3}]
        data = {'raw': {'m5': bars}, 'provenance': {
            f"m5:{b['timestamp']}": 'Twelve Data' for b in bars}}
        seen = []
        emit = lambda kind, **event: seen.append((kind, event))
        track(state, emit, data, {}, [], stamp+300, pip=.01)
        self.assertEqual([kind for kind, _ in seen], ['simulated_entry', 'open_valuation'])
        self.assertAlmostEqual(seen[-1][1]['gross_pips'], 5)
        self.assertAlmostEqual(seen[-1][1]['gross_r'], .25)
        track(state, emit, data, {}, [], stamp+600, pip=.01)
        exits = [event for kind, event in seen if kind == 'exit']
        self.assertEqual(len(exits), 2)
        for event in exits:
            self.assertTrue(event['intrabar_ambiguous'])
            self.assertAlmostEqual(event['gross_pips'], -20)
            self.assertAlmostEqual(event['gross_r'], -1)

    def test_entry_research_filters_independently_and_does_not_mutate_original(self):
        from fx_system.murphy_shadow_entry import candidates

        state = {}
        row = assessment('EURUSD', 'daytrade', True)
        row['murphy_inputs']['h1'] = {'sb_phase': 'correction'}
        compare = dict(candidates(row, state))
        self.assertFalse(compare['new_lower_alignment_v1']['ready_to_consider'])
        self.assertFalse(compare['correction_background_support_v1']['ready_to_consider'])
        self.assertTrue(row['ready_to_consider'])
        empty = {**row, 'ready_to_consider': False, 'murphy_inputs': {}}
        list(candidates(empty, state))
        row['murphy_inputs']['d1'] = {'direction': 'long'}
        compare = dict(candidates(row, state))
        self.assertTrue(compare['new_lower_alignment_v1']['ready_to_consider'])
        self.assertTrue(compare['correction_background_support_v1']['ready_to_consider'])
