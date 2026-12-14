import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fx_system import scenario_guard as sg, reserved_cache as rc
from fx_system.private_runtime import git
from fx_system.daily_credit import PATH
from fx_system.official_economic_collection import PATH as CAL, SCHEMA


class CalendarBoundary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Path(tmp.name)
        self.g = lambda *a: git(self.r, *a)
        self.g('init', '-q')
        self.g('config', 'user.name', 'test')
        self.g('config', 'user.email', 'local@example.invalid')
        (self.r/CAL).parent.mkdir(parents=True)
        self.prev = dict(evaluated_at=10)
        self.write('data/latest.json', self.prev)
        self.write('data/source.json', dict(run_id=1, evaluated_at=10))
        self.write('data/cache.json', {})
        self.write(PATH, dict(run_id=1, reservation_id='first'))
        self.commit('base')
        self.anchor = tuple(self.g('rev-parse', name) for name in
                            ('HEAD','HEAD:data/latest.json','HEAD:data/cache.json')) + (10,)
        self.res = dict(run_id=2, reservation_id='next', cache_sha256=rc.checksum(b'{}'))
        self.write(PATH, self.res)
        self.commit('Reserve collection API credits')
        self.parent = self.g('rev-parse', 'HEAD')
        self.write(CAL, dict(schema=SCHEMA, sources={}))
        self.msg = 'Save optional economic calendar reference and original receipts'

    def write(self, path, obj):
        (self.r/path).write_text(json.dumps(obj))

    def commit(self, msg):
        self.g('add', '.')
        self.g('commit', '-qm', msg)

    def proof(self):
        return [self.parent, self.g('rev-parse', 'HEAD'), self.g('rev-parse', 'HEAD:'+str(CAL))]

    def check(self, receipt, res=None):
        head, saved, _ = sg.lineage(self.r, self.prev, {}, 2, receipt, res or self.res)
        return head, saved == self.anchor[0]

    def test_approved(self):
        self.commit(self.msg)
        self.assertEqual(self.check(self.proof()), (self.proof()[1], True))

    def test_missing_proof(self):
        self.commit(self.msg)
        self.assertRaises(ValueError, self.check, None)

    def test_altered_proof(self):
        self.commit(self.msg)
        for i in range(3):
            proof = self.proof()
            proof[i] = '0'*40
            self.assertRaises(ValueError, self.check, proof)

    def test_unknown(self):
        self.commit('unrelated')
        self.assertRaises(ValueError, self.check, self.proof())

    def test_mixed(self):
        self.write('other', {})
        self.commit(self.msg)
        self.assertRaises(ValueError, self.check, self.proof())

    def test_rollback(self):
        self.commit(self.msg)
        proof = self.proof()
        self.g('reset', '--hard', self.parent)
        self.assertRaises(ValueError, self.check, proof)

    def test_merge(self):
        self.commit(self.msg)
        head = self.g('commit-tree', 'HEAD^{tree}', '-p', self.parent, '-p', self.anchor[0], '-m', self.msg)
        self.g('reset', '--hard', head)
        self.assertRaises(ValueError, self.check, self.proof())

    def test_dirty(self):
        self.commit(self.msg)
        for path in (PATH, 'data/latest.json', 'data/cache.json', CAL):
            self.write(path, {'changed': True})
            self.assertRaises(ValueError, self.check, self.proof())
            self.g('restore', str(path))

    def test_cross_run(self):
        self.commit(self.msg)
        self.assertRaises(ValueError, self.check, self.proof(), dict(self.res, reservation_id='other'))

    def test_repeat(self):
        self.commit(self.msg)
        self.write(CAL, dict(schema=SCHEMA, sources={'second': {}}))
        self.commit(self.msg)
        proof = self.proof()
        proof[0] = self.g('rev-parse', 'HEAD^')
        self.assertRaises(ValueError, self.check, proof)
