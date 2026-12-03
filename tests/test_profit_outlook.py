import unittest
from fx_system.murphy_report import _profit_outlook


class ProfitOutlookTest(unittest.TestCase):
    def test_sell_targets_and_fallbacks(self):
        frame = dict(status='available', sb_phase='trend',
                     bands={'1': {'lower': 1.21}, '2': {'lower': 1.19}, '3': {'lower': 1.18}})
        row = dict(direction='short', reference_timeframe='h1', murphy_inputs={'h1': frame},
                   price_plan={'entry': 1.20, 'target': None})
        self.assertIn('第2観測 1.18000', _profit_outlook(row, True, 5))
        self.assertNotIn('1.21000', _profit_outlook(row, True, 5))
        frame['sb_phase'] = 'transition'
        self.assertIn('動的管理', _profit_outlook(row, True, 5))
        row['price_plan']['target'] = 1.18
        self.assertIn('センター', _profit_outlook(row, True, 5))
        self.assertIn('条件成立時', _profit_outlook(row, False, 5))
