"""Private, append-only research evidence written with the existing snapshot."""
import hashlib
import json
from datetime import datetime, timezone

from .gap_recovery import open_slot
from .monitor_pairs import PAIRS
from .murphy_shadow_entry import candidates
from .murphy_exit_research import MAIN, RULES, context, signal_observation

PREFIX = 'data/evaluation-evidence'
VERSION = 'murphy_exit_research_v1'


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def write_evidence(root, snapshot, source, blob):
    clock = source['evaluated_at']
    key_path = f'{PREFIX}/state.json'
    directory = root / PREFIX
    state_path = root / key_path
    if directory.resolve() != directory or state_path.is_symlink():
        raise ValueError('invalid evidence path')
    state = {'clock': 0, 'hash': None, 'last': None, 'slots': {}}
    if state_path.exists():
        envelope = json.loads(state_path.read_bytes())
        state = envelope['state']
        if digest(state) != envelope['sha256']:
            raise ValueError('invalid evaluation state hash')
        previous = root / state['last']
        if (previous.parent.parent != directory or previous.is_symlink()
                or previous.parent.is_symlink()
                or hashlib.sha256(previous.read_bytes()).hexdigest() != state['hash']):
            raise ValueError('invalid evaluation event hash')
    if clock == state['clock'] and state.get('snapshot_blob') == blob:
        return [], {'status': 'unchanged', 'event_bytes': 0}
    if clock <= state['clock']:
        raise ValueError('stale or conflicting evaluation source')
    rows = snapshot['scheduled_outlook']['strategy_assessments']
    expected = {(p.replace('/', ''), s) for p in PAIRS for s in ('swing', 'daytrade')}
    if len(rows) != 32 or {(r['pair'], r['strategy']) for r in rows} != expected:
        raise ValueError('expected canonical 32 assessments')
    events, research_events = [], {}
    research_slots = state.setdefault('entry_research_slots', {})
    alignment = state.setdefault('entry_research_alignment', {})
    isolated_exits, span_observations = [], []
    shadow_slots = state.setdefault('isolated_exit_slots_v1', {})
    span_clocks = state.setdefault('span_research_clocks_v1', {})
    for row in rows:
        pair = snapshot['pairs'][row['pair']]
        data = pair.get('decision_data', {})
        start = len(events)
        advance(state['slots'], events, row, data, clock,
                previous_clock=state['clock'], price_reference=blob)
        frames = pair.get('standard_technical_frames', {})
        shadow_advance(shadow_slots, isolated_exits, row, frames, data, clock,
                       [event for event in events[start:] if event['event'] == 'confirmed'],
                       state['clock'], blob)
        for tf, observed in row.get('murphy_inputs', {}).items():
            key = f"{row['pair']}/{tf}"
            frame = frames.get(tf, {})
            if (observed.get('status') != 'available'
                    or not span_clocks.get(key, 0) < observed['closed_at'] <= clock
                    or frame.get('closed_at') != observed['closed_at']
                    or not frame.get('verified')):
                continue
            item = signal_observation(frame, tf)
            if item is not None:
                span_clocks[key] = observed['closed_at']
                span_observations.append(dict(item, pair=row['pair'], timeframe=tf))
        for rule, comparison in candidates(row, alignment):
            advance(research_slots.setdefault(rule, {}), research_events.setdefault(rule, []),
                    comparison, data, clock, previous_clock=state['clock'], price_reference=blob,
                    exit_research=False)
    batch = {'schema': VERSION, 'source': source, 'snapshot_blob': blob,
             'previous': state['hash'], 'events': events, 'isolated_entry_research': research_events,
             'isolated_exit_research_v1': isolated_exits,
             'isolated_span_observations_v1': span_observations,
             'evaluation_basis': {
                 'theoretical': 'completed_ohlc_assumed_available_at_close',
                 'operational_replay': 'requires_contemporaneous_receipt',
                 'forward_analysis': 'snapshot_signal_simulated_price_path',
                 'forward_delivery': 'unverified', 'delivered_at': None,
                 'observed_at': clock, 'price_reference': blob,
                 'execution_proven': False, 'measured_cost': None,
                 'simulation_revision': 'positive_initial_risk_v2',
                 'intrabar_policy': 'entry_at_open_stop_before_target_if_both_touched',
                 'open_valuation': 'last_verified_closed_m5_on_contiguous_path'}}
    raw = encode(batch)
    month = datetime.fromtimestamp(clock, timezone.utc).strftime('%Y-%m')
    shard = f'{PREFIX}/{month}/{clock}.json'
    path = root / shard
    if path.parent.is_symlink() or path.is_symlink() or path.exists():
        raise ValueError('evaluation shard already exists')
    path.parent.mkdir(parents=True, exist_ok=True)
    new_state = dict(state, clock=clock, snapshot_blob=blob, last=shard,
                     hash=hashlib.sha256(raw).hexdigest())
    state_bytes = encode({'state': new_state, 'sha256': digest(new_state)})
    old_size = state_path.stat().st_size if state_path.exists() else 0
    path.write_bytes(raw)
    state_path.write_bytes(state_bytes)
    return [shard, key_path], {'status': 'saved', 'event_count': len(events),
                              'event_bytes': len(raw), 'state_bytes': len(state_bytes),
                              'net_tree_bytes': len(raw) + len(state_bytes) - old_size}


