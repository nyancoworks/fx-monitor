"""Frozen prior conditions in already saved candles; never fills or new grades."""
import math


def positive(v):
    return type(v) in (int, float) and math.isfinite(v) and v > 0
from .scenario_conditions import validate_conditions


def _aggregate(rows, seconds, start, end, input_seconds=300):
    """Only complete UTC-aligned candles, never partial bars or gap filling."""
    result = []
    for stamp in range((start + seconds - 1) // seconds * seconds,
                       end // seconds * seconds, seconds):
        block = [rows.get(t) for t in range(stamp, stamp + seconds, input_seconds)]
        if any(b is None for b in block):
            continue
        result.append({'timestamp': stamp, 'closed_at': stamp + seconds,
                       'open': block[0]['open'], 'close': block[-1]['close'],
                       'high': max(b['high'] for b in block),
                       'low': min(b['low'] for b in block)})
    return result


def _sb_follow(record, current, through):
    """Use only the restored same-generation assessment bound by continuity."""
    result = []
    if not current or current.get('evaluated_at') != through or any(
            current.get(k) != record.get(k) for k in ('pair','strategy')):
        return result
    for tf in (record['reference_timeframe'], record['price_plan'].get('signal_tf')):
        if not tf:
            result.append(dict(tf=None, reason='旧保存の仕掛け足未確認'))
            continue
        frame = current.get('murphy_inputs', {}).get(tf, {})
        closed = frame.get('closed_at')
        facts = frame.get('sb_context') or {}
        item = dict(tf=tf, reason='新規確定足未確認')
        result.append(item)
        if (current.get('assessment') == 'evaluation_pending' or frame.get('status') != 'available'
                or type(closed) is not int or not record['evaluated_at'] < closed <= through
                or facts.get('lag') not in ('inside','above','below')):
            continue
        item['closed_at'] = closed
        if facts.get('bias') != record['direction']:
            item['reason'] = '遅行基調変化・撤退検討'
        elif facts.get('outside') and facts.get('was_outside'):
            item['reason'] = '方向側1σ外継続'
        elif facts.get('inside') and facts.get('width') == 'contracting':
            item['reason'] = '1σ内・帯収縮で利益保護検討'
        elif facts.get('outside') is False and facts.get('inside') is False:
            item['reason'] = '反対側1σ突破・撤退検討'
        else:
            item['reason'] = '継続条件未確認'
    return result


def observe_frozen_condition(record, pair, through, *, current=None):
    """Observe an original plan without replacing it with the current local level.

    The caller binds both assessments and the supplied candles to immutable
    snapshots. Positive observations need complete preceding whole M5 coverage;
    partial boundary intervals remain explicitly excluded. Base-timeframe close
    withdrawal is separate from intrabar level touches.
    """
    clock = record['evaluated_at']
    out = {'schema': 'frozen_condition_followthrough_v1',
           'status': 'not_monitorable_at_save', 'saved_evaluated_at': clock,
           'through': through, 'condition_observation': None,
           'base_close_withdrawal': None, 'trigger_close_withdrawal': None, 'target_touch': None,
           'invalidation_touch': None, 'trade_performance': 'not_measured',
           'is_current_scenario_validity': False, 'is_entry_or_fill': False}
    from .murphy_profile import ARCHIVED_METHOD, METHOD as MURPHY_METHOD
    murphy = record.get('method_version') in (ARCHIVED_METHOD, MURPHY_METHOD)
    plan = record.get('scenario_conditions', {})
    if murphy:
        prices = record['price_plan']
        if prices['status'] != 'ready':
            return out
        plan = {'status': 'conditions_observed', 'basis': MURPHY_METHOD,
                'route': 'sb_span_observed', 'level': prices['entry']}

    supported = ('waiting', 'awaiting_breakout', 'awaiting_retest', 'conditions_observed')
    if (record.get('assessment') != 'review' or plan.get('status') not in supported
            or record.get('expiry', {}).get('status') == 'withdrawn'):
        return out
    if validate_conditions(record):
        return {**out, 'status': 'saved_condition_unverified'}
    # The configured timing frame can differ from the actual saved signal.
    confirmation_tf = prices.get('signal_tf') if murphy else record.get('trigger_timeframe')
    seconds = {'m5': 300, 'm15': 900, 'h1': 3600}.get(confirmation_tf)
    base_seconds = {'h1': 3600, 'h4': 14400}.get(record.get('reference_timeframe'))
    levels = record.get('reference_levels', {})
    from .technical_scenario import METHOD as TECHNICAL_METHOD
    from .technical_forecast import METHOD as FORECAST_METHOD
    from .technical_evolution import METHOD as EVOLUTION_METHOD
    technical = record.get('method_version') in (TECHNICAL_METHOD,EVOLUTION_METHOD,FORECAST_METHOD,'contextual_scenario_review_v13_standard_technicals')
    multi_timing = plan.get('basis') == 'multi_technical_turn_v1'
    rci_timing=plan.get('basis')=='rci9_turn_v1'
    indicator_timing = rci_timing or multi_timing
    stop, target, level = levels.get('invalidation'), levels.get('scenario_target',levels.get('structural_target')), plan.get('level')
    if murphy:
        stop, target = prices['stop'], prices['target']
    sign = 1 if record.get('direction') == 'long' else -1 if record.get('direction') == 'short' else 0
    if (not seconds or not base_seconds or not sign or type(through) is not int
            or not 0 < through-clock <= 31*86400 or not positive(stop) or not (positive(target) or murphy and target is None)
            or not indicator_timing and (not positive(level) or target is not None and not sign*(target-level)>0 or not sign*(level-stop)>0)):
        return {**out, 'status': 'saved_price_plan_unavailable'}
    out.update(original_level=level, original_target=target, original_invalidation=stop,
               confirmation_timeframe=confirmation_tf,
               withdrawal_timeframes=[record['reference_timeframe'],confirmation_tf],
               condition_route=plan['route'])
    if technical:
        out.update(target_scope='conditional_path_objective_not_confirmed_structure',
                   base_withdrawal_scope='base_wave_thesis',trigger_withdrawal_scope='local_entry_only',
                   local_setup_failure=record.get('wave_price_plan',{}).get('local_setup_failure'),
                   base_objective_observation=None)
    decision = pair.get('decision_data', {}) if isinstance(pair, dict) else {}
    if not isinstance(decision, dict) or not isinstance(decision.get('raw', {}), dict):
        return {**out, 'status': 'followup_input_invalid'}
    raw = decision.get('raw', {}).get('m5', [])
    provenance = decision.get('provenance', {})
    if not isinstance(raw, list) or len(raw) > 10000 or not isinstance(provenance, dict):
        return {**out, 'status': 'followup_input_invalid'}
    rows = {}; stamps = []; unknown = 0
    for bar in raw:
        if not isinstance(bar, dict) or type(bar.get('timestamp')) is not int:
            return {**out, 'status': 'followup_input_invalid'}
        ts = bar['timestamp']
        if ts < clock // base_seconds * base_seconds or ts + 300 > through:
            continue
        if (ts <= 0 or ts % 300 or any(not positive(bar.get(k)) for k in ('open', 'high', 'low', 'close'))
                or not bar['low'] <= min(bar['open'], bar['close']) <= max(bar['open'], bar['close']) <= bar['high']):
            return {**out, 'status': 'followup_input_invalid'}
        stamps.append(ts)
        if provenance.get('m5:' + str(ts)) == 'Twelve Data':
            rows[ts] = bar
        elif ts >= clock:
            unknown += 1
    if stamps != sorted(set(stamps)):
        return {**out, 'status': 'followup_input_invalid'}
    start = (clock + 299) // 300 * 300
    expected = list(range(start, through // 300 * 300, 300))
    missing = sum(t not in rows for t in expected)
    out.update(whole_m5_count=len(expected) - missing, missing_or_unverified_m5_count=missing,
               unverified_future_source_count=unknown,
               excluded_initial_m5_seconds=start-clock,
               excluded_initial_confirmation_seconds=(clock+seconds-1)//seconds*seconds-clock,
               excluded_final_m5_seconds=through % 300,
               boundary_candles_are_not_fully_observed=True)
    if not expected and (murphy or seconds != 3600):
        return {**out, 'status': 'awaiting_whole_future_candles'}
    if missing and (murphy or seconds != 3600):
        return {**out, 'status': 'incomplete_saved_candles'}
    future = [rows[t] for t in expected] if not missing else []
    for bar in future:
        for name, price in (('target_touch', target), ('invalidation_touch', stop)):
            if price is None:
                continue
            reached = (sign*(bar['high' if sign == 1 else 'low']-price) >= 0 if name == 'target_touch'
                       else sign*(bar['low' if sign == 1 else 'high']-price) <= 0)
            if reached and out[name] is None:
                out[name] = {'bar_opened_at': bar['timestamp'], 'bar_closed_at': bar['timestamp']+300,
                             'level': price, 'is_close_based_withdrawal': False}
    if murphy:
        if current is not None:
            out['sb_follow'] = _sb_follow(record, current, through)
        out['status'] = 'observed_saved_candles'
        return out
    # Production H4 is derived from verified H1, not from potentially different
    # M5 closes. Retain that distinction when checking the original base plan.
    hourly = {}; hourly_stamps = []
    ny_h4 = seconds == 3600 and base_seconds == 14400 and record.get(
        'standard_inputs', {}).get('base', {}).get('calendar') == 'mt4_ny_close_h4_v1'
    base_start = clock // base_seconds * base_seconds
    if ny_h4:
        from .mt4_calendar import aggregate_h4, h4_start, next_complete_start, expected_h4
        base_start = h4_start(clock)
    raw_hourly = decision.get('raw', {}).get('h1', [])
    if not isinstance(raw_hourly, list) or len(raw_hourly) > 10000:
        return {**out, 'status': 'followup_input_invalid'}
    for bar in raw_hourly:
        if not isinstance(bar, dict) or type(bar.get('timestamp')) is not int:
            return {**out, 'status': 'followup_input_invalid'}
        ts = bar['timestamp']
        if ts < base_start or ts + 3600 > through:
            continue
        if (ts <= 0 or ts % 3600 or any(not positive(bar.get(k)) for k in ('open', 'high', 'low', 'close'))
                or not bar['low'] <= min(bar['open'], bar['close']) <= max(bar['open'], bar['close']) <= bar['high']):
            return {**out, 'status': 'followup_input_invalid'}
        hourly_stamps.append(ts)
        if provenance.get('h1:' + str(ts)) == 'Twelve Data':
            hourly[ts] = bar
    if hourly_stamps != sorted(set(hourly_stamps)):
        return {**out, 'status': 'followup_input_invalid'}
    # A base candle may open before publication. Its later close can be checked
    # only with all constituent verified H1 candles, including the earlier ones.
    if ny_h4:
        base = [{**bar, 'closed_at':bar['timestamp'] + base_seconds}
                for bar in aggregate_h4(hourly.values())]
        expected_base = 0
        stamp = next_complete_start(expected_h4(clock))
        while stamp + base_seconds <= through:
            expected_base += 1
            stamp = next_complete_start(stamp)
    else:
        base = _aggregate(hourly, base_seconds, base_start, through, 3600)
        expected_base = through//base_seconds-clock//base_seconds
    for bar in base:
        if bar['closed_at'] <= clock:
            continue
        reason = ('invalidation_crossed' if sign*(bar['close']-stop) <= 0 else
                  'structural_target_reached' if not technical and sign*(bar['close']-target) >= 0 else None)
        if technical and sign*(bar['close']-target)>=0 and out['base_objective_observation'] is None:
            out['base_objective_observation']={'closed_at':bar['closed_at'],'saved_close':bar['close'],
                                               'meaning':'前回の波の経路目標到達。大局撤回や約定ではない'}
        if reason:
            out['base_close_withdrawal'] = {'condition': reason, 'closed_at': bar['closed_at'],
                                             'saved_close': bar['close']}
            break
    out['base_close_coverage_complete'] = len(base) == expected_base
    confirmation = (_aggregate(hourly, seconds, clock, through, 3600) if seconds == 3600
                    else _aggregate(rows, seconds, clock, through))
    out['whole_confirmation_candle_count'] = len(confirmation)
    if seconds == 3600:
        expected_h1 = through//seconds - (clock+seconds-1)//seconds
        if len(confirmation) < expected_h1 or not out['base_close_coverage_complete']:
            return {**out, 'status':'incomplete_saved_candles'}
    for bar in confirmation:
        local = out.get('local_setup_failure') if technical else stop
        reason = ('local_setup_failure_crossed' if technical and positive(local) and sign*(bar['close']-local)<=0 else
                  'invalidation_crossed' if not technical and sign*(bar['close']-stop) <= 0 else
                  ('path_objective_reached' if technical else 'structural_target_reached') if sign*(bar['close']-target) >= 0 else None)
        if reason:
            out['trigger_close_withdrawal'] = {'condition': reason, 'closed_at': bar['closed_at'],
                                                'saved_close': bar['close']}
            break
    if plan['status'] == 'conditions_observed':
        return {**out, 'status': 'already_observed_at_save'}
    rci_history={}
    if indicator_timing:
        prefix=record.get('standard_inputs',{}).get('trigger',{}).get('bars',[])
        if not prefix:return {**out,'status':'saved_condition_unverified'}
        rci_history={b['timestamp']:b['close'] for b in prefix}
        for b in _aggregate(rows,seconds,prefix[-1]['timestamp']+seconds,through):rci_history[b['timestamp']]=b['close']
        missing_key = 'technical_timing_unverified_candles' if multi_timing else 'rci9_unverified_candles'
        out[missing_key]=0
    breakout = plan.get('breakout_observed_at') if plan['status'] == 'awaiting_retest' else None
    for bar in confirmation:
        withdrawals = [out[k] for k in ('base_close_withdrawal','trigger_close_withdrawal') if out[k]]
        if any(w['closed_at'] <= bar['closed_at'] for w in withdrawals):
            break
        close, opened = bar['close'], bar['open']
        touched = not indicator_timing and (bar['low']<=level if sign==1 else bar['high']>=level)
        reclaimed = not indicator_timing and sign*(close-level)>0
        route = plan['route']
        if multi_timing:
            from .technical_entry import timing_signals
            stamps = range(prefix[-1]['timestamp'] + seconds, bar['timestamp'] + seconds, seconds)
            if any(t not in rci_history for t in stamps):
                out[missing_key] += 1
                continue
            closes = [candle['close'] for candle in prefix] + [rci_history[t] for t in stamps]
            allowed = {condition['kind'] for condition in plan['conditions']}
            observed = any(signal in allowed for signal in timing_signals(closes, record['direction'],
                **({'continuation': True} if record.get('multi_timing_version') == 3 else {})))
            if 'span_blue_recovery' in allowed and record.get('span_special_version') == 1:
                from .span_special import timing
                subsequent = _aggregate(rows, seconds, prefix[-1]['timestamp']+seconds, bar['closed_at'])
                observed = observed or bool(timing(prefix+subsequent, record['trigger_timeframe'], record['direction']))
        elif rci_timing:
            from .indicator_research import rci_series
            from .technical_entry import turn_observed
            stamps=[bar['timestamp']-(9-i)*seconds for i in range(10)]
            if any(t not in rci_history for t in stamps):
                out['rci9_unverified_candles']+=1
                continue
            values=rci_series([rci_history[t] for t in stamps],9)
            observed=turn_observed(values[-1],values[-2],record['direction']) is True
        elif route in ('pullback_rejection', 'range_edge_rejection'):
            observed = touched and reclaimed and sign*(close-opened) > 0
        elif route == 'continuation_breakout':
            observed = reclaimed
        elif route == 'breakout_retest':
            if breakout is None:
                if reclaimed:
                    breakout = bar['closed_at']
                continue
            if not reclaimed:
                return {**out, 'status': 'frozen_retest_failed', 'retest_failed_at': bar['closed_at']}
            observed = touched and breakout < bar['closed_at']
        else:
            return {**out, 'status': 'saved_condition_unverified'}
        if observed:
            risk, reward = sign*(close-stop), sign*(target-close)
            out['condition_observation'] = {'closed_at': bar['closed_at'], 'saved_close': close,
                'risk_distance': risk, 'reward_distance': reward,
                'reference_rr': reward/risk if risk > 0 and reward > 0 else None,
                'margin_sufficient_before_costs': risk > 0 and reward > risk,
                'costs_included': False, 'is_entry_or_fill': False,
                'base_close_coverage_complete': out['base_close_coverage_complete']}
            return {**out, 'status': 'frozen_condition_observed'}
    if indicator_timing and out[missing_key]:
        return {**out,'status':'saved_condition_unverified'}
    return {**out, 'status': 'close_based_withdrawal_observed' if out['base_close_withdrawal'] or out['trigger_close_withdrawal'] else
            'frozen_condition_not_seen_in_whole_candles' if confirmation else 'awaiting_whole_future_candles'}
