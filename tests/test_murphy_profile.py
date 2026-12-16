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
            while round(record['price_plan']['stop'], places) == round(record['price_plan']['entry'], places) and places < 10:
                places += 1
            self.assertIn(f"初期価格停止 {record['price_plan']['stop']:.{places}f}", card['text'])
            self.assertIn('W1↑ D1↑ H4↑ H1↑ M15↑', card['text'])
            self.assertIn('分析時成立', card['text'])
        body = delivery['report_text']
        self.assertIn('通貨強弱未確認',body)
        self.assertEqual(body.count('報告時の有効性'),1)
        self.assertLess(body.index('通貨集中の注意'), body.index('スイング TOP3'))
        self.assertIn('報告時の有効性、現在値、約定・保有は未確認', body)
        self.assertIn('政策・日程は保存範囲', body)
        self.assertLessEqual(len(body.encode('utf-8')), 16_000)

    def test_delivery_distinguishes_a_saved_stop_from_waiting(self):
        row = deepcopy(selected(self.outlook)[0])
        row['ready_to_consider'] = False
        row['price_plan']['status'] = 'stopped'
        body = _delivery_card(row, None, {}, [])['text']
        self.assertIn('見送り（保存価格が撤退水準に到達）', body)
        self.assertIn('分析時に失効', body)
        self.assertNotIn('分析時に成立', body)

    def test_delivery_oversize_does_not_silently_truncate_critical_condition(self):
        outlook = deepcopy(self.outlook)
        for row in outlook['strategy_assessments']:
            row['entry_condition'] = '検証用の長い仕掛け条件' * 800
        report = {'schema':'saved_strategy_report_v1','status': 'saved', 'source': SOURCE, 'snapshot_git_blob_sha': 'a' * 40,
                  'assessment_counts':outlook['assessment_counts'], 'assessment_summaries':[{k:r.get(k) for k in ('pair','strategy','assessment','grade','direction')} for r in outlook['strategy_assessments']]}
        slot = {**report, 'status':'assigned', 'target_scheduled_for': CLOCK+600}
        result = build_task_report(report, None, slot, None, outlook=outlook)
        self.assertEqual(result['status'], 'unavailable')
        self.assertIsNone(result['report_text'])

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
        self.assertGreater(plan['target'], plan['entry'])
        record['murphy_inputs']['m5']['close'] = plan['stop']
        self.assertEqual(refresh(record)['price_plan']['status'], 'stopped')
        self.assertIsNone(record['price_plan']['target'])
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
        for frame in frames.values():
            frame.pop('sb_context', None)  # legacy saved projection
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


