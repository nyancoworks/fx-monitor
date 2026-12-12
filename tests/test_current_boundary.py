"""Synthetic checks for the scheduled judgment and offline observation boundary."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fx_system.evaluation_evidence import write_evidence
from fx_system.monitor_pairs import PAIR_KEYS
from fx_system.saved_economic_calendar import build_outlook_with_saved_calendar
from fx_system.murphy_profile import selected
from test_murphy_profile import CLOCK, inputs


class CurrentBoundary(TestCase):
    def setUp(self):
        pair, quality = inputs()
        self.pairs = dict.fromkeys(PAIR_KEYS, pair)
        self.quality = dict.fromkeys(PAIR_KEYS, quality)

    def test_current_builder_bypasses_legacy_and_research(self):
        with patch('fx_system.scheduled_outlook._one', side_effect=AssertionError), \
             patch('fx_system.murphy_archive.project', side_effect=AssertionError), \
             patch('fx_system.evaluation_evidence.candidates', side_effect=AssertionError):
            out = build_outlook_with_saved_calendar(self.pairs, self.quality, evaluated_at=CLOCK)
        self.assertEqual(len(out['strategy_assessments']), 32)
        self.assertEqual({x['candidate_policy'] for x in out['strategy_assessments']}, {'primary_sb_v1'})

    def test_evidence_does_not_mutate_plan_or_selection(self):
        out = build_outlook_with_saved_calendar(self.pairs, self.quality, evaluated_at=CLOCK)
        original = deepcopy(out)
        snap = {'scheduled_outlook': out, 'pairs': self.pairs}
        with TemporaryDirectory() as tmp:
            write_evidence(Path(tmp).resolve(), snap, {'evaluated_at': CLOCK}, 'a'*40)
        self.assertEqual(out, original)
        self.assertEqual(selected(out), selected(original))
