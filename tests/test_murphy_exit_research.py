import unittest

from fx_system.advisory_indicators import stddev_bands
from fx_system.evaluation_evidence import track
from fx_system.murphy_exit_research import RULES, context, signal_observation
from fx_system.span_special import GRACE


class ExitResearchTest(unittest.TestCase):
    def test_future_open_exit_ignores_later_intrabar_stop_and_range(self):
        start = 1796198400
        rule = RULES[0]
        state = dict(status='open', cursor=start, starting=start, stop=1., target=None,
                     entry=None, direction='long', main_closed=0, baseline='open',
                     candidate='not_evaluated', research_stop=1., mfe=0., mae=0.)
        bars = [
            dict(timestamp=start, open=1.2, low=1.1, high=1.3, close=1.25),
            dict(timestamp=start+300, open=1.24, low=.9, high=1.8, close=1.22),
        ]
        data = {'raw': {'m5': bars},
                'provenance': {f"m5:{b['timestamp']}": 'Twelve Data' for b in bars}}
        events = []

        def emit(kind, **details):
            events.append((kind, details))

        observation = dict(closed_at=start+300, departures={rule: True}, phase='trend',
                           mature=False, sigma3_delta={})
        track(state, emit, data, {}, [], start+300, shadow_rule=rule, shadow_context=observation)
        self.assertEqual(events[-1][0], 'shadow_exit_confirmed')
        self.assertEqual(state['baseline'], 'open')
        track(state, emit, data, {}, [], start+600, shadow_rule=rule)
        exit_event = events[-1][1]
        self.assertEqual(exit_event['at'], start+300)
        self.assertEqual(exit_event['price'], 1.24)
        self.assertAlmostEqual(exit_event['mfe'], .1)
        self.assertEqual(exit_event['exit_role'], 'profit_protection')
        self.assertFalse(exit_event['includes_exit_bar_range'])

    def test_strong_departure_is_a_close_cross_and_lag_requires_opposite_close(self):
        closes = [1.] * 51 + [1.3, 1.01]
        bands = stddev_bands(closes)[-1]
        bars = [dict(close=x, high=x, low=x, timestamp=i) for i, x in enumerate(closes)]
        main = dict(status='available', closed_at=53, sb_phase='correction', sb_direction='short',
                    span={'last': {'blue_position': 'above'}}, bands=bands['bands'])
        sb = {'status': 'calculated', 'lagging_span': {'location': 'above'}}
        frame = dict(closed_at=53, verified=True, bars=bars, super_bollinger=sb)
        result = context(main, frame, 'long')
        self.assertTrue(result['departures'][RULES[0]])
        self.assertTrue(result['departures'][RULES[1]])
        self.assertFalse(result['departures'][RULES[3]])
        self.assertFalse(result['mature'])

    def test_red_extreme_and_grace_use_strict_updates(self):
        bars = [dict(high=1.3, low=1., close=1.2, timestamp=i) for i in range(59)]
        bars[-1].update(high=1.4, close=1.4)
        seen = signal_observation({'bars': bars, 'closed_at': 59}, 'm15')
        self.assertTrue(seen['new_52_high'])
        self.assertFalse(seen['new_52_low'])
        self.assertEqual(seen['red_extreme_turn'], 'up')
        self.assertEqual(GRACE['m15'], 7)