class PracticalSB(unittest.TestCase):
    def test_follow_closed_only(self):
        from fx_system.scenario_followthrough import _sb_follow
        old = dict(pair='EURUSD', strategy='daytrade', evaluated_at=CLOCK-3600,
                   direction='long', reference_timeframe='h1', price_plan={'signal_tf':'m5'})
        facts = dict(lag='above', bias='long', outside=True, was_outside=True)
        frame = dict(status='available', closed_at=CLOCK, sb_context=facts)
        current = dict(old, evaluated_at=CLOCK, murphy_inputs={'h1':frame, 'm5':frame})
        def reasons():
            return [x['reason'] for x in _sb_follow(old,current,CLOCK)]
        self.assertEqual(reasons(), ['方向側1σ外継続']*2)
        facts.update(outside=False, inside=True, width='flat')
        self.assertEqual(reasons(), ['継続条件未確認']*2)
        facts.update(width='contracting')
        self.assertTrue(all('利益保護' in r for r in reasons()))
        facts.update(lag='below', bias='short')
        self.assertTrue(all('撤退' in r for r in reasons()))
        for stamp in (CLOCK-3600,CLOCK+1,None):
            frame.update(closed_at=stamp)
            self.assertEqual(reasons(), ['新規確定足未確認']*2)

    def test_regular_entry_without_blue(self):
        data,quality = inputs()
        observations = capture(data,quality,CLOCK)
        for frame in observations.values():
            frame['span'] = {}
        row = assess('EURUSD','daytrade',CLOCK,observations,{})
        self.assertTrue(row['ready_to_consider'])
        self.assertEqual(row['price_plan']['stop'],observations['m5']['reaction_low'])
        plan = row['price_plan']
        self.assertEqual(plan['target'], observations['h4']['bands']['2']['upper'])
        self.assertEqual(plan['rr'], round((plan['target']-plan['entry'])/(plan['entry']-plan['stop']),2))
        self.assertEqual(plan['reward_pips'], round((plan['target']-plan['entry'])*10000,2))
        self.assertIn(f"{plan['target']:.5f}", _delivery_card(row,None,{},[])['text'])
        row.pop('upper_reference_v1')
        self.assertIsNone(refresh(row)['price_plan']['target'])

    def test_nearest_reference_both_sides(self):
        from fx_system.murphy_profile import reference_levels
        for sign in (1,-1):
            frames = {tf: dict(status='available', center=100+sign*gap,
                      bands={'1':dict(upper=100+sign*.0001, lower=100-sign)})
                      for tf,gap in [('w1',.0023),('d1',.0021)]}
            self.assertEqual(reference_levels(frames, ('w1','d1'),100,sign,3),
                             [(100+sign*.0021,'D1中心')])
            for f in frames.values():
                f['center'] = None
            self.assertEqual(reference_levels(frames, ('w1','d1'),100,sign,3), [])

    def test_breakout_boundaries(self):
        from fx_system.murphy_profile import sb_context
        bars = [dict(close=10.,high=11.,low=9.) for _ in range(23)]
        sb = dict(bandwidth_state='expanding',lagging_span={'location':'above'},
                  bands={str(i):dict(upper=10+i,lower=10-i) for i in (1,2,3)})
        for side,sign in [('above',1),('below',-1)]:
            sb['lagging_span']['location']=side
            for gap,phase in [(1,'transition'),(2,'breakout_watch'),(2.1,'breakout')]:
                bars[-1]['close']=10+sign*gap
                self.assertEqual(sb_context(sb,bars)['phase'],phase)
        self.assertEqual(sb_context(sb,bars[1:]),{})

    def test_follow_saved_prices_and_closes_are_separate(self):
        from fx_system.scenario_followthrough import observe_frozen_condition
        data, quality = inputs()
        old = assess('EURUSD','daytrade',CLOCK,capture(data,quality,CLOCK),{})
        current = deepcopy(old)
        current['evaluated_at'] += 3600
        for frame in current['murphy_inputs'].values():
            frame['closed_at'] += 3600
        stamps = list(range(CLOCK,CLOCK+3600,300))
        bars = [dict(timestamp=t,open=1.22,low=1.21,high=1.23,close=1.22) for t in stamps]
        pair = dict(decision_data=dict(raw=dict(m5=bars),
                    provenance={'m5:'+str(t):'Twelve Data' for t in stamps}))
        def check():
            return observe_frozen_condition(old,pair,CLOCK+3600,current=current)
        result = check()
        self.assertFalse(result['invalidation_touch']['is_close_based_withdrawal'])
        self.assertFalse(result['is_entry_or_fill'])
        self.assertEqual([r['tf'] for r in result['sb_follow']],['h1','m5'])
        bars.pop()
        self.assertEqual(check()['status'],'incomplete_saved_candles')
        self.assertNotIn('sb_follow',check())

    def test_actual_signal_drives_followthrough_metadata(self):
        from fx_system.scenario_followthrough import observe_frozen_condition
        data, quality = inputs()
        for strategy, default, actual, step in [('swing','m15','h1',3600), ('daytrade','m5','m15',900)]:
            frames = capture(data,quality,CLOCK)
            frames[default]['direction'] = None
            row = assess('EURUSD',strategy,CLOCK+301,frames,{})
            self.assertEqual(row['trigger_timeframe'], default)
            self.assertEqual(row['price_plan']['signal_tf'], actual)
            bars = [dict(timestamp=t,open=1.,low=1.,high=1.,close=1.)
                    for t in range(CLOCK+600,CLOCK+3600,300)]
            pair = dict(decision_data=dict(raw=dict(m5=bars),
                        provenance={'m5:'+str(b['timestamp']):'Twelve Data' for b in bars}))
            result = observe_frozen_condition(row,pair,CLOCK+3600)
            self.assertEqual(result['confirmation_timeframe'],actual)
            self.assertEqual(result['withdrawal_timeframes'],[row['reference_timeframe'],actual])
            self.assertEqual(result['excluded_initial_confirmation_seconds'],step-301)
            bars.pop()
            self.assertEqual(observe_frozen_condition(row,pair,CLOCK+3600)['status'],
                             'incomplete_saved_candles')

    def test_contraction_requires_inward_slopes_and_unchanged_bias(self):
        from fx_system.murphy_profile import sb_context
        bars = [dict(close=10+i%2,high=11,low=9) for i in range(23)]
        bars[-2]['close']=15
        sb = dict(bandwidth_state='contracting',lagging_span={'location':'above'},
                  bands={str(i):dict(upper=10+i*.2,lower=10-i*.2) for i in (1,2,3)})
        self.assertEqual(sb_context(sb,bars)['phase'],'correction')
        sb['bands']['3']['upper']=20
        self.assertEqual(sb_context(sb,bars)['phase'],'transition')
        sb['lagging_span']['location']='below'
        self.assertEqual(sb_context(sb,bars)['phase'],'transition')