def shadow_advance(slots, events, row, frames, data, clock, confirmations, previous_clock, blob):
    """All variants receive the baseline cohort, including later overlapping entries."""
    slot = row['pair'] + '/' + row['strategy']
    active = slots.setdefault(slot, {})
    tf = MAIN[row['strategy']]
    main = row.get('murphy_inputs', {}).get(tf, {})
    frame = frames.get(tf, {})
    pip = .01 if row['pair'].endswith('JPY') else .0001
    contexts = {}
    for signal_id, variants in list(active.items()):
        for rule, state in list(variants.items()):
            direction = state['direction']
            if direction not in contexts:
                contexts[direction] = context(main, frame, direction)
            observed = contexts[direction]
            def emit(kind, **details):
                events.append(dict(details, event=kind, id=signal_id, slot=slot, rule=rule))
            track(state, emit, data, main, [], clock, previous_clock=previous_clock,
                  price_reference=blob, pip=pip, shadow_rule=rule, shadow_context=observed)
            if state['status'] == 'closed':
                del variants[rule]
        if not variants:
            del active[signal_id]
    for confirmed in confirmations:
        direction = row['direction']
        plan = confirmed['plan']
        if direction not in contexts:
            contexts[direction] = context(main, frame, direction)
        observed = contexts[direction]
        initial = dict(status='open', cursor=(clock+299)//300*300, starting=clock,
                       stop=plan['stop'], target=plan['target'], entry=None, direction=direction,
                       main_closed=main.get('closed_at', 0), baseline='open',
                       candidate='not_evaluated', research_stop=plan['stop'], mfe=0, mae=0)
        active[confirmed['id']] = {rule: dict(initial) for rule in RULES}
        events.append(dict(confirmed, event='cohort', rules=RULES, direction=direction,
                           phase=observed.get('phase'), mature=observed.get('mature'),
                           sigma3_delta=observed.get('sigma3_delta')))


def advance(slots, events, row, data, clock, *, previous_clock=0, price_reference=None,
            exit_research=True):
    slot = row['pair'] + '/' + row['strategy']
    s = slots.setdefault(slot, {})
    direction = row['direction']
    plan = row['price_plan']
    context = row.get('currency_strength_context') or {}
    strength = {key: context[key] for key in (
        'relation', 'difference', 'lookback_h1_bars', 'end_closed_at',
        'movement', 'comparison_priority') if key in context}
    frames = row.get('murphy_inputs', {})
    main = frames.get(row.get('reference_timeframe'), {})
    timing = [frames.get(tf, {}) for tf in
              (('h1', 'm15') if row['strategy'] == 'swing' else ('m15', 'm5'))]
    latest_timing = max((f.get('closed_at', 0) for f in timing), default=0)
    trigger = max((f.get('closed_at', 0) for f in timing
                   if f.get('direction') == direction), default=0)

    def emit(kind, **details):
        events.append({'id': s['id'], 'slot': slot, 'event': kind, **details})

    if s.get('status') == 'open':
        track(s, emit, data, main, timing, clock,
              previous_clock=previous_clock, price_reference=price_reference,
              pip=.01 if row['pair'].endswith('JPY') else .0001)
        if s['status'] == 'open':
            return
    if row['assessment'] == 'evaluation_pending':
        return
    if s.get('status') == 'waiting' and (direction != s['direction'] or
            plan['status'] == 'stopped' or not direction or
            (latest_timing > s['timing']
             and not row['ready_to_consider'])):
        emit('expired', reason='condition_invalidated')
        s.update(status='closed', ended=clock)
    if row['assessment'] != 'review' or not direction or plan['status'] == 'stopped':
        return
    if s.get('status') != 'waiting':
        if s.get('ended', 0) and trigger <= s['ended']:
            return
        previous = s.get('id')
        reentry = s.get('entry') is not None
        s.clear()
        s.update(id=digest([slot, direction, clock, row['method_version']]), status='waiting',
                 direction=direction, timing=latest_timing)
        emit('reentry' if reentry else 'detected', previous_id=previous,
             grade=row['grade'], plan=plan, strength=strength,
             method=row['method_version'])
    if row['ready_to_consider'] and trigger:
        s.update(status='open', cursor=(clock+299)//300*300, starting=clock,
                 stop=plan['stop'], target=plan['target'], entry=None,
                 main_closed=main.get('closed_at', 0), baseline='open',
                 candidate='open' if exit_research else 'not_evaluated',
                 research_stop=plan['stop'], mfe=0, mae=0)
        emit('confirmed', trigger_closed_at=trigger, grade=row['grade'], plan=plan,
             strength=strength, simulated=True,
             costs={'observed': None, 'assumed': None})


