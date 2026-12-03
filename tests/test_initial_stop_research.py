import json
import unittest

from fx_system.evaluation_evidence import stop_advance


class InitialStopTest(unittest.TestCase):
    def test_independent_protection_and_resumed_exit(self):
        start = 1764583500
        slots, events = {}, []
        def frame(blue, clock):
            return dict(status='available', closed_at=clock, close=1.21, center=1.1,
                        span={'last': {'blue': blue}}, bands={'1': {'upper': 1.22}})
        frames = {'h1': frame(1.10, start-300), 'm15': frame(1.19, start-300)}
        row = dict(pair='EURUSD', strategy='daytrade', direction='long', murphy_inputs=frames)
        signal = dict(event='confirmed', id='a', plan={'stop': 1.195, 'target': None})
        bars = [dict(timestamp=t, open=1.20, high=1.201, low=1.199, close=1.20)
                for t in range(start-3600, start+600, 300)]
        data = dict(raw={'m5': bars}, provenance={f"m5:{b['timestamp']}": 'Twelve Data' for b in bars})
        stop_advance(slots, events, row, data, start, [signal], start-300, 'first')
        frames.update(h1=frame(1.1, start+300), m15=frame(1.193, start+300))
        stop_advance(slots, events, row, data, start+300, [], start, 'second')
        entries = [e for e in events if e['event'] == 'simulated_entry']
        self.assertEqual(len(entries), 4)
        self.assertAlmostEqual(next(e['stop'] for e in entries if e['rule']=='range_buffer'), 1.1929)
        self.assertEqual({e['rule'] for e in events if e['event']=='protection'},
                         {'main_blue', 'lower_blue', 'range_buffer'})
        bars[-1]['low'] = 1.192
        restored = json.loads(json.dumps(slots))
        stop_advance(restored, events, row, data, start+600, [], start+300, 'third')
        main_exits = [e for e in events if e['event']=='exit' and e['rule']=='main_blue']
        self.assertEqual([e['model'] for e in main_exits], ['candidate'])
        self.assertAlmostEqual(main_exits[0]['net_r']['1'], (-70-1)/(1000+1))
