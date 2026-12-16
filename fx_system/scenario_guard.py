"""Pre-entry expiry, independent of position or exit management."""
from copy import deepcopy
import hashlib
import json
import math

KEY = 'expiry_v2'


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False,
                                     separators=(',', ':')).encode()).hexdigest()


def lineage(root, previous, cache, generation, receipt=None, reservation=None):
    from .private_runtime import git, PrivateGitError
    from .daily_credit import PATH
    head = git(root, 'rev-parse', 'HEAD')
    ledger = json.loads(git(root, 'show', head+':'+PATH))
    if reservation is not None and (reservation != ledger or
            git(root, 'diff', '--name-only', head, '--', PATH, 'data/latest.json', 'data/cache.json')):
        raise ValueError('reservation or checkpoint changed')
    if ledger['run_id'] != int(generation):
        raise ValueError('wrong reservation')
    def parent_of(commit):
        raw = git(root, 'cat-file', '-p', commit).split('\n\n', 1)[0]
        parents = [line[7:] for line in raw.splitlines() if line.startswith('parent ')]
        if len(parents) != 1:
            raise ValueError('unknown or ambiguous parent')
        return parents[0]

    def ensure_parent(commit):
        parent = parent_of(commit)
        try:
            git(root, 'cat-file', '-e', parent+'^{commit}')
        except PrivateGitError:
            git(root, 'fetch', '--no-tags', '--depth=1', 'origin', parent, timeout=30)
        return parent

    saved = head
    if receipt is not None:
        from .official_economic_collection import PATH as official, SCHEMA, LIMIT
        from .reserved_cache import checksum
        path = str(official)
        parent = ensure_parent(head)
        if not (root / official).is_file() or (root / official).is_symlink():
            raise ValueError("missing official reference")
        raw = (root / official).read_bytes()
        if not 0 < len(raw) <= LIMIT:
            raise ValueError('invalid official reference size')
        official_data = json.loads(raw)
        if (reservation is None or receipt != [parent, head, git(root, 'rev-parse', head+':'+path)]
                or git(root, 'show', '-s', '--format=%B', head) !=
                'Save optional economic calendar reference and original receipts'
                or git(root, 'diff', '--no-renames', '--name-only', parent, head).splitlines() != [path]
                or not git(root, 'ls-tree', head, '--', path).startswith('100644 blob ')
                or git(root, 'hash-object', path) != receipt[2]
                or official_data.get('schema') != SCHEMA
                or not isinstance(official_data.get('sources'), dict)
                or checksum((root/'data/cache.json').read_bytes()) != ledger.get('cache_sha256')):
            raise ValueError('invalid calendar boundary')
        saved = parent
    reserve = 'Reserve collection API credits'
    ny17 = {'Save NY17 history gap verification', 'Save verified initial NY17 history segments'}
    for depth in range(9):
        subject = git(root, 'show', '-s', '--format=%s', saved)
        if not depth and subject != reserve:
            raise ValueError('reservation parent unknown')
        if subject not in ny17 and subject != reserve:
            break
        if depth == 8:
            raise ValueError('unresolved checkpoint chain')
        parent = ensure_parent(saved)
        paths = git(root, 'diff', '--no-renames', '--name-only', parent, saved).splitlines()
        if subject == reserve:
            if paths != [PATH]:
                raise ValueError('unexpected reservation paths')
        elif not paths or any(not path.startswith('ny17-history/') for path in paths):
            raise ValueError('unexpected NY17 paths')
        if depth == 0 and reservation is not None:
            prior = json.loads(git(root, 'show', parent+':'+PATH))
            if (type(ledger['run_id']) is not int or ledger['run_id'] <= prior['run_id']
                    or prior.get('reservation_id') == ledger.get('reservation_id')
                    or not ledger.get('reservation_id') or 'settled' in ledger):
                raise ValueError('replayed reservation')
        saved = parent
    names = ['data/latest.json', 'data/cache.json']
    for obj, name in zip((previous, cache), names):
        if obj != json.loads(git(root, 'show', saved+':'+name)):
            raise ValueError('dirty checkpoint')
    return head, saved, parent_of(saved) if KEY in previous else None


