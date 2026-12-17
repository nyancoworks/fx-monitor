"""Synthetic new-generation save/notification integration; local bare Git only."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from fx_system.delivery_bundle import read_for_slot
from fx_system.monitor_pairs import PAIR_KEYS
from fx_system.mt4_macd_reference_candidate import SCHEMA
from fx_system.murphy_support_candidate import LIMIT
from fx_system.private_runtime import save_snapshot
from fx_system.scheduled_outlook import build_murphy_outlook
from fx_system.task_report import build_task_report
from test_murphy_profile import inputs, CLOCK

CODE = 'a' * 40
RUN = 123
NOW = CLOCK + 3300
TARGET = CLOCK + 3600


def fixture(isolated=None):
    pair, quality = inputs()
    quality['evaluated_at'] = NOW
    for tf, frame in pair['standard_technical_frames'].items():
        frame['evaluated_at'] = NOW
        quality['timeframes'][tf]['latest_closed_present'] = True
    pairs = {p: deepcopy(pair) for p in PAIR_KEYS}
    qualities = {p: deepcopy(quality) for p in PAIR_KEYS}
    if isolated:
        for tf in ('h4', 'h1'):
            qualities[isolated]['timeframes'][tf]['ok'] = False
            qualities[isolated]['timeframes'][tf]['latest_closed_present'] = False
    outlook = build_murphy_outlook(pairs, qualities, evaluated_at=NOW)
    return {'generated_at': 2, 'evaluated_at': NOW,
            'scheduled_outlook': outlook, 'pairs': pairs, 'quality': qualities}


def local_git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True,
                          capture_output=True).stdout


class Mt4SaveIntegration(unittest.TestCase):
    def save(self, snapshot, *, baseline=False, isolated=None, capacity=False, validated=True):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/'checkout'
            remote = Path(folder)/'remote.git'
            root.mkdir()
            local_git(root, 'init', '-b', 'main')
            local_git(root, 'init', '--bare', str(remote))
            local_git(root, 'remote', 'add', 'origin', str(remote))
            (root/'data').mkdir()
            (root/'data/latest.json').write_text('{"generated_at":1}')
            local_git(root, 'add', '.')
            local_git(root, '-c', 'user.name=synthetic', '-c',
                      'user.email=synthetic@localhost', 'commit', '-m', 'initial')
            local_git(root, 'push', 'origin', 'HEAD:main')
            parent = local_git(root, 'rev-parse', 'HEAD').decode().strip()
            raw = json.dumps(snapshot, ensure_ascii=False, allow_nan=False).encode()
            (root/'data/latest.json').write_bytes(raw)
            (root/'data/cache.json').write_text('{}')
            logs = root/'.private-run'/str(RUN)
            logs.mkdir(parents=True)
            start = dict(observed_started_at=NOW-60, run_id=RUN, source_commit=CODE,
                         repository='nyancoworks/fx-monitor', run_attempt=1,
                         event='workflow_dispatch')
            (logs/'collection-start.json').write_text(json.dumps(start))
            report = dict(passed=validated, failures=[] if validated else ['synthetic failure'])
            if isolated:
                report['isolated_pairs'] = {isolated: ['synthetic missing closed bars']}
            (logs/'validate.log').write_text('SNAPSHOT_VALIDATION '+json.dumps(report)+'\n')
            (logs/'validate.status.json').write_text(json.dumps({'returncode':0 if validated else 1}))
            def padded(*args, **kwargs):
                result = build_task_report(*args, **kwargs)
                body = result['report_text']
                result['report_text'] = body+'X'*(LIMIT+100-len(body.encode()))
                return result
            import contextlib
            with contextlib.ExitStack() as stack:
                stack.enter_context(patch('fx_system.private_runtime.repository_size_kib', return_value=None))
                stack.enter_context(patch('fx_system.private_runtime.time.time', return_value=NOW))
                if baseline:
                    stack.enter_context(patch(
                        'fx_system.mt4_macd_reference_candidate.project_new_generation',
                        side_effect=lambda raw, task, **kw: task))
                if capacity:
                    stack.enter_context(patch('fx_system.task_report.build_task_report', side_effect=padded))
                save_snapshot(root, str(RUN), CODE)
            self.assertEqual(local_git(root, 'rev-list', '--count', parent+'..HEAD').strip(), b'1')
            self.assertEqual(local_git(root, 'rev-parse', 'HEAD').strip(),
                             local_git(remote, 'rev-parse', 'main').strip())
            self.assertEqual(local_git(remote,'show','main:data/latest.json'), raw)
            files = ('task-report','delivery-report','delivery-bundle','source',
                     'strategy-report','run-diagnostics','delivery-evidence')
            result = {name: json.loads(local_git(remote,'show','main:data/'+name+'.json'))
                      for name in files}
            self.assertEqual(result['task-report']['snapshot_git_blob_sha'],
                             local_git(remote,'rev-parse','main:data/latest.json').decode().strip())
            self.assertEqual((root/'data/task-report.json').stat().st_mode & 0o777, 0o600)
            return result

    def assert_unchanged(self, baseline, current):
        before, after = baseline['task-report'], current['task-report']
        original_text = after['report_text']
        for strategy in ('swing','daytrade'):
            for b,a in zip(before['sections'][strategy],after['sections'][strategy]):
                self.assertEqual({k:v for k,v in a.items() if k!='text'},
                                 {k:v for k,v in b.items() if k!='text'})
                original_text = original_text.replace(a['text'],b['text'],1)
        original_text = original_text.split('\n\nMACD参考：MT4標準式')[0]
        self.assertEqual(original_text,before['report_text'])
        self.assertEqual({k:v for k,v in after.items() if k not in (SCHEMA,'sections','report_text')},
                         {k:v for k,v in before.items() if k not in ('sections','report_text')})
        for key in ('source','strategy-report','delivery-evidence'):
            self.assertEqual(baseline[key],current[key])
        for key in ('delivery-report','delivery-bundle'):
            self.assertEqual({k:v for k,v in baseline[key].items() if k!='report_text'},
                             {k:v for k,v in current[key].items() if k!='report_text'})
        self.assertEqual(after['report_text'],current['delivery-report']['report_text'])
        self.assertEqual(after['report_text'],current['delivery-bundle']['report_text'])
        self.assertLessEqual(len(after['report_text'].encode()),16_000)
        self.assertEqual(read_for_slot(json.dumps(current['delivery-bundle']),TARGET),
                         current['delivery-bundle'])

    def test_normal_new_snapshot_atomic_save_and_single_bundle(self):
        snapshot = fixture()
        baseline = self.save(snapshot, baseline=True)
        current = self.save(snapshot)
        self.assert_unchanged(baseline,current)
        report = current['task-report']
        extra = report[SCHEMA]
        self.assertEqual(len(extra['observations']),32)
        self.assertTrue(all(r['status']=='available' for r in extra['observations']))
        self.assertEqual(extra['source'],current['source'])
        self.assertEqual(extra['snapshot_git_blob_sha'],report['snapshot_git_blob_sha'])
        self.assertEqual(extra['actual_user_settings'],'unverified')
        self.assertEqual(extra['terminal_numeric_parity'],'unverified')
        self.assertEqual(extra['parameters'],[12,26,9])
        self.assertEqual(extra['applied_price'],'close')
        self.assertIn('本人設定・端末値一致未確認',report['report_text'])
        print('synthetic normal integrated bytes',len(report['report_text'].encode()))

    def test_partial_new_snapshot_preserves_warning_and_masks_isolated_pair(self):
        isolated=PAIR_KEYS[-1]
        snap=fixture(isolated)
        baseline=self.save(snap, baseline=True, isolated=isolated)
        current=self.save(snap, isolated=isolated)
        self.assert_unchanged(baseline,current)
        report=current['task-report'];extra=report[SCHEMA]
        self.assertEqual(len(extra['observations']),32)
        self.assertTrue(all(r['status']=='unverified' and r['reason']=='pair_isolated'
                            for r in extra['observations'] if r['pair']==isolated))
        self.assertEqual(report['isolated_pairs'],[isolated])
        self.assertIn('一部評価保留',report['report_text'])
        self.assertEqual(current['delivery-bundle']['isolated_pairs'],[isolated])
        self.assertEqual(current['delivery-bundle']['monitoring']['status'],'verified')
        print('synthetic isolated integrated bytes',len(report['report_text'].encode()))

    def test_capacity_after_warning_preserves_original_delivery(self):
        isolated=PAIR_KEYS[-1]
        snap=fixture(isolated)
        baseline=self.save(snap, baseline=True, isolated=isolated, capacity=True)
        current=self.save(snap, isolated=isolated, capacity=True)
        self.assert_unchanged(baseline,current)
        self.assertEqual(current['task-report'][SCHEMA]['display_status'],
                         'omitted_capacity_original_preserved')
        self.assertEqual(current['task-report']['report_text'],baseline['task-report']['report_text'])
        self.assertIn('一部評価保留',current['task-report']['report_text'])

    def test_unvalidated_generation_never_projects_or_delivers(self):
        current=self.save(fixture(),validated=False)
        self.assertNotIn(SCHEMA,current['task-report'])
        self.assertEqual(current['delivery-bundle']['status'],'unavailable')