def mark_value(state, emit, mark, sign, pip):
    if mark is None:
        return
    bar, evidence = mark
    models = [model for model in ('baseline', 'candidate') if state[model] == 'open']
    if models:
        delta = sign*(bar['close']-state['entry'])
        risk = sign*(state['entry']-state['stop'])
        emit('open_valuation', models=models, at=evidence['bar_close'], price=bar['close'],
             gross_price_delta=delta, gross_pips=delta/pip, gross_r=delta/risk if risk>0 else None,
             price_evidence=evidence)


def track(state, emit, data, main, timing, clock, *, previous_clock=0, price_reference=None,
          pip=.0001, shadow_rule=None, shadow_context=None):
    raw = {b['timestamp']: b for b in data.get('raw', {}).get('m5', [])}
    provenance = data.get('provenance', {})
    sign = 1 if state['direction'] == 'long' else -1
    mark = None
    for stamp in range(state['cursor'], clock//300*300, 300):
        if not open_slot(stamp):
            state['cursor'] = stamp+300
            continue
        if stamp not in raw or provenance.get(f'm5:{stamp}') != 'Twelve Data':
            if raw and stamp < min(raw):
                emit('censored', reason='price_coverage_expired', at=stamp,
                     mfe=state['mfe'], mae=state['mae'])
                state.update(status='closed', ended=clock)
            else:
                mark_value(state, emit, mark, sign, pip)
            return
        bar = raw[stamp]
        observation = data.get('m5_observations', {}).get(str(stamp), {})
        received = observation.get('received_at')
        price_evidence = {
            'snapshot_blob': price_reference, 'bar_start': stamp, 'bar_close': stamp+300,
            'observed_at': clock, 'received_at': received,
            'observation_kind': observation.get('kind', 'unknown'),
            'prior_analysis_eligible_bar': stamp+300 <= previous_clock,
            'execution_availability': 'unverified',
        }
        if state['entry'] is None:
            initial_risk = sign*(bar['open']-state['stop'])
            if initial_risk <= 0:
                emit('expired_before_entry', reason='nonpositive_initial_risk', at=stamp,
                     observed_open=bar['open'], stop=state['stop'], price_evidence=price_evidence)
                state.update(status='closed', ended=stamp, cursor=stamp+300,
                             baseline='not_entered', candidate='not_entered')
                return
            state['entry'] = bar['open']
            emit('simulated_entry', price=bar['open'], at=stamp,
                 initial_risk_pips=initial_risk/pip, price_evidence=price_evidence)
        if shadow_rule and 'entry_at' not in state:
            state['entry_at'] = stamp
        mark = (bar, price_evidence)
        favorable = bar['high' if sign == 1 else 'low']
        adverse = bar['low' if sign == 1 else 'high']
        pending_open = shadow_rule and state.get('shadow_market_from', clock) <= stamp
        if pending_open:
            favorable = adverse = bar['open']
        for metric, excursion in (('mfe', sign*(favorable-state['entry'])),
                                  ('mae', sign*(state['entry']-adverse))):
            if excursion > state[metric]:
                state[metric] = excursion
                state[f'{metric}_evidence'] = price_evidence
        effective = stamp >= state.get('action_from', 0)
        research_stop = state['research_stop'] if effective else state.get('prior_stop', state['stop'])
        for model, stop in (('baseline', state['stop']), ('candidate', research_stop)):
            if state[model] != 'open':
                continue
            reason = None
            price = None
            stop_touched = sign*(adverse-stop) <= 0
            target_touched = state['target'] is not None and sign*(favorable-state['target']) >= 0
            touch = state.get('shadow_touch')
            band_touched = (touch is not None and stamp >= touch['from']
                            and sign*(favorable-touch['level']) >= 0)
            if pending_open and not stop_touched:
                reason, price = 'confirmed_trend_exit', bar['open']
            elif stop_touched:
                reason, price = 'stop_priority', min(stop, bar['open']) if sign == 1 else max(stop, bar['open'])
            elif target_touched:
                reason, price = 'target', state['target']
            elif band_touched:
                reason, price = 'mature_band_touch', touch['level']
            elif model == 'candidate' and effective and state.get('exit_pending'):
                reason, price = 'confirmed_trend_exit', bar['open']
            if reason:
                state[model] = reason
                delta = sign*(price-state['entry'])
                risk = sign*(state['entry']-state['stop'])
                exit_at = stamp if pending_open else stamp+300
                shadow_details = {} if not shadow_rule else dict(holding_seconds=exit_at-state['entry_at'],
                                      giveback_pips=(state['mfe']-delta)/pip,
                                      exit_role=('profit_protection' if reason == 'confirmed_trend_exit'
                                                 and delta > 0 and shadow_rule in RULES[:2] else
                                                 'take_profit' if reason in ('mature_band_touch', 'target') else
                                                 'initial_stop' if reason == 'stop_priority' else 'trend_exit'))
                emit('exit', model=model, reason=reason, at=exit_at, price=price,
                     gross_price_delta=delta, gross_pips=delta/pip,
                     gross_r=delta/risk if risk>0 else None,
                     intrabar_ambiguous=stop_touched and (target_touched or band_touched),
                     mfe=state['mfe'], mae=state['mae'],
                     includes_exit_bar_range=not bool(pending_open), costs=None, price_evidence=price_evidence,
                     **shadow_details,
                     mfe_evidence=state.get('mfe_evidence'), mae_evidence=state.get('mae_evidence'))
        state['cursor'] = stamp+300
        if state['baseline'] != 'open' and state['candidate'] != 'open':
            state.update(status='closed', ended=stamp+300)
            return
    mark_value(state, emit, mark, sign, pip)
    if shadow_rule:
        if not shadow_context or not state['main_closed'] < shadow_context['closed_at'] <= clock:
            return
        state['main_closed'] = shadow_context['closed_at']
        effective_from = (clock+299)//300*300
        if state['entry'] is not None and shadow_context['departures'].get(shadow_rule):
            state['shadow_market_from'] = effective_from
            emit('shadow_exit_confirmed', observed_at=clock, action_from=effective_from,
                 main_closed_at=state['main_closed'], phase=shadow_context['phase'],
                 mature=shadow_context['mature'], sigma3_delta=shadow_context['sigma3_delta'])
        if shadow_rule == RULES[-1]:
            state.pop('shadow_touch', None)
            level = shadow_context['mature_limit']
            if (shadow_context['mature'] and state['entry'] is not None
                    and sign*(level-state['entry']) > 0):
                state['shadow_touch'] = {'level': level, 'from': effective_from}
                emit('shadow_target_observed', observed_at=clock, action_from=effective_from,
                     main_closed_at=state['main_closed'], level=level)
        return
    if (state['candidate'] != 'open' or main.get('status') != 'available'
            or not state['main_closed'] < main['closed_at'] <= clock):
        return
    state['main_closed'] = main['closed_at']
    close = main['close']
    blue = main['span']['last']['blue']
    one = main['bands']['1']['upper' if sign == 1 else 'lower']
    if sign*(close-main['center']) <= 0 and sign*(close-blue) <= 0:
        state.update(exit_pending=True, action_from=(clock+299)//300*300,
                     prior_stop=state['research_stop'])
        emit('trend_exit_confirmed', observed_at=clock, main_closed_at=main['closed_at'])
    elif sign*(close-one) < 0 and state['entry'] is not None and sign*(close-state['entry']) > 0:
        levels = [f['span']['last']['blue'] for f in timing if f.get('status') == 'available'
                  and f['closed_at'] <= clock]
        for level in sorted(levels, reverse=sign == 1):
            if sign*(level-state['research_stop']) > 0 and sign*(close-level) > 0:
                state.update(research_stop=level, prior_stop=state['research_stop'],
                             action_from=(clock+299)//300*300)
                emit('protection', stop=level, observed_at=clock, main_closed_at=main['closed_at'])
                break
    else:
        lag = main['span']['last'].get('lag_candle')
        holding = (sign*(close-one) >= 0 and sign*(close-blue) >= 0
                   and lag == ('above' if sign == 1 else 'below'))
        if holding != state.get('holding'):
            state['holding'] = holding
            emit('hold_review', supported=holding, observed_at=clock,
                 main_closed_at=main['closed_at'], lag_candle=lag)