def history(root, previous, cache, generation, receipt=None, reservation=None):
    from .private_runtime import git
    head, saved, parent = lineage(root, previous, cache, generation, receipt, reservation)
    source = json.loads(git(root, 'show', saved+':data/source.json'))
    if not parent or source['evaluated_at'] != previous['evaluated_at']:
        raise ValueError('missing or stale checkpoint')
    verify(previous, cache, parent, source['run_id'])
    return head


def event(audit, tf, frame, sign, correction, clock, status):
    t = frame['closed_at']
    step = {'h1':3600, 'm15':900, 'm5':300}[tf]
    if type(t) is not int or t <= 0 or t % step or t > clock:
        raise ValueError('invalid signal time')
    side = str(sign)
    old = audit['state'].get(side)
    sid = f"{audit['key']}/{side}/{tf}/{t}"
    opposite = 'below' if sign == 1 else 'above'
    crossing = (frame['span'].get('previous', {}).get('blue_position') == opposite
                and frame['span'].get('last', {}).get('blue_position') == ('above' if sign == 1 else 'below'))
    if 'sb_context' in frame and not correction:
        crossing = frame['sb_phase'] in ('resume', 'breakout')
    item = dict(id=sid, signal=t, available=clock, closed=clock,
                basis=[tf, 'recovery' if correction else 'trend'], audited=t)
    audit.update(item=item, side=side, prior=old, crossing=crossing, step=step)
    if status == 'stopped':
        stop = frame['reaction_low' if sign == 1 else 'reaction_high'] if correction or 'sb_context' in frame else frame['span']['last']['blue']
        expire(audit, stop, t)


def expire(audit, stop, through):
    old, item = audit['prior'], audit['item']
    if not math.isfinite(stop) or stop <= 0:
        raise ValueError('invalid stop')
    if old:
        if item['closed'] < old['closed']:
            raise ValueError('clock regression')
        if item['signal'] == old.get('resumed') and item['id'] != old.get('resumed_id'):
            raise ValueError('ambiguous resumed timeframe')
        if item['signal'] < old.get('resumed', old['signal']):
            return
        if item['signal'] == old['signal']:
            if item['id'] != old['id'] or item['basis'] != old['basis']:
                raise ValueError('conflicting signal')
            return
        if item['closed'] == old['closed']:
            raise ValueError('conflicting update')
        if item['signal'] <= old['closed']:
            return
    audit['state'][audit['side']] = dict(item, stop=stop, audited=through)


def _hold(audit, reason):
    audit['hold_reason'] = reason
    return 'hold'


