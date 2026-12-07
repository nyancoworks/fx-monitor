"""Private, append-only research evidence written with the existing snapshot."""
import hashlib
import json
from statistics import median
from datetime import datetime, timezone

from .gap_recovery import open_slot
from .monitor_pairs import PAIRS
from .murphy_shadow_entry import candidates
from .span_event_research import update as observe_span_events
from .murphy_exit_research import MAIN, RULES, context, signal_observation

PREFIX = 'data/evaluation-evidence'
VERSION = 'murphy_exit_research_v1'
EXIT_EVALUATION_REVISION = 'opening_priority_v3'


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def write_evidence(root, snapshot, source, blob, *, isolated_pairs=()):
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
    span_event_states = state.setdefault('span_event_states_v1', {})
    stop_slots = state.setdefault('initial_stop_slots_v1', {})
    stop_events = []
    span_events, seen_series = [], set()
    paused = state.get('isolated_pair_clocks', {})
    for row in rows:
        if row['pair'] in isolated_pairs:
            continue
        previous_clock = paused.get(row['pair'], state['clock'])
        pair = snapshot['pairs'][row['pair']]
        data = pair.get('decision_data', {})
        start = len(events)
        advance(state['slots'], events, row, data, clock,
                previous_clock=previous_clock, price_reference=blob)
        frames = pair.get('standard_technical_frames', {})
        shadow_advance(shadow_slots, isolated_exits, row, frames, data, clock,
                       [event for event in events[start:] if event['event'] == 'confirmed'],
                       previous_clock, blob)
        stop_advance(stop_slots, stop_events, row, data, clock, events[start:],
                     previous_clock, blob)
        for tf, observed in row.get('murphy_inputs', {}).items():
            key = f"{row['pair']}/{tf}"
            frame = frames.get(tf, {})
            if (key not in seen_series and observed.get('status') == 'available'
                    and frame.get('closed_at') == observed['closed_at'] and frame.get('verified')):
                seen_series.add(key)
                span_events.extend(observe_span_events(span_event_states.setdefault(key, {}), frame,
                                                      row['pair'], tf, clock))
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
                    comparison, data, clock, previous_clock=previous_clock, price_reference=blob,
                    exit_research=False)
    batch = {'schema': VERSION, 'source': source, 'snapshot_blob': blob,
             'previous': state['hash'], 'events': events, 'isolated_entry_research': research_events,
             'initial_stop_research_v1': stop_events,
             'isolated_exit_research_v1': isolated_exits,
             'isolated_span_observations_v1': span_observations,
             'isolated_span_events_v1': span_events,
             'evaluation_basis': {
                 'theoretical': 'completed_ohlc_assumed_available_at_close',
                 'operational_replay': 'requires_contemporaneous_receipt',
                 'forward_analysis': 'snapshot_signal_simulated_price_path',
                 'forward_delivery': 'unverified', 'delivered_at': None,
                 'observed_at': clock, 'price_reference': blob,
                 'execution_proven': False, 'measured_cost': None,
                 'simulation_revision': EXIT_EVALUATION_REVISION,
                 'intrabar_policy': 'entry_at_open_stop_before_target_if_both_touched',
                 'open_valuation': 'last_verified_closed_m5_on_contiguous_path'}}
    if isolated_pairs:
        batch['isolated_pairs'] = sorted(isolated_pairs)
        state['isolated_pair_clocks'] = {pair: paused.get(pair, state['clock'])
                                        for pair in isolated_pairs}
    else:
        state.pop('isolated_pair_clocks', None)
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


