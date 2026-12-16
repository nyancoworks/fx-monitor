"""Synthetic boundaries for the first blocking pre-entry check."""
import json
import unittest
from copy import deepcopy

from fx_system import scenario_guard as sg
from fx_system.murphy_profile import HOLD_CONDITIONS, refresh, selected
from fx_system.murphy_report import _delivery_card
from test_murphy_profile import (CLOCK, SOURCE, PAIR_KEYS, inputs, build_murphy_outlook,
                                 build_strategy_report_export, restore_strategy_report_export)


class HoldReason(unittest.TestCase):
    def setUp(self):
        self.audit = dict(key='EURUSD/swing', state={}, bars={})
        self.signal(7200, 7500, stopped=True)

    def signal(self, t, now, *, stopped=False, crossing=True, stop=100, tf='m5'):
        frame = dict(closed_at=t, reaction_low=100, span={}, sb_context={},
                     sb_phase='resume' if crossing else 'trend')
        sg.event(self.audit, tf, frame, 1, False, now, 'stopped' if stopped else 'ready')
        if not stopped:
            return sg.guard(self.audit, 1, stop)

    def test_first_block_before_price_scan(self):
        self.assertEqual(self.signal(7200, 7800), 'invalid')
        self.assertEqual(self.signal(7500, 7800), 'invalid')
        self.audit['bars'][7800] = [7800, 101, 102, 99, 101]
        self.assertEqual(self.signal(7800, 8100, crossing=False), 'hold')
        self.assertEqual(self.audit['hold_reason'], 'reentry_pending')
        self.assertEqual(self.signal(7800, 8100), 'invalid')
        self.assertNotIn('hold_reason', self.audit)
        self.assertEqual(self.audit['state']['1']['audited'], 8100)

    def test_reentry_and_same_time_conflict(self):
        self.assertEqual(self.signal(8100, 8100), 'reentry')
        self.assertEqual(self.signal(8100, 8100, tf='m15'), 'hold')
        self.assertEqual(self.audit['hold_reason'], 'timeframe_conflict')
        self.assertEqual(self.signal(8400, 8400, crossing=False), 'ready')
        self.assertNotIn('hold_reason', self.audit)

    def test_stop_and_path(self):
        self.assertEqual(self.signal(7800, 8100, stop=0), 'hold')
        self.assertEqual(self.audit['hold_reason'], 'invalid_stop')
        self.assertEqual(self.signal(7800, 8100), 'hold')
        self.assertEqual(self.audit['hold_reason'], 'm5_path')
        self.audit['bars'][7800] = [7800, 101, 100, 102, 101]
        self.assertEqual(self.signal(7800, 8100), 'hold')
        self.assertEqual(self.audit['hold_reason'], 'm5_path')

    def test_saved_conditions_and_selection(self):
        pair, quality = inputs()
        out = build_murphy_outlook(dict.fromkeys(PAIR_KEYS, pair),
                                   dict.fromkeys(PAIR_KEYS, quality), evaluated_at=CLOCK)
        rows = out['strategy_assessments']
        expired = {r['pair']+'/'+r['strategy']: {'1': dict(closed=CLOCK-300, id='prior')}
                   for r in rows}
        state = dict(clock=CLOCK-300, expired=expired, generation=1)
        previous = dict(scheduled_outlook=deepcopy(out), expiry_required=True,
                        evaluated_at=CLOCK-300, expiry_v2=state)
        snapshot = dict(scheduled_outlook=out, evaluated_at=CLOCK)
        cache = {'_expiry_v2': sg.digest(state)}
        sg.apply(snapshot, cache, previous, 2, 'a'*40)
        self.assertEqual(len(rows), 32)
        self.assertEqual(len(selected(out)), 6)
        for r in rows:
            self.assertEqual(r['hold_reason'], 'reentry_pending')
            self.assertEqual(r['price_plan']['status'], 'waiting')
            self.assertFalse(r['ready_to_consider'])
        bundle = build_strategy_report_export(json.dumps(snapshot).encode(), SOURCE)
        self.assertEqual(bundle['status'], 'saved', bundle.get('error'))
        restored = restore_strategy_report_export(bundle, SOURCE, bundle['snapshot_git_blob_sha'])
        self.assertEqual(restored['scheduled_outlook']['strategy_assessments'], rows)
        for code, label in HOLD_CONDITIONS.items():
            row = refresh(dict(deepcopy(rows[0]), hold_reason=code))
            self.assertEqual(row['entry_condition'], label)
            self.assertEqual(_delivery_card(row, None, {}, [])['text'].count(label), 1)
        with self.assertRaises(ValueError):
            refresh(dict(deepcopy(rows[0]), hold_reason='unknown'))
