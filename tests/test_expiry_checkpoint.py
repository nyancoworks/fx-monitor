import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fx_system import scenario_guard as sg
from fx_system.private_runtime import git
from fx_system.daily_credit import PATH


class Events(unittest.TestCase):
    def setUp(self):
        self.a = dict(key='EURJPY/swing', state={}, bars={})
        self.signal(7200, 7500, 'stopped')

    def signal(self, t, now, status='ready', sign=1, prev='below', price=101):
        frame = dict(closed_at=t, close=price, span=dict(previous=dict(blue_position=prev),
                     last=dict(blue=100, blue_position='above' if sign == 1 else 'below')))
        sg.event(self.a, 'm5', frame, sign, False, now, status)
        if status == 'ready':
            return sg.guard(self.a, sign, 100)

    def test_delayed_both_directions(self):
        for sign in (-1, 1):
            self.signal(7200, 7500, 'stopped', sign)
            self.signal(3600, 7800, 'stopped', sign)
            self.assertEqual(self.a['state'][str(sign)]['signal'], 7200)

    def test_repeat_and_changed_price_without_transition(self):
        saved = sg.digest(self.a['state'])
        self.signal(7200, 8100, 'stopped')
        self.assertEqual(self.signal(7200, 8100), 'invalid')
        self.assertEqual(self.signal(8100, 8100, prev='above', price=105), 'hold')
        self.assertEqual(saved, sg.digest(self.a['state']))

    def test_new_equal_close_then_continuation(self):
        self.assertEqual(self.signal(8100, 8100), 'reentry')
        self.assertEqual(self.signal(8400, 8400, prev='above'), 'ready')
        self.assertEqual(self.signal(8100, 8700), 'invalid')

    def test_path_gap_and_hit(self):
        self.assertEqual(self.signal(8100, 8400), 'hold')
        self.a['bars'][8100] = [8100,101,102,99,101]
        self.assertEqual(self.signal(8100, 8400), 'invalid')
        self.assertEqual(self.a['state']['1']['audited'], 8400)

    def test_independent_keys(self):
        for key in ('EURJPY/daytrade','USDJPY/swing'):
            self.a = dict(state={}, key=key, bars={})
            self.assertEqual(self.signal(7200, 7200), 'ready')

    def test_clock_and_collision(self):
        with self.assertRaises(ValueError):
            self.signal(8100, 7800)
        with self.assertRaises(ValueError):
            self.signal(7500, 7500, 'stopped')
        with self.assertRaises(ValueError):
            self.signal(3600, 6900, 'stopped')


class Lineage(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.g = lambda *args: git(self.root,*args)
        self.g('init','-q')
        self.g('config','user.name','local')
        self.g('config','user.email','local@example.invalid')
        (self.root/'data').mkdir()
        self.old = {'evaluated_at':1}
        self.write('data/latest.json',self.old)
        self.write('data/cache.json',{})
        self.write('data/source.json',dict(evaluated_at=1,run_id=1))
        self.commit('legacy')
        self.anchor = (self.g('rev-parse','HEAD'),self.g('rev-parse','HEAD:data/latest.json'),
                       self.g('rev-parse','HEAD:data/cache.json'),1)
        self.reserve(2)

    def write(self,path,obj):
        (self.root/path).write_text(json.dumps(obj))

    def commit(self,msg):
        self.g('add','.')
        self.g('commit','-qm',msg)

    def reserve(self,rid):
        self.write(PATH,dict(run_id=rid))
        self.commit('Reserve collection API credits')

    def test_one_time_migration_and_dual_rollback(self):
        with self.subTest('fixed parent'):
            self.assertTrue(sg.lineage(self.root,self.old,{},2)[1] == self.anchor[0])
            self.write('data/latest.json',{'evaluated_at':2})
            self.commit('generation')
            self.write('data/latest.json',self.old)
            self.commit('old pair restored')
            self.reserve(3)
            with self.assertRaises((ValueError,KeyError)):
                sg.history(self.root,self.old,{},3)

    def test_unknown_and_concurrent_writer(self):
        with self.assertRaises((KeyError,ValueError)):
            sg.history(self.root,self.old,{},2)
        with self.subTest('fixed parent'):
            self.reserve(3)
            with self.assertRaises(ValueError):
                sg.history(self.root,self.old,{},2)
            self.assertTrue(sg.lineage(self.root,self.old,{},3)[1] == self.anchor[0])
