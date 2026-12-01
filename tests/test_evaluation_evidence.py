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
