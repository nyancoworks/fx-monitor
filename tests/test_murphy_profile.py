"""Synthetic regression fixtures for the saved Issue #124 reporting path."""
from copy import deepcopy
import json
import unittest

from fx_system.monitor_pairs import PAIR_KEYS
from fx_system.murphy_report import _card, _delivery_card
from fx_system.murphy_profile import TIMEFRAMES, assess, capture, refresh, selected
from fx_system.saved_economic_calendar import build_outlook_with_saved_calendar
from fx_system.scheduled_outlook import build_murphy_outlook
from fx_system.standard_technicals import SECONDS, prepare
from fx_system.strategy_report_export import build_strategy_report_export, restore_strategy_report_export
from fx_system.task_report import build_delivery_report, build_task_report
from fx_system.validate_strategy_snapshot import validate_strategy_snapshot

CLOCK = 1_795_766_400
SOURCE = {'source_repository': 'nyancoworks/fx-monitor', 'source_commit': 'a' * 40,
          'evaluated_at': CLOCK, 'run_id': 1}


def inputs():
    raw = {}
    for tf, step in SECONDS.items():
        candles = []
        for i in range(100):
            close = 1.2 + i * .0002
            candles.append({'timestamp': CLOCK - (100-i)*step, 'open': close,
                            'close': close, 'high': close+.00005, 'low': close-.00005})
        raw[tf] = candles
    pair = {'murphy_profile_version': 2}
    quality = {'evaluated_at': CLOCK, 'timeframes': {tf: {'ok': True} for tf in raw}}
    prepare(pair, raw, raw, quality)
    return pair, quality


class MurphyProfileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pair, cls.quality = inputs()
        cls.outlook = build_murphy_outlook(dict.fromkeys(PAIR_KEYS, cls.pair),
            dict.fromkeys(PAIR_KEYS, cls.quality), evaluated_at=CLOCK)

    def test_latest_closed_mismatch_propagates_for_every_pair_and_timeframe(self):
        baseline = self.outlook['strategy_assessments']
        for pair in PAIR_KEYS:
            for tf in SECONDS:
                with self.subTest(pair=pair, timeframe=tf):
                    quality = deepcopy(self.quality)
                    quality['timeframes'][tf]['latest_closed_present'] = False
                    observations = capture(self.pair, quality, CLOCK)
                    rows = [
                        assess(pair, row['strategy'], CLOCK, observations, {})
                        if row['pair'] == pair else row for row in baseline
                    ]
                    candidates = selected({'strategy_assessments': rows})
                    for before, after in zip(baseline, rows):
                        if before['pair'] != pair:
                            self.assertEqual(after, before)
                        elif tf != 'w1':
                            self.assertEqual(after['assessment'], 'evaluation_pending')
                            self.assertIsNone(after['direction'])
                            self.assertIsNone(after['price_plan']['current'])
                            self.assertFalse(after['ready_to_consider'])
                            self.assertNotIn(after, candidates)
                        else:
                            self.assertEqual(after['assessment'], before['assessment'])
                            if after['strategy'] == 'swing':
                                self.assertEqual(after['murphy_inputs']['w1']['status'], 'unverified')

    def test_production_without_pair_inputs_stays_on_murphy_profile(self):
        from unittest.mock import patch

        with patch('fx_system.saved_economic_calendar.configured_calendar', return_value=None):
            outlook = build_outlook_with_saved_calendar({}, {}, evaluated_at=CLOCK)
        self.assertEqual(outlook['murphy_profile_version'], 2)
        self.assertEqual(outlook['assessment_counts'],
                         {'evaluation_pending': 32, 'skip': 0, 'review': 0})
        self.assertEqual(validate_strategy_snapshot({'scheduled_outlook': outlook,
                                                     'evaluated_at': CLOCK}), [])

    def test_live_frames_omit_retired_sma(self):
        from fx_system.indicator_history import indicator_health

        frames = self.pair['standard_technical_frames']
        for frame in frames.values():
            self.assertNotIn('sma', frame)
            self.assertIn('macd', frame)
            self.assertIn('rci', frame)
        health = indicator_health(frames)
        self.assertTrue(all(item['sb_available'] and 'sma200_required' not in item
                            for item in health.values()))

    def test_full_saved_projection_and_delivery(self):
        outlook = self.outlook
        snapshot = {'scheduled_outlook': outlook, 'evaluated_at': CLOCK}
        self.assertEqual(validate_strategy_snapshot(snapshot), [])
        self.assertEqual(outlook['assessment_counts']['review'], 32)
        self.assertEqual(len(selected(outlook)), 6)
        bundle = build_strategy_report_export(json.dumps(snapshot).encode(), SOURCE)
        self.assertEqual(bundle['status'], 'saved')
        self.assertNotIn('research_digest', bundle)
        blob = bundle['snapshot_git_blob_sha']
        restored = restore_strategy_report_export(bundle, SOURCE, blob)
        self.assertEqual(restored['scheduled_outlook']['strategy_assessments'], outlook['strategy_assessments'])
        report = build_task_report(bundle, None, {'source': SOURCE, 'snapshot_git_blob_sha': blob,
            'status': 'assigned', 'target_scheduled_for': CLOCK + 600}, None, outlook=outlook)
        delivery = build_delivery_report(report, {'source': SOURCE, 'snapshot_git_blob_sha': blob,
                           'validation': {'passed': True}, 'pairs': dict.fromkeys(PAIR_KEYS)})
        self.assertEqual(delivery['status'], 'saved')
        self.assertEqual(delivery['report_text'], report['report_text'])
        for card in report['sections']['swing']:
            record = next(r for r in selected(outlook) if r['pair'] == card['pair'] and r['strategy'] == 'swing')
            places = 3 if record['pair'].endswith('JPY') else 5
            self.assertIn(f"損切り** {record['price_plan']['stop']:.{places}f}", card['text'])
            self.assertIn('W1↑ D1↑ H4↑ H1↑ M15↑', card['text'])
            self.assertIn('通貨強弱未確認', card['text'])
            self.assertIn('分析時に成立｜仕掛け可否は報告時未確認', card['text'])
        body = delivery['report_text']
        self.assertLess(body.index('通貨集中の注意'), body.index('スイング TOP3'))
        self.assertIn('報告を確認した時点の仕掛け可否は未確認', body)
        self.assertIn('政策資料・公式日程', body)
        self.assertLessEqual(len(body.encode('utf-8')), 16_000)

    def test_delivery_distinguishes_a_saved_stop_from_waiting(self):
        row = deepcopy(selected(self.outlook)[0])
        row['ready_to_consider'] = False
        row['price_plan']['status'] = 'stopped'
        body = _delivery_card(row, None, {}, [])['text']
        self.assertIn('見送り（保存価格が撤退水準に到達）', body)
        self.assertIn('分析時に失効', body)
        self.assertNotIn('分析時に成立', body)

    def test_delivery_falls_back_to_plain_text_at_size_limit(self):
        outlook = deepcopy(self.outlook)
        for row in outlook['strategy_assessments']:
            row['entry_condition'] = '検証用の長い仕掛け条件' * 800
        report = {'status': 'saved', 'source': SOURCE, 'snapshot_git_blob_sha': 'a' * 40}
        result = build_task_report(report, None, None, None, outlook=outlook)
        self.assertIn('簡潔版', result['report_text'])
        self.assertLessEqual(len(result['report_text'].encode('utf-8')), 16_000)
        self.assertEqual([r['pair'] for r in selected(outlook)],
                         [card['pair'] for cards in result['sections'].values() for card in cards])
        self.assertNotIn('🟢', result['report_text'])
        self.assertIn('分析時に成立', result['report_text'])

    def test_auxiliary_changes_cannot_change_decisions_or_ranking(self):
        def judgment(rows):
            return [{k: row[k] for k in ('direction','grade','assessment','ready_to_consider','price_plan')}
                    for row in rows]

        revised = deepcopy(self.outlook)
        for row in revised['strategy_assessments']:
            for item in row['murphy_inputs'].values():
                if 'macd' in item:
                    item['macd'] = [{'histogram': -500}, {'histogram': 300}]
                    item['rci'] = {'9': {'value': -100}, '26': {'value': 100}, '52': {'value': 0}}
            row['economic_calendar_context'] = {'status': 'partial'}
            refresh(row)
        self.assertEqual(judgment(revised['strategy_assessments']), judgment(self.outlook['strategy_assessments']))
        self.assertEqual([(r['pair'], r['strategy']) for r in selected(revised)],
                         [(r['pair'], r['strategy']) for r in selected(self.outlook)])

    def test_quality_does_not_require_all_timeframes(self):
        quality = deepcopy(self.quality)
        for tf in ('w1', 'h1', 'm5'):
            quality['timeframes'][tf]['ok'] = False
        observations = capture(self.pair, quality, CLOCK)
        swing = assess(PAIR_KEYS[0], 'swing', CLOCK, observations, {})
        daytrade = assess(PAIR_KEYS[0], 'daytrade', CLOCK, observations, {})
        self.assertEqual(set(TIMEFRAMES['swing']), {'w1', 'd1', 'h4', 'h1', 'm15'})
        self.assertEqual(swing['assessment'], 'review')
        self.assertTrue(swing['ready_to_consider'])
        self.assertEqual(daytrade['assessment'], 'evaluation_pending')

    def test_stop_reached_independent_of_timing_and_structure(self):
        record = deepcopy(self.outlook['strategy_assessments'][0])
        plan = record['price_plan']
        self.assertLess(plan['stop'], plan['entry'])
        self.assertIsNone(plan['target'])
        record['murphy_inputs']['m5']['close'] = plan['stop']
        self.assertEqual(refresh(record)['price_plan']['status'], 'stopped')
        self.assertFalse(record['ready_to_consider'])
        self.assertEqual(record['direction'], 'long')

    def test_background_conflict_and_three_sigma_do_not_withdraw(self):
        row = deepcopy(self.outlook['strategy_assessments'][0])
        frames = row['murphy_inputs']
        frames['w1']['direction'] = 'short'
        frames['m5']['close'] = frames['h4']['bands']['3']['upper']
        refresh(row)
        self.assertEqual(row['grade'], 'B')
        self.assertEqual(row['price_plan']['status'], 'ready')
        self.assertIsNone(row['price_plan']['target'])
        self.assertIn('W1', row['grade_reason'])

    def test_correction_requires_recovery_and_can_project_centre(self):
        row = deepcopy(self.outlook['strategy_assessments'][0])
        frames = row['murphy_inputs']
        frames['h4'].update(direction=None, sb_phase='correction', sb_direction='short',
                            center=frames['m5']['close'] + .002)
        self.assertEqual(refresh(row)['price_plan']['status'], 'waiting')
        frames['m15']['span']['previous']['blue_position'] = 'below'
        self.assertEqual(refresh(row)['price_plan']['target'], frames['h4']['center'])

    def test_saved_original_reproduces_original_plan(self):
        outlook = deepcopy(self.outlook)
        outlook['murphy_profile_version'] = 1
        for row in outlook['strategy_assessments']:
            row['method_version'] = 'murphy_sb_span_v1'
            refresh(row)
        row = outlook['strategy_assessments'][0]
        self.assertEqual(row['price_plan']['target'], row['murphy_inputs']['h4']['bands']['3']['upper'])
        self.assertEqual(validate_strategy_snapshot({'scheduled_outlook': outlook, 'evaluated_at': CLOCK}), [])

    def test_card_uses_saved_strength_and_calendar_details(self):
        row = deepcopy(self.outlook['strategy_assessments'][0])
        base, quote = row['pair'][:3], row['pair'][3:]
        row['currency_strength_context'] = {
            'status': 'available', 'lookback_h1_bars': 24, 'relation': 'aligned',
            'difference': .3, 'display_scores': {base: .2, quote: -.1},
            'display_changes': {base: .02, quote: -.01},
        }
        row['economic_calendar_context'] = {
            'observed_at_utc': CLOCK, 'events': [{'currency': base, 'title': '合成指標',
                'timing': 'upcoming', 'scheduled_at_utc': CLOCK + 3600, 'impact': 'high'}],
        }
        previous = {'changed_fields': ['grade'], 'previous': {'grade': 'B'},
                    'current': {'grade': 'A'}}
        card = _card(row, None, previous, delivery_details=True)['text']
        for value in ('+0.2000 ↑', '-0.1000 ↓', '差 +0.3000', '評価に変化',
                      '合成指標', 'JST', '急変動に注意'):
            self.assertIn(value, card)

    def test_strength_changes_comparison_only(self):
        outlook = deepcopy(self.outlook)
        pairs = [row for row in outlook['strategy_assessments'] if row['strategy'] == 'swing']
        expected = pairs[-1]
        expected['currency_strength_context']['comparison_priority'] = 0
        outcome = selected(outlook)
        self.assertEqual(outcome[0]['pair'], expected['pair'])
        self.assertEqual(expected['direction'], 'long')
        self.assertEqual(expected['assessment'], 'review')


if __name__ == '__main__':
    unittest.main()
