import json
import unittest
from datetime import datetime, timedelta, timezone

from fx_system.gap_recovery import open_slot, reconcile, request_window


class GapRecoveryTest(unittest.TestCase):
    def test_weekend_persistence_and_attempt_limit(self):
        for friday in ("2024-01-12T21:30:00", "2024-06-14T20:30:00"):
            first = int(datetime.fromisoformat(friday).replace(tzinfo=timezone.utc).timestamp())
            monday = first + int(timedelta(days=2, hours=2).total_seconds())
            cache = {"m5": [{"timestamp": first}]}
            reconcile(cache, "m5", monday)
            cache = json.loads(json.dumps(cache))
            pending = cache["gap_recovery_v1"]["m5"]["pending"]
            self.assertIn(str(first + 300), pending)
            self.assertNotIn(str(first + 1800), pending)
            self.assertTrue(all(open_slot(int(key)) for key in pending))
            self.assertTrue(all(n == 0 for n in pending.values()))
            for _ in range(3):
                self.assertGreater(request_window(cache, "m5", 288, monday, 660), 288)
            self.assertEqual(request_window(cache, "m5", 288, monday, 660), 288)
            cache["m5"].append({"timestamp": first + 300})
            reconcile(cache, "m5", monday)
            self.assertNotIn(str(first + 300), pending)
            self.assertIn(str(first + 600), pending)

    def test_h1_does_not_assume_a_partial_hour_is_closed(self):
        end = 1718395200
        cache = {"h1": [{"timestamp": end - 7200}]}
        reconcile(cache, "h1", end + 1)
        self.assertEqual(cache["gap_recovery_v1"]["h1"]["pending"], {str(end - 3600): 0})
