import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from fx_system import daily_credit as credit
from fx_system import private_runtime as runtime


class SnapshotRecovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        self.remote = folder/'remote'
        self.run = folder/'run'
        self.writer = folder/'writer'
        subprocess.run(['git', 'init', '--quiet', '--bare', '--initial-branch=main', str(self.remote)], check=True)
        subprocess.run(['git', 'clone', '--quiet', str(self.remote), str(self.run)], check=True)
        for key, value in [('user.name', 'Test'), ('user.email', 'test@example.invalid')]:
            runtime.git(self.run, 'config', key, value)
        self.write(self.run, 'data/latest.json', 'old')
        self.write(self.run, 'data/cache.json', '{}')
        self.write(self.run, 'data/evaluation-evidence/saved.json', 'old evidence')
        runtime.git(self.run, 'push', 'origin', 'HEAD:refs/heads/main')
        subprocess.run(['git', 'clone', '--quiet', str(self.remote), str(self.writer)], check=True)
        for key, value in [('user.name', 'Test'), ('user.email', 'test@example.invalid')]:
            runtime.git(self.writer, 'config', key, value)
        self.base = runtime.git(self.run, 'rev-parse', 'HEAD')
        (self.run/'data/delivery-bundle.json').write_text('saved bundle')
        runtime.git(self.run, 'add', '--', 'data/delivery-bundle.json')
        self.snapshot = self.write(self.run, 'data/latest.json', 'updated')
        self.context = (self.base, int(time.time())+30, {
            path:runtime.git(self.run, 'rev-parse', 'HEAD:'+path)
            for path in ('data/latest.json', 'data/delivery-bundle.json')})

    def write(self, root, path, content):
        p = root/path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        runtime.git(root, 'add', '--', path)
        runtime.git(root, 'commit', '-m', 'synthetic')
        return runtime.git(root, 'rev-parse', 'HEAD')

    def remote_write(self, path, content):
        head = self.write(self.writer, path, content)
        runtime.git(self.writer, 'push', 'origin', 'HEAD:refs/heads/main')
        return head

    def push(self, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            runtime.push_snapshot(self.run, recovery=self.context, **kwargs)

    def test_normal_save(self):
        self.push()
        self.assertEqual(runtime.git(self.remote, 'rev-parse', 'main'), self.snapshot)

    def test_non_fast_forward_reapplies_only_production_delta(self):
        new = self.remote_write('research/REPORT.md', 'research')
        with patch.dict(os.environ, {'GIT_COMMITTER_NAME':'Test','GIT_COMMITTER_EMAIL':'test@example.invalid'}):
            self.push()
        self.assertEqual(runtime.git(self.remote, 'rev-parse', 'main^'), new)
        self.assertEqual(runtime.git(self.remote, 'show', 'main:research/REPORT.md'), 'research')
        self.assertEqual(runtime.git(self.remote, 'show', 'main:data/latest.json'), 'updated')
        self.assertEqual(runtime.git(self.remote, 'show', 'main:data/delivery-bundle.json'), 'saved bundle')
        self.assertEqual(runtime.git(self.remote, 'show', 'main:data/evaluation-evidence/saved.json'), 'old evidence')

    def test_newer_production_blocks_old_run(self):
        new = self.remote_write('data/delivery-bundle.json', 'new target')
        with self.assertRaises(runtime.PrivateGitError):
            self.push()
        self.assertEqual(runtime.git(self.remote, 'rev-parse', 'main'), new)

    def test_unknown_change_blocks_recovery(self):
        new = self.remote_write('config.json', 'unknown')
        with self.assertRaises(runtime.PrivateGitError):
            self.push()
        self.assertEqual(runtime.git(self.remote, 'rev-parse', 'main'), new)

    def test_production_touch_then_revert_still_blocks(self):
        self.remote_write('data/latest.json', 'touched')
        new = self.remote_write('data/latest.json', 'old')
        with self.assertRaises(runtime.PrivateGitError):
            self.push()
        self.assertEqual(runtime.git(self.remote, 'rev-parse', 'main'), new)

    def test_second_push_rejection_does_not_retry(self):
        self.remote_write('research/REPORT.md', 'research')
        real = runtime.git
        attempts = []
        def reject_retry(*args, **kwargs):
            if args[1] == 'push':
                attempts.append(args)
                if len(attempts) == 2:
                    raise runtime.PrivateGitError('push', 'git_rejected')
            return real(*args, **kwargs)
        with patch.object(runtime, 'git', side_effect=reject_retry):
            with self.assertRaises(runtime.PrivateGitError):
                self.push()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(runtime.git(self.remote, 'show', 'main:data/latest.json'), 'old')

    def test_reservation_is_remote_before_fetch_and_stale_same_run_cannot_publish(self):
        runtime.git(self.run, 'reset', '--hard', self.base)
        with patch.object(runtime.time, 'time', return_value=time.time()):
            first = runtime.reserve_collection_credit(self.writer, '100')
            with self.assertRaises(runtime.PrivateGitError):
                runtime.reserve_collection_credit(self.run, '100')
        saved = json.loads(runtime.git(self.remote, 'show', 'main:'+credit.PATH))
        self.assertEqual(saved, first)
        self.assertEqual(runtime.git(self.remote, 'show', 'main:data/latest.json'), 'old')

    def test_deadline_expires(self):
        with self.assertRaises(runtime.PrivateGitError):
            self.push(deadline=1)
        self.assertEqual(runtime.git(self.remote, 'rev-parse', 'main'), self.base)


class CreditReservation(unittest.TestCase):
    midnight = 1796688000

    def test_failed_snapshot_carries_reservation(self):
        previous = dict(utc_day=credit.utc_day(self.midnight), run_id=1, credits=241)
        failed = credit.reserve(previous, previous, 2, self.midnight+60)
        following = credit.reserve(failed, previous, 3, self.midnight+120)
        self.assertEqual((failed['credits'], following['baseline']), (290, 290))

    def test_utc_day_reset(self):
        previous = dict(utc_day=credit.utc_day(self.midnight-60), run_id=1, credits=700)
        self.assertEqual(credit.reserve(previous, previous, 2, self.midnight)['credits'], 49)

    def test_unknown_initial_spend_is_conservative(self):
        self.assertEqual(credit.reserve(None, None, 1, self.midnight)['credits'], 720)

    def test_reserve_80_and_stop_at_boundary(self):
        previous = dict(utc_day=credit.utc_day(self.midnight-60), run_id=1, credits=719)
        pending = credit.reserve(previous, None, 2, self.midnight-60)
        self.assertEqual(pending['credits'], 720)
        self.assertFalse(credit.can_request({'credits':719,'requests':2},
                                          dict(pending, request_limit=3), self.midnight-25))
        self.assertFalse(credit.can_request({'credits':720,'requests':2},
                                          dict(pending, request_limit=3), self.midnight-60))

    def test_same_or_older_run_cannot_reserve_again(self):
        previous = dict(utc_day=credit.utc_day(self.midnight), run_id=9, credits=241)
        for run in (8, 9):
            with self.assertRaises(ValueError):
                credit.reserve(previous, None, run, self.midnight+60)

    def test_usage_reconciles_monotonically(self):
        budget = {'credits':241}
        credit.reconcile_usage(budget, {'daily_usage':200,'plan_daily_limit':800})
        self.assertEqual(budget['credits'], 241)
        credit.reconcile_usage(budget, {'daily_usage':260,'plan_daily_limit':800})
        self.assertEqual(budget['credits'], 261)