def stop_advance(slots, events, row, data, clock, signals, previous_clock, blob):
    """Fixed initial stops, each with the existing plain and protected management paths."""
    slot = row['pair'] + '/' + row['strategy']
    active = slots.setdefault(slot, {})
    main_tf = MAIN[row['strategy']]
    lower, timing_tf = ('h1', 'm15') if row['strategy'] == 'swing' else ('m15', 'm5')
    frames = row.get('murphy_inputs', {})
    main = frames.get(main_tf, {})
    timing = [frames.get(tf, {}) for tf in (lower, timing_tf)]
    pip = .01 if row['pair'].endswith('JPY') else .0001
    for identity, variants in list(active.items()):
        for rule, state in list(variants.items()):
            def emit(kind, **details):
                item = dict(event=kind, id=identity, slot=slot, rule=rule)
                for key in ('at', 'observed_at', 'action_from', 'model', 'models', 'reason',
                            'price', 'stop', 'gross_pips', 'initial_risk_pips', 'mfe', 'mae'):
                    if key in details:
                        item[key] = details[key]
                if kind == 'simulated_entry':
                    state['risk_pips'] = details['initial_risk_pips']
                    item['stop'] = state['stop']
                if kind in ('open_valuation', 'exit'):
                    item['net_r'] = {str(cost): (details['gross_pips'] - cost) /
                                     (state['risk_pips'] + cost) for cost in (.5, 1, 2)}
                events.append(item)
            track(state, emit, data, main, timing, clock, previous_clock=previous_clock,
                  price_reference=blob, pip=pip)
            if state['status'] == 'closed':
                del variants[rule]
        if not variants:
            del active[identity]
    for signal in signals:
        if signal['event'] != 'confirmed':
            continue
        plan = signal['plan']
        variants = {}
        for rule, tf in (('current', None), ('main_blue', main_tf),
                         ('lower_blue', lower), ('range_buffer', None)):
            stop = plan['stop']
            if tf:
                frame = frames.get(tf, {})
                stop = ((frame.get('span') or {}).get('last') or {}).get('blue')
                if frame.get('status') != 'available' or not 0 < frame.get('closed_at', 0) <= clock or stop is None:
                    events.append(dict(event='unavailable', reason='missing_blue', slot=slot,
                                       rule=rule, id=signal['id']))
                    continue
            variants[rule] = dict(status='open', direction=row['direction'], entry=None,
                                  starting=clock, cursor=(clock+299)//300*300,
                                  stop=stop, research_stop=stop, anchor=plan['stop'],
                                  buffer_pending=rule == 'range_buffer', target=plan['target'],
                                  main_closed=main.get('closed_at', 0), baseline='open',
                                  candidate='open', mfe=0, mae=0)
        active[signal['id']] = variants
        events.append(dict(event='cohort', id=signal['id'], slot=slot, rules=list(variants)))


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
                active_excursions = {model: {metric: metrics[metric] for metric in ('mfe', 'mae')}
                                     for model, metrics in state.get('model_excursions', {}).items()
                                     if state[model] == 'open'}
                primary = active_excursions.get('baseline', active_excursions.get('candidate', state))
                emit('censored', reason='price_coverage_expired', at=stamp,
                     mfe=primary['mfe'], mae=primary['mae'], model_excursions=active_excursions)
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
            if 'anchor' in state and sign*(bar['open']-state['anchor']) <= 0:
                emit('expired_before_entry', reason='baseline_entry_invalid', at=stamp)
                state['status'] = 'closed'
                return
            if state.get('buffer_pending'):
                prior = range(stamp-3600, stamp, 300)
                if any(t not in raw or provenance.get(f'm5:{t}') != 'Twelve Data' for t in prior):
                    emit('unavailable', reason='incomplete_pre_entry_range', at=stamp)
                    state['status'] = 'closed'
                    return
                buffer = median(raw[t]['high']-raw[t]['low'] for t in prior) + pip
                state['stop'] -= sign*buffer
                state.update(research_stop=state['stop'], buffer_pending=False)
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
        opening = bar['open']
        effective = stamp >= state.get('action_from', 0)
        research_stop = state['research_stop'] if effective else state.get('prior_stop', state['stop'])
        excursions = state.setdefault('model_excursions', {
            model: {key: state[key] for key in ('mfe', 'mae', 'mfe_evidence', 'mae_evidence')
                    if key in state}
            for model in ('baseline', 'candidate') if state[model] == 'open'
        })
        for model, stop in (('baseline', state['stop']), ('candidate', research_stop)):
            if state[model] != 'open':
                continue
            trade = excursions[model]
            target = state['target']
            touch = state.get('shadow_touch')
            band = touch['level'] if touch is not None and stamp >= touch['from'] else None
            market_exit = (state.get('shadow_market_from', clock) <= stamp if shadow_rule else
                           model == 'candidate' and effective and state.get('exit_pending'))
            opening_exit = True
            ambiguous = False
            if sign*(opening-stop) <= 0:
                reason, price = 'stop_priority', opening
            elif target is not None and sign*(opening-target) >= 0:
                reason, price = 'target', target
            elif band is not None and sign*(opening-band) >= 0:
                reason, price = 'mature_band_touch', band
            elif market_exit:
                reason, price = 'confirmed_trend_exit', opening
            else:
                opening_exit = False
                favorable = bar['high' if sign == 1 else 'low']
                adverse = bar['low' if sign == 1 else 'high']
                stop_touched = sign*(adverse-stop) <= 0
                target_touched = target is not None and sign*(favorable-target) >= 0
                band_touched = band is not None and sign*(favorable-band) >= 0
                ambiguous = stop_touched and (target_touched or band_touched)
                if stop_touched:
                    reason, price = 'stop_priority', stop
                elif target_touched:
                    reason, price = 'target', target
                elif band_touched:
                    reason, price = 'mature_band_touch', band
                else:
                    reason, price = None, None
            if opening_exit:
                favorable = adverse = opening
            for metric, excursion in (('mfe', sign*(favorable-state['entry'])),
                                      ('mae', sign*(state['entry']-adverse))):
                if excursion > trade[metric]:
                    trade[metric] = excursion
                    trade[f'{metric}_evidence'] = price_evidence
            if reason:
                state[model] = reason
                delta = sign*(price-state['entry'])
                risk = sign*(state['entry']-state['stop'])
                exit_at = stamp if opening_exit else stamp+300
                shadow_details = {} if not shadow_rule else dict(holding_seconds=exit_at-state['entry_at'],
                                      giveback_pips=(trade['mfe']-delta)/pip,
                                      exit_role=('profit_protection' if reason == 'confirmed_trend_exit'
                                                 and delta > 0 and shadow_rule in RULES[:2] else
                                                 'take_profit' if reason in ('mature_band_touch', 'target') else
                                                 'initial_stop' if reason == 'stop_priority' else 'trend_exit'))
                emit('exit', model=model, reason=reason, at=exit_at, price=price,
                     gross_price_delta=delta, gross_pips=delta/pip,
                     gross_r=delta/risk if risk>0 else None,
                     intrabar_ambiguous=ambiguous,
                     mfe=trade['mfe'], mae=trade['mae'],
                     includes_exit_bar_range=not opening_exit, costs=None, price_evidence=price_evidence,
                     evaluation_revision=EXIT_EVALUATION_REVISION, **shadow_details,
                     mfe_evidence=trade.get('mfe_evidence'), mae_evidence=trade.get('mae_evidence'))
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
