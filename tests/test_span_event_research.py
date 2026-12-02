import unittest

from fx_system.span_event_research import update


class SpanEventResearchTest(unittest.TestCase):
    def test_backfill_keeps_distinct_windows_and_does_not_use_future_extremes(self):
        step = 300
        bars = [dict(timestamp=i*step, high=11., low=9., close=10.) for i in range(65)]
        bars[1]['low'] = 7.
        bars[45]['low'] = 8.
        for index in (53, 54):
            bars[index].update(high=20. + index, close=19. + index)
        bars[61].update(high=80., close=10.)
        bars[62].update(high=81., close=80.)
        bars[63].update(low=1., close=2.)
        bars[64].update(low=.5, close=1.)
        state = {}

        def frame(n):
            return dict(verified=True, closed_at=n*step, bars=bars[:n])

        update(state, frame(53), 'EURUSD', 'm5', 53*step)
        events = update(state, frame(65), 'EURUSD', 'm5', 65*step+5)
        starts = [e for e in events if e['event'] == 'started']
        self.assertEqual({e['family'] for e in starts}, {'red', 'cross'})
        self.assertEqual(len({e['id'] for e in starts}), len(starts))
        red = next(e for e in starts if e['family'] == 'red')
        elapsed = next(e for e in events if e['event'] == 'grace_elapsed' and e['id'] == red['id'])
        self.assertEqual(elapsed['high'], 74)
        self.assertEqual(elapsed['event_at']-red['event_at'], 7*step)
        self.assertTrue(any(e['event'] == 'wick_only' and e['id'] == red['id'] for e in events))
        self.assertTrue(any(e['event'] == 'close_break' and e['id'] == red['id'] for e in events))
        self.assertTrue(any(e['event'] == 'released' and e['id'] == red['id'] for e in events))
        self.assertTrue(all(e['observed_at'] == 65*step+5 for e in events))
        self.assertEqual(update(state, frame(65), 'EURUSD', 'm5', 66*step), [])
