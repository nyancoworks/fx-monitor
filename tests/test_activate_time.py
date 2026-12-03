import unittest
from copy import deepcopy

from fx_system.activate_time import analyze, observe_pair, validate_pair, swing_line


def frame(highs, lows, *, clock=None):
    bars = [{'timestamp': i*86400, 'high': high, 'low': low,
             'close': (10.5 if i == len(highs)-1 and high >= 10.5 else 9)}
            for i,(high,low) in enumerate(zip(highs,lows))]
    end = len(bars)*86400
    return {'timeframe':'d1','evaluated_at':clock or end, 'verified':True,
            'status':'available', 'closed_at':end, 'bars':bars}


class PublicTimeAnalysisTests(unittest.TestCase):
    def test_confirmed_pivot_inclusive_nine_and_price_confirmation(self):
        highs=[10]*12;highs[3]=15;highs[-1]=11
        f=frame(highs,[8]*12)
        observation=analyze(f,'d1',f['evaluated_at'])
        self.assertEqual(observation['basic'][0]['elapsed_bars_inclusive'],9)
        self.assertIn(9,observation['basic'][0]['matching_counts'])
        self.assertEqual(observation['price_confirmation'],'above_previous_high')
        # The final candle cannot be a pivot until two later candles confirm it.
        self.assertEqual(observation['basic'][0]['pivot_at'],3*86400)
        self.assertEqual(analyze(f,'d1',f['evaluated_at']-1)['status'],'unavailable')

    def test_equal_time_and_cycle_are_separate_observations(self):
        highs=[10]*18;lows=[8]*18
        for i in (3,8,13):highs[i]=15
        f=frame(highs,lows)
        self.assertEqual(analyze(f,'d1',f['evaluated_at'])['cycles'][0]['interval_bars'],[5,5])
        highs=[10]*18;lows=[8]*18;highs[4]=15;lows[10]=5
        f=frame(highs,lows)
        self.assertEqual(analyze(f,'d1',f['evaluated_at'])['equal_time'][0]['duration_bars_inclusive'],7)

    def test_saved_context_recomputes_and_cannot_alter_evidence(self):
        highs=[10]*12;highs[3]=15;highs[-1]=11
        f=frame(highs,[8]*12)
        context=observe_pair({'d1':f},f['evaluated_at'])
        self.assertTrue(validate_pair(context,f['evaluated_at']))
        self.assertIn('方向・評価・売買許可には使わない',swing_line(context))
        bad=deepcopy(context)
        bad['timeframes']['d1']['observation']['basic']=[]
        self.assertFalse(validate_pair(bad,f['evaluated_at']))
        self.assertFalse(validate_pair(context,f['evaluated_at']+1))


class InclusiveResearchTest(unittest.TestCase):
    def test_cycle_lengths_and_anchor_confirmation_are_inclusive_and_causal(self):
        from fx_system.activate_time import research_v2

        step = 86400
        bars = [dict(timestamp=(i+1)*step, session_end_utc=(i+2)*step,
                     high=11., low=9., close=10.) for i in range(21)]
        for i in (2, 10, 18):
            bars[i]['high'] = 12.
        for i in (5, 13):
            bars[i]['low'] = 8.

        def evaluate(n):
            clock = bars[n-1]['session_end_utc']
            return research_v2(dict(timeframe='d1', status='available', verified=True,
                                    evaluated_at=clock, closed_at=clock, bars=bars[:n]),
                               'd1', clock)

        before, after = evaluate(20), evaluate(21)
        self.assertEqual({(c['start_kind'], c['end_kind']) for c in after['cycles']},
                         {('high', 'high'), ('high', 'low'), ('low', 'high'), ('low', 'low')})
        cycle = next(c for c in after['cycles'] if c['start_kind']==c['end_kind']=='high')
        self.assertEqual(cycle['length_inclusive'], 9)
        self.assertEqual(cycle['age_inclusive'], 3)
        self.assertEqual(next(p for p in before['anchors'] if p['kind']=='high')['index'], 10)
        anchor = next(p for p in after['anchors'] if p['kind']=='high')
        self.assertEqual(anchor['timestamp'], bars[18]['timestamp'])
        self.assertEqual(anchor['confirmed_at'], bars[20]['session_end_utc'])
        self.assertEqual(after['direction'], 'unconfirmed')

    def test_new_display_reuses_verified_inputs_and_keeps_old_saved_rendering(self):
        highs = [10]*12
        highs[3], highs[-1] = 15, 11
        f = frame(highs, [8]*12)
        clock = f['evaluated_at']
        old = observe_pair({'d1': f}, clock)
        new = observe_pair({'d1': f}, clock, display_revision=2)
        self.assertEqual(new['timeframes'], old['timeframes'])
        self.assertTrue(validate_pair(old, clock))
        self.assertTrue(validate_pair(new, clock))
        self.assertIn('9本目', swing_line(new))
        self.assertIn('週足未確認', swing_line(new))
        self.assertIn('節目だけでは', swing_line(new))
        self.assertTrue(swing_line(old).startswith('日足の時間参考'))
        new['display_revision'] = True
        self.assertFalse(validate_pair(new, clock))