def guard(audit, sign, stop):
    audit.pop('hold_reason', None)
    old, item = audit['prior'], audit['item']
    t, clock = item['signal'], item['closed']
    if old and (t <= old['closed'] or item['id'] == old['id']):
        return 'invalid'
    if old:
        if t == old.get('resumed') and item['id'] != old.get('resumed_id'):
            return _hold(audit, 'timeframe_conflict')
        if t < old.get('resumed', 0):
            return 'invalid'
        if 'resumed' not in old and not (audit['crossing'] and t-audit['step'] >= old['closed']):
            return _hold(audit, 'reentry_pending')
    if not math.isfinite(stop) or stop <= 0:
        return _hold(audit, 'invalid_stop')
    for stamp in range(t, clock//300*300, 300):
        b = audit['bars'].get(stamp)
        if (not b or not all(math.isfinite(v) for v in b)
                or not 0 < b[3] <= min(b[1], b[4]) <= max(b[1], b[4]) <= b[2]):
            return _hold(audit, 'm5_path')
        if b[3] <= stop if sign == 1 else b[2] >= stop:
            expire(audit, stop, stamp+300)
            return 'invalid'
    if old:
        prior = old.get('resumed')
        old.update(resumed=t, resumed_id=item['id'])
        return 'reentry' if prior is None else 'ready'
    return 'ready'


def apply(snapshot, cache, previous, generation, parent):
    from .murphy_profile import refresh, selected
    from .monitor_pairs import PAIR_KEYS
    out = snapshot['scheduled_outlook']
    clock = snapshot['evaluated_at']
    universe = {(p, s) for p in PAIR_KEYS for s in ('daytrade', 'swing')}
    for view in (previous['scheduled_outlook'], out):
        rows = view['strategy_assessments']
        if len(rows) != 32 or {(r['pair'],r['strategy']) for r in rows} != universe:
            raise ValueError('incomplete generation')
    if not parent or clock <= previous['evaluated_at']:
        raise ValueError('stale checkpoint')
    old = previous[KEY]
    if (not previous['expiry_required'] or old['clock'] != previous['evaluated_at']
            or digest(old) != cache['_'+KEY] or int(generation) <= old['generation']):
        raise ValueError('checkpoint mismatch')
    expired = deepcopy(old['expired'])
    fingerprint = digest([[r['pair'], r['strategy'], r['murphy_inputs']] for r in rows] +
                         [[pair, data.get('m5', [])] for pair,data in sorted(cache.items())
                          if pair in snapshot.get('pairs', {}) or pair in {r['pair'] for r in rows}])
    for r in rows:
        key = r['pair']+'/'+r['strategy']
        state = expired.get(key, {})
        bars = {}
        for b in cache.get(r['pair'], {}).get('m5', []):
            stamp = b.get('timestamp')
            if type(stamp) != int or stamp+300 > clock:
                continue
            if stamp in bars:
                bars = {}
                break
            v = [b.get(i) for i in ('timestamp','open','high','low','close')]
            if all(type(x) in (int,float) for x in v):
                bars[stamp] = v
        audit = dict(key=key, state=state, bars=bars)
        r.pop(KEY, None)
        refresh(r, audit=audit)
        if state:
            expired[key] = state
    by_key = {(r['pair'], r['strategy']): r for r in rows}
    for row in out['rows']:
        for st in row['strategy_assessments']:
            row['strategy_assessments'][st] = by_key[row['pair'], st]
    out['grade_counts'] = {g:sum(r['grade']==g for r in rows) for g in 'ABCD'}
    picks = [dict(pair=r['pair'], strategy=r['strategy'], direction=r['direction'],
                  priority=r['price_plan']['status'], timing_assessment=r['price_plan']['status'],
                  next_check=r['entry_condition']) for r in selected(out)]
    out.update(strategy_candidates=picks, strategy_candidate_count=len(picks))
    if 'pair_context_version' in out:
        from .pair_market_context import build
        out['pair_market_context'] = build(rows,clock,version=out['pair_context_version'])
    checkpoint = dict(clock=clock, generation=int(generation), parent=parent,
                      inputs=fingerprint, expired=expired, outlook=digest(out))
    snapshot['expiry_required'] = True
    snapshot[KEY] = checkpoint
    cache['_'+KEY] = digest(checkpoint)
    return checkpoint


def verify(snapshot, cache, parent, generation):
    from .murphy_profile import selected
    state = snapshot[KEY]
    out = snapshot['scheduled_outlook']
    if (snapshot['expiry_required'] is not True or state['clock'] != snapshot['evaluated_at']
            or digest(state) != cache['_'+KEY] or state['parent'] != parent
            or state['generation'] != int(generation) or state['outlook'] != digest(out)
            or [(r['pair'], r['strategy']) for r in selected(out)] != [
                (r['pair'], r['strategy']) for r in out['strategy_candidates']]):
        raise ValueError('unverified generation')
