from unittest import TestCase
from fx_system.scenario_guard import guard, expire


class ResumeIdentity(TestCase):
    def test_same_clock_different_frame(self):
        audit = dict(prior=dict(closed=900,id='expired',signal=600,resumed=3600,resumed_id='m15'),
                     item=dict(signal=3600,id='h1',closed=3900))
        self.assertEqual(guard(audit,1,1), 'hold')
        with self.assertRaises(ValueError):
            expire(audit,1,3600)
