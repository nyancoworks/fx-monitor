import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch
from fx_system import reserved_cache as rc, daily_credit as dc


class Reserved(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.p = Path(td.name)/'cache'
        self.day = 1700000000
        self.b = dict(utc_day=dc.utc_day(self.day),requests=9,credits=100)
        self.obj = dict(_api_budget=self.b)
        self.ledger = dc.reserve(dict(self.b,run_id=1),self.b,2,self.day)
        self.ledger.update(reservation_id='test',cache_sha256=rc.replace(self.p,self.obj))

    def test_normal_and_stale(self):
        self.assertEqual(rc.reopen(self.p,self.ledger,self.day),self.obj)
        rc.replace(self.p,dict(self.obj,extra=True))
        with self.assertRaises(ValueError):
            rc.reopen(self.p,self.ledger,self.day)

    def test_missing_corrupt_partial(self):
        self.p.unlink()
        with self.assertRaises(FileNotFoundError):
            rc.reopen(self.p,self.ledger,self.day)
        for raw in ('{','{}','null','[]'):
            self.p.write_text(raw)
            with self.assertRaises(ValueError):
                rc.reopen(self.p,self.ledger,self.day)

    def test_failed_sync_and_rename_keep_old(self):
        for name in ('fsync','replace'):
            with patch.object(rc.os,name,side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    rc.replace(self.p,{'bad':True})
            self.assertEqual(rc.reopen(self.p,self.ledger,self.day),self.obj)

    def test_partial_pair_and_nonce(self):
        s = dict(api_budget=self.b,reserved_cache=['test',self.ledger['cache_sha256']])
        rc.verify_pair(s,self.p.read_bytes(),self.ledger)
        for ledger,raw in [(dict(self.ledger,reservation_id='other'),self.p.read_bytes()),
                           (self.ledger,b'{}')]:
            with self.assertRaises(ValueError):
                rc.verify_pair(s,raw,ledger)

    def test_retry_and_midnight(self):
        self.assertEqual(dc.reserve(self.ledger,self.b,3,self.day)['baseline'],149)
        with self.assertRaises(ValueError):
            dc.reserve(self.ledger,self.b,2,self.day)
        with self.assertRaises(ValueError):
            rc.reopen(self.p,self.ledger,self.day+86400)
        self.assertEqual(dc.reserve(self.ledger,self.b,3,self.day+86400)['baseline'],0)
        self.assertFalse(dc.can_request(self.b,self.ledger,(self.day//86400+1)*86400-1))

    def test_read_denied(self):
        with patch.object(Path,'read_bytes',side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                rc.reopen(self.p,self.ledger,self.day)
