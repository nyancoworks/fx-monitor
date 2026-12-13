"""Run trusted collection stages with their output confined to private storage.

This module never enables or schedules collection. The owner must first verify
the private data migration and explicitly enable the existing collection time.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

CODE_ROOT = Path(__file__).resolve().parents[1]
DATA_REPOSITORY = 'nyancoworks/fx-monitor-data'
CODE_REPOSITORY = 'nyancoworks/fx-monitor'
STAGES = ('restore', 'refresh', 'archive', 'annotate', 'validate', 'snapshot', 'history', 'backtest')
MAX_LOG_BYTES = 32 * 1024 * 1024


def private_root(value):
    path = Path(value)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError('private checkout path required')
    root = path.resolve()
    if root.is_relative_to(CODE_ROOT) or CODE_ROOT.is_relative_to(root):
        raise ValueError('code and private data checkouts must be separate')
    if not (root / '.git').exists():
        raise ValueError('private data Git checkout required')
    return root


class PrivateGitError(ValueError):
    def __init__(self, operation, reason):
        super().__init__('private data Git operation failed')
        self.operation = operation
        self.reason = reason


def git(root, *args, timeout=None):
    operation = args[0] if args[0] != '-c' else 'commit'
    try:
        result = subprocess.run(['git', '-C', str(root), *args], capture_output=True,
                                timeout=timeout if timeout is not None else (120 if operation == 'push' else 30))
    except subprocess.TimeoutExpired:
        raise PrivateGitError(operation, 'git_timeout') from None
    except OSError:
        raise PrivateGitError(operation, 'git_unavailable') from None
    if result.returncode:
        raise PrivateGitError(operation, 'git_rejected')
    return result.stdout.decode().strip()


def push_snapshot(root, *, deadline=None, recovery=None):
    expected = git(root, 'rev-parse', 'HEAD')
    timeout = None
    if deadline is not None:
        remaining = deadline - time.time()
        if remaining <= 0:
            raise PrivateGitError('push', 'partial_delivery_deadline_elapsed')
        timeout = min(120, remaining)
    try:
        args = ('push', 'origin', 'HEAD:refs/heads/main')
        if timeout is None:
            git(root, *args)
        else:
            git(root, *args, timeout=timeout)
    except PrivateGitError as failure:
        if failure.operation == 'push' and failure.reason == 'git_rejected' and recovery:
            recover_snapshot(root, expected, deadline, recovery)
            return
        if failure.operation != 'push' or failure.reason != 'git_timeout':
            raise
        # A server may accept the commit before the client times out. Verify
        # exactly that commit; never repeat a write or accept an older save.
        remote = git(root, 'ls-remote', '--refs', 'origin', 'refs/heads/main')
        if remote != expected + '\trefs/heads/main':
            raise failure


def recover_snapshot(root, snapshot, deadline, context):
    base, target, manifest = context
    deadline = deadline if deadline is not None else target
    remote = None
    outcome = 'blocked'
    try:
        if deadline is None or deadline <= time.time():
            raise PrivateGitError('push', 'recovery_deadline')
        git(root, 'fetch', '--no-tags', 'origin', 'refs/heads/main',
            timeout=min(30, deadline-time.time()))
        remote = git(root, 'rev-parse', 'FETCH_HEAD')
        if remote == base:
            raise PrivateGitError('push', 'no_remote_advance')
        git(root, 'merge-base', '--is-ancestor', base, remote)
        chain = git(root, 'rev-list', '--parents', f'{base}..{remote}').splitlines()
        if not chain or len(chain) > 16:
            raise PrivateGitError('push', 'unexpected_lineage')
        for line in chain:
            parts = line.split()
            if len(parts) != 2:
                raise PrivateGitError('push', 'unexpected_lineage')
            commit, parent = parts
            paths = git(root, 'diff', '--name-only', '--no-renames', parent, commit).splitlines()
            if not paths or any(not path.startswith('research/') and path != 'work-latest.json'
                                for path in paths):
                raise PrivateGitError('push', 'production_or_unknown_change')
        if deadline <= time.time():
            raise PrivateGitError('push', 'recovery_deadline')
        # Reparent the exact validated production delta without importing the
        # original checkout's research tree or touching its working files.
        for path, blob in manifest.items():
            if git(root, 'rev-parse', f'{snapshot}:{path}') != blob:
                raise PrivateGitError('push', 'snapshot_identity_mismatch')
        git(root, 'reset', '--keep', remote)
        git(root, '-c', 'user.name=github-actions[bot]', '-c',
            'user.email=41898286+github-actions[bot]@users.noreply.github.com',
            'cherry-pick', snapshot)
        restored = git(root, 'rev-parse', 'HEAD')
        for path, blob in manifest.items():
            if git(root, 'rev-parse', f'{restored}:{path}') != blob:
                raise PrivateGitError('push', 'snapshot_identity_mismatch')
        if (git(root, 'diff', '--raw', '--no-abbrev', base, snapshot)
                != git(root, 'diff', '--raw', '--no-abbrev', remote, restored)):
            raise PrivateGitError('push', 'snapshot_delta_mismatch')
        outcome = 'retry_failed'
        push_snapshot(root, deadline=deadline)
        outcome = 'recovered'
    except PrivateGitError as failure:
        outcome = failure.reason if outcome == 'blocked' else outcome
        raise PrivateGitError('push', 'git_rejected') from None
    finally:
        print('FX_SNAPSHOT_RECOVERY ' + json.dumps({
            'base':base, 'remote':remote, 'target':target,
            'failure':'git_rejected', 'result':outcome}, sort_keys=True), flush=True)


def reserve_collection_credit(root, run_id):
    from uuid import uuid4
    from .daily_credit import PATH, reserve
    path = root / PATH
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError('unsafe credit ledger path')
    previous = json.loads(path.read_bytes()) if path.exists() else None
    from .reserved_cache import read
    now = time.time()
    if git(root, 'status', '--porcelain', '--', PATH, 'data/cache.json'):
        raise ValueError('uncommitted credit inputs')
    cache, fingerprint = read(root/'data/cache.json', previous, now)
    if previous is None and cache:
        raise ValueError('missing credit history')
    ledger = reserve(previous, cache.get('_api_budget'), int(run_id), now)
    ledger['cache_sha256'] = fingerprint
    # Two checkouts of the same run must not create identical Git commits.
    ledger['reservation_id'] = uuid4().hex
    if previous and ledger['reservation_id'] == previous['reservation_id']:
        raise ValueError('duplicate reservation identifier')
    path.write_text(json.dumps(ledger, sort_keys=True)+'\n')
    if git(root, 'diff', '--cached', '--name-only'):
        raise ValueError('unexpected staged files before credit reservation')
    git(root, 'add', '--', PATH)
    git(root, '-c', 'user.name=github-actions[bot]', '-c',
        'user.email=41898286+github-actions[bot]@users.noreply.github.com',
        'commit', '-m', 'Reserve collection API credits')
    push_snapshot(root)
    return ledger


def verify_ready(root):
    # Fixed destination: a caller cannot route data to an arbitrary public repo.
    from .acceptance_target import enabled, verify_remote
    if enabled():
        verify_remote(root, git)
    else:
        remote = git(root, 'remote', 'get-url', 'origin')
        if not re.fullmatch(r'(?:https://github\.com/|git@github\.com:)' +
                            re.escape(DATA_REPOSITORY) + r'(?:\.git)?', remote):
            raise ValueError('unexpected private data destination')
    marker = root / 'migration/READY.json'
    if marker.is_symlink():
        raise ValueError('migration marker must not be a symlink')
    state = json.loads(marker.read_bytes())
    if (state.get('data_repository') != DATA_REPOSITORY or
            state.get('source_bytes_verified') is not True or
            state.get('ny17_full_restore_verified') is not True or
            state.get('canonical32_verified') is not True):
        raise ValueError('private migration is not verified')
    for name in ('data/cache.json', 'data/latest.json', 'evidence/issue43-h1-originals'):
        path = root / name
        if not path.exists() or not path.resolve().is_relative_to(root):
            raise ValueError('private source data is incomplete')


def run_private(command, *, root, log, env, timeout=720):
    if log.is_symlink() or not log.resolve().is_relative_to(root):
        raise ValueError('diagnostic log must remain in private storage')
    result = subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=timeout)
    output = result.stdout + b'\n' + result.stderr
    # Redact configured credentials before retaining even private diagnostic logs.
    for name, value in env.items():
        if value and len(value) >= 6 and (name.endswith('_TOKEN') or name.endswith('_KEY')):
            output = output.replace(value.encode(), b'[REDACTED]')
    if len(output) > MAX_LOG_BYTES:
        output = b'Private diagnostic output exceeded the configured limit.\n'
    log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    log.write_bytes(output)
    log.chmod(0o600)
    return result.returncode


def prepare_optional_calendar(root, run_id, env):
    """Optional provider failure must not stop the existing FX refresh."""
    from .economic_calendar_collection import collection_enabled
    from .official_economic_collection import prepare
    try:
        enabled = collection_enabled(root)
    except Exception:
        return env
    if not enabled:
        return env
    env = {**env, 'FX_ECONOMIC_CALENDAR_SAVED_ENABLED': 'true',
           'FX_OFFICIAL_ECONOMIC_ENABLED': 'true'}
    try:
        prepare(root)
    except Exception:
        env['FX_OFFICIAL_ECONOMIC_REFRESH_FAILED'] = 'true'
    return env


def command(stage, root, run_id, source_commit):
    base = [sys.executable, '-m']
    archive = root / '.private-ny17'
    archive_module = 'fx_system.ny17_storage.transport'
    logs = root / '.private-run' / run_id
    commands = {
        'restore': base + [archive_module, 'restore', '--directory', str(archive), '--continuous'],
        'refresh': base + ['fx_system.main'],
        'archive': base + [archive_module, 'publish', '--directory', str(archive), '--continuous'],
        'validate': base + ['fx_system.validate_snapshot'],
        'backtest': base + ['fx_system.backtest_persistence', '--state', str(root)],
        'history': base + ['diagnostics.monitoring_result_git_store', '--repo', str(root),
                          '--snapshot', str(root/'data/latest.json'), '--source-run-id', run_id,
                          '--source-commit', source_commit, '--source-repository', CODE_REPOSITORY],
    }
    if stage == 'annotate':
        def outcome(name):
            path = logs / (name + '.status.json')
            return 'success' if path.exists() and json.loads(path.read_bytes())['returncode'] == 0 else 'failure'
        return base + ['fx_system.ny_archive_status', '--snapshot', str(root/'data/latest.json'),
                       '--restore-result', str(logs/'restore.stdout.json'),
                       '--save-result', str(logs/'archive.stdout.json'),
                       '--restore-outcome', outcome('restore'), '--save-outcome', outcome('archive')]
    return commands[stage]



def repository_size_kib():
    token = os.getenv('FX_DATA_REPO_TOKEN')
    if not token:
        return None
    from .acceptance_target import enabled
    if enabled():
        return None
    import requests
    try:
        response = requests.get('https://api.github.com/repos/' + DATA_REPOSITORY,
                                headers={'Authorization': 'Bearer ' + token},
                                timeout=(3, 5), allow_redirects=False)
        if response.status_code == 200:
            info = response.json()
            if (info.get('full_name') == DATA_REPOSITORY and info.get('private') is True
                    and type(info.get('size')) is int and info['size'] >= 0):
                return info['size']
    except (requests.RequestException, ValueError, AttributeError):
        pass
    return None


def save_snapshot(root, run_id, source_commit):
    from .strength_export import build_strength_export
    from .strategy_report_export import build_strategy_report_export
    from .run_diagnostics import LIMIT, build_diagnostics, independent_sb_counts
    from .delivery_bundle import PATH as BUNDLE_PATH, build_bundle, encode_bundle
    snapshot_bytes = (root/'data/latest.json').read_bytes()
    snapshot = json.loads(snapshot_bytes)
    old = json.loads(git(root, 'show', 'HEAD:data/latest.json'))
    if snapshot['generated_at'] <= old.get('generated_at', 0):
        raise ValueError('snapshot did not advance; preserve existing data')
    source = {'source_repository': CODE_REPOSITORY, 'source_commit': source_commit,
              'run_id': int(run_id), 'evaluated_at': snapshot['evaluated_at']}
    for name in ('data/source.json', 'data/currency-strength.json', 'data/run-diagnostics.json',
                 'data/strategy-report.json', 'data/scenario-continuity.json', 'data/report-slot.json',
                 'data/task-report.json', 'data/delivery-report.json', BUNDLE_PATH):
        path = root/name
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError('private derived file path invalid')
    compact = build_strength_export(snapshot_bytes, source)
    strategy_report = build_strategy_report_export(snapshot_bytes, source)
    from .report_slot import build_slot
    start_path = root/'.private-run'/run_id/'collection-start.json'
    if start_path.is_symlink() or not start_path.resolve().is_relative_to(root):
        raise ValueError('collection start evidence must remain private')
    start = None
    if start_path.exists() and start_path.stat().st_size <= 4096:
        try:
            start = json.loads(start_path.read_bytes())
        except (ValueError, OSError):
            pass
    slot = build_slot(start, source, strategy_report['snapshot_git_blob_sha'])
    (root/'data/report-slot.json').write_text(json.dumps(slot,sort_keys=True)+'\n')
    (root/'data/report-slot.json').chmod(0o600)
    from .scenario_continuity import build_continuity
    previous_bundle=previous_source=previous_blob=None
    try:
        previous_bundle=json.loads(git(root,'show','HEAD:data/strategy-report.json'))
        previous_source=json.loads(git(root,'show','HEAD:data/source.json'))
        previous_blob=git(root,'rev-parse','HEAD:data/latest.json')
    except Exception:
        pass
    continuity=build_continuity(strategy_report,source,strategy_report['snapshot_git_blob_sha'],
                                previous_bundle,previous_source,previous_blob,
                                current_snapshot_bytes=snapshot_bytes)
    if continuity['status']=='saved':
        continuity['previous_data_commit']=git(root,'log','-1','--format=%H','--','data/source.json')
    (root/'data/scenario-continuity.json').write_text(json.dumps(continuity,ensure_ascii=False,sort_keys=True)+'\n')
    (root/'data/scenario-continuity.json').chmod(0o600)
    from .task_report import build_delivery_report, build_task_report
    swing_records = {row['pair']: row for row in
                    (snapshot.get('scheduled_outlook') or {}).get('strategy_assessments', [])
                    if row.get('strategy') == 'swing' and row.get('daily_swing_version') == 1}
    task_report = build_task_report(strategy_report, compact, slot, continuity, swing_records,
                                    outlook=snapshot.get('scheduled_outlook'))
    # Save a bounded diagnostic view in the same private Git push.
    # The public stage log and monitoring assessment stay unchanged. A new run
    # with no report is explicitly unavailable, never a prior run's success.
    logs = root/'.private-run'/run_id
    report = ''; returncode = None
    for path in (logs/'validate.log', logs/'validate.status.json'):
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError('validation diagnostic must remain private')
    if (logs/'validate.log').exists():
        report = (logs/'validate.log').read_text(errors='replace')
    if (logs/'validate.status.json').exists():
        returncode = json.loads((logs/'validate.status.json').read_bytes()).get('returncode')
    diagnostic = build_diagnostics(snapshot_bytes, source, validation_log=report,
                                   returncode=returncode, env=os.environ)
    diagnostic_view = json.loads(diagnostic)
    evidence_paths = []
    isolated = diagnostic_view['validation'].get('isolated_pairs', {})
    if diagnostic_view['validation']['passed']:
        from .evaluation_evidence import write_evidence
        try:
            evidence_paths, evidence = write_evidence(
                root, snapshot, source, strategy_report['snapshot_git_blob_sha'],
                isolated_pairs=isolated)
        except (ValueError, KeyError, TypeError, OSError):
            evidence = {'status': 'unavailable'}
    else:
        evidence = {'status': 'snapshot_unverified'}
    diagnostic_view['evaluation_evidence'] = evidence
    try:
        sizes = dict(line.split(': ', 1) for line in git(root, 'count-objects', '-v').splitlines()
                     if ': ' in line)
        diagnostic_view['git_checkout'] = {
            'object_storage_kib': int(sizes['size']) + int(sizes['size-pack']),
            'shallow': git(root, 'rev-parse', '--is-shallow-repository') == 'true'}
    except (PrivateGitError, KeyError, ValueError):
        pass
    diagnostic_view['git_repository_size_kib'] = repository_size_kib()
    diagnostic = json.dumps(diagnostic_view, sort_keys=True).encode()
    if counts := independent_sb_counts(snapshot):
        diagnostic_view['sb_observation_v1'] = counts
        enriched = json.dumps(diagnostic_view, sort_keys=True).encode()
        if len(enriched) <= LIMIT:
            diagnostic = enriched

    (root/'data/run-diagnostics.json').write_bytes(diagnostic)
    (root/'data/run-diagnostics.json').chmod(0o600)
    if isolated:
        task_report['isolated_pairs'] = sorted(isolated)
        if task_report['status'] == 'saved':
            names = '、'.join(pair[:3]+'/'+pair[3:] for pair in sorted(isolated))
            header, _, remainder = task_report['report_text'].partition('\n')
            task_report['report_text'] = (
                f'{header}\n\n**一部評価保留** {names}（必須足欠損）。候補順位は正常ペア内。'
                f'継続監視は該当ペアを保留。通貨強弱は検証済みH1を使用。\n{remainder}')
    (root/'data/task-report.json').write_text(
        json.dumps(task_report, ensure_ascii=False, sort_keys=True, allow_nan=False)+'\n')
    (root/'data/task-report.json').chmod(0o600)
    delivery = build_delivery_report(task_report, json.loads(diagnostic), now=int(time.time()))
    from .delivery_evidence import encode_summary, summarize
    summary_path = root/'data/delivery-evidence.json'
    if summary_path.is_symlink() or not summary_path.resolve().is_relative_to(root):
        raise ValueError('delivery evidence must remain private')
    shard = None
    if evidence_paths:
        try:
            shard = json.loads((root/evidence_paths[0]).read_bytes())
        except (ValueError, OSError):
            pass
    summary = summarize(shard, delivery)
    if isolated and delivery['status'] == 'saved' and summary['status'] != 'saved':
        delivery.update(status='unavailable', report_text=None)
        delivery.pop('isolated_pairs', None)
        summary = summarize(shard, delivery)
    summary_path.write_text(encode_summary(summary), encoding='utf-8')
    summary_path.chmod(0o600)
    delivery_path = root/'data/delivery-report.json'
    delivery_path.write_text(json.dumps(delivery, ensure_ascii=False, sort_keys=True) + '\n')
    delivery_path.chmod(0o600)
    bundle_path = root/BUNDLE_PATH
    bundle_path.write_text(encode_bundle(build_bundle(delivery, summary)), encoding='utf-8')
    bundle_path.chmod(0o600)
    (root/'data/source.json').write_text(json.dumps(source, sort_keys=True) + '\n')
    (root/'data/currency-strength.json').write_text(json.dumps(compact, ensure_ascii=False, sort_keys=True,
                                                           allow_nan=False) + '\n')
    (root/'data/strategy-report.json').write_text(json.dumps(strategy_report, ensure_ascii=False,
                                                          sort_keys=True, allow_nan=False) + '\n')
    (root/'data/strategy-report.json').chmod(0o600)
    # One private research copy from the already restored H1 archive. It is
    # independent of the canonical judgment and adds no provider request.
    history_path = root/'data/time-history.json'
    if history_path.is_symlink() or not history_path.resolve().is_relative_to(root):
        raise ValueError('private history research path invalid')
    if not history_path.exists():
        try:
            from .research_time_history import build as build_time_history
            history = build_time_history(root/'.private-ny17',
                                         source['evaluated_at'])
            history_path.write_text(json.dumps(history, ensure_ascii=False,
                                               sort_keys=True, allow_nan=False) + '\n')
            history_path.chmod(0o600)
        except (ValueError, KeyError, TypeError, OSError, OverflowError):
            pass  # Research availability cannot block an otherwise valid save.
    staged_paths = ['data/cache.json', 'data/latest.json', 'data/source.json',
                    'data/currency-strength.json', 'data/run-diagnostics.json',
                    'data/strategy-report.json', 'data/scenario-continuity.json',
                    'data/report-slot.json', 'data/task-report.json', 'data/delivery-report.json',
                    'data/delivery-evidence.json', BUNDLE_PATH]
    if history_path.exists():
        staged_paths.append('data/time-history.json')
    staged_paths.extend(evidence_paths)
    from .daily_credit import PATH as CREDIT_PATH
    ledger_path = root / CREDIT_PATH
    if 'reserved_cache' in snapshot and not ledger_path.exists():
        raise ValueError('reservation disappeared')
    if ledger_path.exists():
        if ledger_path.is_symlink() or not ledger_path.resolve().is_relative_to(root):
            raise ValueError('unsafe credit ledger path')
        ledger = json.loads(ledger_path.read_bytes())
        budget = snapshot['api_budget']
        if ledger['run_id'] != int(run_id) or ledger['utc_day'] != budget['utc_day']:
            raise ValueError('snapshot credit reservation mismatch')
        if type(budget['credits']) is not int or budget['credits'] < ledger['baseline']:
            raise ValueError('snapshot credit counter regressed')
        from .reserved_cache import verify_pair
        if ledger != json.loads(git(root, 'show', 'HEAD:'+CREDIT_PATH)):
            raise ValueError('reservation changed')
        verify_pair(snapshot, (root/'data/cache.json').read_bytes(), ledger)
        ledger.update(credits=budget['credits'], settled=True,
                      cache_sha256=snapshot['reserved_cache'][1])
        ledger_path.write_text(json.dumps(ledger, sort_keys=True)+'\n')
        staged_paths.append(CREDIT_PATH)
    base = git(root, 'rev-parse', 'HEAD')
    git(root, 'add', '--', *staged_paths)
    staged = git(root, 'diff', '--cached', '--name-only').splitlines()
    if not set(staged) <= set(staged_paths):
        raise ValueError('unexpected staged private files')
    git(root, '-c', 'user.name=github-actions[bot]', '-c',
        'user.email=41898286+github-actions[bot]@users.noreply.github.com',
        'commit', '-m', 'Save scheduled FX observations')
    target = delivery['target_scheduled_for']
    head = git(root, 'rev-parse', 'HEAD')
    if 'reserved_cache' in snapshot:
        if (git(root, 'rev-parse', head+'^') != base
                or git(root, 'rev-parse', head+':data/latest.json') != git(root, 'hash-object', 'data/latest.json')
                or git(root, 'rev-parse', head+':data/cache.json') != git(root, 'hash-object', 'data/cache.json')
                or json.loads(git(root, 'show', head+':'+CREDIT_PATH)) != ledger
                or (root/'data/latest.json').read_bytes() != snapshot_bytes):
            raise ValueError('unsealed reservation commit')
        verify_pair(snapshot, (root/'data/cache.json').read_bytes(),
                    json.loads(git(root, 'show', base+':'+CREDIT_PATH)))
    manifest = {path: git(root, 'rev-parse', f'{head}:{path}') for path in staged}
    push_snapshot(root, deadline=target if delivery.get('isolated_pairs') else None,
                  recovery=(base, target, manifest))
    # Reuse the acknowledged snapshot push; long-term storage must not add a
    # second remote read just to establish which input was already saved.
    receipt = root/'.private-run'/run_id/'snapshot.receipt.json'
    if receipt.is_symlink() or not receipt.resolve().is_relative_to(root):
        raise ValueError('snapshot receipt must remain private')
    receipt.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    receipt.write_text(json.dumps({'data_commit':git(root,'rev-parse','HEAD'),
                                  'cache_blob':git(root,'rev-parse','HEAD:data/cache.json'),
                                  **source}, sort_keys=True))
    receipt.chmod(0o600)


def read_offline_start(root):
    from .acceptance_replay import read
    return read(root, 'clock.json')['observed_started_at']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=STAGES)
    parser.add_argument('--state', required=True)
    args = parser.parse_args()
    # The only public output is a fixed stage identifier and a status.
    try:
        run_id = os.environ['GITHUB_RUN_ID']
        commit = os.environ['GITHUB_SHA']
        from .acceptance_target import enabled, offline_environment, verify_identity
        if (not run_id.isdigit() or not re.fullmatch('[0-9a-f]{40}', commit) or
                not verify_identity(os.environ.get('GITHUB_REPOSITORY'), os.environ.get('GITHUB_REF'))):
            raise ValueError('trusted code run identity required')
        root = private_root(args.state)
        verify_ready(root)
        environment = offline_environment(os.environ) if enabled() else os.environ
        env = {**environment, 'FX_DATA_ROOT': str(root), 'PYTHONPATH': str(CODE_ROOT),
               # Archive transport uses commit-tree, which needs both identities.
               # Checkout credentials do not configure Git author/committer data.
               'GIT_AUTHOR_NAME': 'github-actions[bot]',
               'GIT_AUTHOR_EMAIL': '41898286+github-actions[bot]@users.noreply.github.com',
               'GIT_COMMITTER_NAME': 'github-actions[bot]',
               'GIT_COMMITTER_EMAIL': '41898286+github-actions[bot]@users.noreply.github.com',
               'FX_NY17_MODE': 'adopt', 'FX_NY17_EVIDENCE_PROFILE': 'custom_ny17_observed_h1_v1',
               'FX_NY17_ARCHIVE_DIR': str(root/'.private-ny17'),
               'FX_NEW_PAIR_H1_BOOTSTRAP': '1',
               'FX_H1_EVIDENCE_DIR': str(root/'.private-run'/run_id/'h1-evidence')}
        logs = root/'.private-run'/run_id
        if args.stage == 'restore':
            marker = logs/'collection-start.json'
            if marker.is_symlink() or not marker.resolve().is_relative_to(root):
                raise ValueError('collection start path invalid')
            logs.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Capture once, before collection. Never derive the slot from a
            # later saved/evaluation clock or overwrite a previous observation.
            if not marker.exists():
                with marker.open('x') as stream:
                    json.dump({'run_id':int(run_id),'source_commit':commit,
                        'repository':CODE_REPOSITORY,'observed_started_at':(read_offline_start(root) if enabled() else int(time.time())),
                        'run_attempt':int(os.environ.get('GITHUB_RUN_ATTEMPT','0')),
                        'event':os.environ.get('GITHUB_EVENT_NAME')},stream)
                marker.chmod(0o600)
        if args.stage == 'refresh' and not enabled():
            from .report_slot import build_slot
            env['FX_CREDIT_RESERVATION'] = json.dumps(reserve_collection_credit(root, run_id))
            env = prepare_optional_calendar(root, run_id, env)
            env.pop('FX_COLLECTION_TARGET', None)
            marker = logs/'collection-start.json'
            if not marker.is_symlink() and marker.resolve().is_relative_to(root):
                try:
                    start = json.loads(marker.read_bytes()) if marker.stat().st_size <= 4096 else None
                except (OSError, ValueError):
                    start = None
                clock = int(time.time())
                slot = build_slot(start, {'run_id': int(run_id), 'source_commit': commit,
                                  'source_repository': CODE_REPOSITORY, 'evaluated_at': clock}, '0'*40)
                if slot['status'] == 'assigned':
                    env['FX_COLLECTION_TARGET'] = str(slot['target_scheduled_for'])
        if enabled():
            from .acceptance_replay import read
            clock = read(root, 'clock.json')
            env.update(FX_ACCEPTANCE_CLOCK=str(clock['evaluated_at']),
                       FX_ECONOMIC_CALENDAR_SAVED_ENABLED='true',
                       FX_ECONOMIC_CALENDAR_COLLECTION_STATUS=clock['calendar_status'])
        if args.stage == 'snapshot':
            save_snapshot(root, run_id, commit)
            rc = 0
        else:
            stage_command = command(args.stage, root, run_id, commit)
            if enabled() and args.stage == 'refresh':
                stage_command = [sys.executable, '-m', 'fx_system.acceptance_replay']
            if enabled() and args.stage == 'history':
                stage_command.append('--allow-create')
            rc = run_private(stage_command, root=root,
                             log=logs/(args.stage+'.log'), env=env)
        logs.mkdir(parents=True, exist_ok=True, mode=0o700)
        (logs/(args.stage+'.status.json')).write_text(json.dumps({'returncode': rc}))
        if args.stage == 'history' and rc != 0:
            # Only fixed classifications leave private storage, never messages,
            # command arguments, remote URLs or captured stderr.
            reason = operation = 'unclassified'
            try:
                failure = json.loads((logs/'history.log').read_text().strip())
                if failure.get('reason') in ('git_timeout', 'git_unavailable', 'git_rejected', 'git_output_limit'):
                    reason = failure['reason']
                if failure.get('operation') in ('fetch', 'ls-remote', 'show', 'push', 'mktree', 'commit-tree', 'hash-object', 'rev-parse', 'ls-tree', 'cat-file', 'config'):
                    operation = failure['operation']
            except (ValueError, OSError, AttributeError):
                pass
            print('FX_HISTORY_FAILURE ' + json.dumps({'reason': reason, 'operation': operation}, sort_keys=True))
        if args.stage == 'backtest' and rc != 0:
            from .backtest_failure import safe_failure_line
            print(safe_failure_line((logs/'backtest.log').read_text(errors='replace')))
        if args.stage == 'backtest' and rc == 0:
            # Fixed, price-free operational counters are reviewable after a
            # runner is discarded. Full inputs/results remain private.
            summary = json.loads((logs/'backtest-result.json').read_bytes())['result']
            counters = {key:summary[key] for key in ('requests','used_bytes','added')}
            counters['revision_conflicts']=summary.get('revision_conflicts',0)
            if any(type(value) is not int or value < 0 for value in counters.values()):
                raise ValueError('invalid backtest counters')
            if counters['requests'] > 64 or counters['used_bytes'] > 1024**3:
                raise ValueError('backtest storage exceeded approved budget')
            print('FX_BACKTEST_STORAGE ' + json.dumps(counters, sort_keys=True))
        if args.stage in ('restore', 'archive') and rc == 0:
            # Commands emit a single JSON object; stderr must not be mixed into it.
            text = (logs/(args.stage+'.log')).read_text().strip()
            # The transport emits a fixed capacity warning on stderr. The private
            # capture combines streams, so remove only that exact known line.
            warning = "::warning::NY17 archive at 75 percent capacity; review lossless retention before hard limit"
            text = "\n".join(line for line in text.splitlines() if line != warning).strip()
            value = json.loads(text)
            expected = {'restored'} if args.stage == 'restore' else {'persisted', 'unchanged'}
            if value.get('status') not in expected:
                raise ValueError('archive persistence not verified')
            (logs/(args.stage+'.stdout.json')).write_text(json.dumps(value))
    except Exception as failure:
        if isinstance(failure, PrivateGitError):
            operation = failure.operation if failure.operation in {
                'remote', 'show', 'rev-parse', 'add', 'diff', 'commit', 'push', 'ls-remote'
            } else 'other'
            reason = failure.reason if failure.reason in {
                'git_timeout', 'git_unavailable', 'git_rejected'
            } else 'other'
            print('FX_PRIVATE_GIT_FAILURE ' + json.dumps({
                'operation': operation, 'reason': reason}, sort_keys=True))
        print('FX_STAGE ' + args.stage + ' failed; private diagnostics retained when available')
        return 1
    print('FX_STAGE ' + args.stage + (' success' if rc == 0 else ' failed'))
    return 0 if rc == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main())
