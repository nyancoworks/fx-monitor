from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from fx_system import reserved_cache as rc, daily_credit as dc


class Binding(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = Path(tmp.name)/'cache'
        self.now = 1700000000
        self.b = dict(utc_day=dc.utc_day(self.now), credits=20, requests=12)
        self.l = dict(self.b, baseline=10, run_id=5, reservation_id='local', settled=True,
                      cache_sha256=rc.replace(self.p, dict(_api_budget=self.b)))

    def test_changed_after_settlement(self):
        rc.replace(self.p, dict(_api_budget=self.b, extra=True))
        with self.assertRaises(ValueError):
            rc.read(self.p, self.l, self.now)

    def test_inconsistent_counters(self):
        for credits in (3, 21):
            ledger = dict(self.l, cache_sha256=rc.replace(self.p,dict(_api_budget=dict(self.b,credits=credits))))
            with self.assertRaises(ValueError):
                rc.read(self.p, ledger, self.now)

    def test_settled_cannot_reopen(self):
        rc.read(self.p, self.l, self.now)
        with self.assertRaises(ValueError):
            rc.reopen(self.p, dict(self.l,credits=59), self.now)
