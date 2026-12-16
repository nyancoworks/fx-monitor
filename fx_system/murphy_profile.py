"""Issue #124 profile. Saved indicator observations fully reproduce the assessment."""
from .price_units import pip_size
from copy import deepcopy
import math

from .span_special import checked_observation, observe
from .standard_technicals import bollinger_regime
from .strategy_strength import interpret

ARCHIVED_METHOD = 'murphy_sb_span_v1'
METHOD = 'murphy_sb_span_v2'
TIMEFRAMES = {
    'swing': ('w1', 'd1', 'h4', 'h1', 'm15'),
    'daytrade': ('d1', 'h4', 'h1', 'm15', 'm5'),
}
TREND = {'gradual_trend', 'trend', 'expanding_trend'}


def sb_context(sb, bars):
    """Separate lag bias from the latest closed-bar phase."""
    from .advisory_indicators import stddev_bands
    if len(bars) < 23 or sb.get('bandwidth_state') not in ('expanding','contracting','flat'):
        return {}
    previous = stddev_bands([b['close'] for b in bars[-22:-1]])[-1]['bands']
    bands = sb['bands']
    close, prior = bars[-1]['close'], bars[-2]['close']
    lag = sb['lagging_span']['location']
    old = bars[-23]
    before = 'above' if prior > old['high'] else 'below' if prior < old['low'] else 'inside'
    bias = {'above':'long','below':'short'}.get(lag)
    width = sb['bandwidth_state']
    slopes = {k: bands['3'][k] - previous['3'][k] for k in ('upper','lower')}
    inside = bands['1']['lower'] <= close <= bands['1']['upper']
    facts = dict(bias=bias, lag=lag, prior_lag=before, width=width, slopes=slopes,
                 inside=inside, phase='transition')
    if not bias:
        if inside and width == 'contracting':
            facts['phase'] = 'range'
        return facts
    side, sign = ('upper',1) if bias == 'long' else ('lower',-1)
    outside = sign*(close-bands['1'][side]) > 0
    initial = sign*(close-bands['2'][side]) > 0
    was_outside = sign*(prior-previous['1'][side]) > 0
    facts.update(outside=outside, beyond_two=initial, was_outside=was_outside)
    if before == 'inside':
        if outside and width == 'expanding':
            facts['phase'] = 'breakout' if initial else 'breakout_watch'
    elif before == lag:
        if outside:
            if was_outside:
                facts['phase'] = 'trend'
            elif width == 'expanding':
                facts['phase'] = 'resume'
        elif inside and width == 'contracting' and slopes['lower'] > 0 > slopes['upper']:
            facts['phase'] = 'correction' if was_outside else 'compression'
    return facts


def observation(frame, tf, clock, quality):
    if quality.get('latest_closed_present') is False:
        return {'status': 'unverified', 'latest_closed_missing': True}
    closed = frame.get('closed_at')
    if (quality.get('ok') is not True or frame.get('verified') is not True
            or frame.get('status') != 'available' or frame.get('timeframe') != tf
            or frame.get('evaluated_at') != clock or type(closed) is not int
            or not 0 < closed <= clock):
        return {'status': 'unverified'}
    bars = frame.get('bars')
    sb = frame.get('super_bollinger')
    if not isinstance(bars, list) or not bars:
        return {'status': 'unverified'}
    try:
        closes = [bar['close'] for bar in bars]
        if any(type(close) not in (int, float) or not math.isfinite(close)
               or close <= 0 for close in closes):
            return {'status': 'unverified'}
    except (KeyError, TypeError):
        return {'status': 'unverified'}
    try:
        direction, phase = bollinger_regime(sb, closes)
    except (KeyError, ValueError, TypeError, IndexError, ArithmeticError, AttributeError):
        direction, phase = None, 'unverified'

    try:
        context = sb_context(sb, bars) if phase != 'unverified' else {}
    except (KeyError, TypeError, ArithmeticError, IndexError):
        context = {}
    span, span_status = checked_observation(observe, bars, tf, transitions=True)
    if not context:
        return {'status': 'insufficient', 'closed_at': closed, 'close': closes[-1],
                'sb_observation_v1': {
                    'eligibility': 'unverified' if phase == 'unverified' else 'available',
                    'phase': phase, 'direction': direction, 'span_status': span_status}}
    return {
        'status': 'available', 'closed_at': closed, 'close': bars[-1]['close'],
        'sb_context': context,
        'direction': context['bias'] if context['phase'] in ('trend','resume','breakout') else None,
        'sb_direction': context['bias'], 'sb_phase': context['phase'],
        'reaction_low': bars[-1]['low'], 'reaction_high': bars[-1]['high'],
        'center': sb['centerline'], 'bands': deepcopy(sb['bands']),
        'span': span or {}, 'macd': deepcopy(frame['macd']['observations'][-2:]),
        'rci': deepcopy(frame['rci']),
    }


def capture(data, quality, clock):
    frames = data.get('standard_technical_frames', {})
    inputs = {tf: observation(frames.get(tf, {}), tf, clock,
                              quality.get('timeframes', {}).get(tf, {}))
              for tf in ('w1', 'd1', 'h4', 'h1', 'm15', 'm5')}
    if data.get('decision_quality', {}).get('m5_publication', {}).get('missing_timestamps'):
        inputs['m5']['required_gap'] = True
    return inputs


def assess(pair, strategy, clock, inputs, strength):
    context = {tf: deepcopy(inputs[tf]) for tf in TIMEFRAMES[strategy]}
    # M5 is a price observation only for swing, whose timing remains H1/M15.
    if strategy == 'swing':
        context['m5'] = {key: value for key, value in inputs['m5'].items()
                         if key in ('closed_at', 'close', 'status', 'latest_closed_missing', 'required_gap')}
    return refresh({
        'method_version': METHOD, 'candidate_policy': 'primary_sb_v1', 'upper_reference_v1': True, 'pair': pair, 'strategy': strategy, 'evaluated_at': clock,
        'murphy_inputs': context, 'currency_strength_context': deepcopy(strength) or {},
        'execution_authority': 'none', 'advisory_only': True,
    })


def reference_levels(frames, upper_frames, price, sign, places):
    """Keep the nearest actual price per distinct displayed level."""
    levels = {}
    for tf in upper_frames:
        frame = frames[tf]
        if frame.get('status') != 'available':
            continue
        candidates = [('中心', frame.get('center'))]
        for n in ('1', '2', '3'):
            band = frame.get('bands', {}).get(n, {})
            candidates.extend([('+'+n+'σ', band.get('upper')), ('−'+n+'σ', band.get('lower'))])
        for name, value in candidates:
            if (type(value) not in (int, float) or not math.isfinite(value) or value <= 0
                    or sign*(value-price) <= 0 or round(value, places) == round(price, places)):
                continue
            key = round(value, places)
            if key not in levels or abs(value-price) < abs(levels[key][0]-price):
                levels[key] = (value, tf.upper()+name)
    return sorted(levels.values(), key=lambda item: abs(item[0]-price))[:2]


def price_places(pair, values):
    places = 3 if pair.endswith('JPY') else 5
    while places < 10 and len({round(v, places) for v in values}) < len(values):
        places += 1
    return places


HOLD_CONDITIONS = {
    'reentry_pending': '再仕掛けの条件未成立。失効後の新たな再開条件を確認',
    'timeframe_conflict': '同時刻の再開信号で時間足が競合。仕掛け足を確認',
    'invalid_stop': '初期ストップが不正。仕掛け足の高値・安値を確認',
    'm5_path': 'M5経路の欠損・不正。途中の確定足を確認',
}


def refresh(record, *, audit=None):
    if audit is not None:
        record.pop('hold_reason', None)
    elif 'hold_reason' in record and (record.get('expiry_v2') != 'hold'
                                      or record['hold_reason'] not in HOLD_CONDITIONS):
        raise ValueError('invalid hold reason')
    strategy, clock = record['strategy'], record['evaluated_at']
    higher, background, base_tf, setup_tf, timing_tf = TIMEFRAMES[strategy]
    frames = record['murphy_inputs']
    if set(frames) != set(TIMEFRAMES[strategy]) | {'m5'}:
        raise ValueError('Murphy timeframe inputs mismatch')
    for frame in frames.values():
        if frame['status'] not in ('available', 'unverified', 'insufficient'):
            raise ValueError('Murphy timeframe quality invalid')
        if frame['status'] != 'unverified':
            if (type(frame['closed_at']) is not int or not 0 < frame['closed_at'] <= clock
                    or type(frame['close']) not in (int, float)
                    or not math.isfinite(frame['close']) or frame['close'] <= 0):
                raise ValueError('Murphy timeframe observation invalid')

    base = frames[base_tf]
    direction = base.get('direction')
    observation = base.get('sb_observation_v1') or {}
    phase = base.get('sb_phase') or observation.get('phase')
    independent = (record.get('candidate_policy') == 'primary_sb_v1'
                   and record['method_version'] == METHOD and phase in TREND
                   and (base['status'] == 'available' or
                        (base['status'] == 'insufficient' and observation.get('eligibility') == 'available')))
    if independent:
        direction = base.get('sb_direction') or observation.get('direction')
        if direction not in ('long', 'short'):
            direction = None
    practical = 'sb_context' in base and record['method_version'] == METHOD
    if practical:
        independent = True
        direction = base['sb_context']['bias'] if phase in ('trend','breakout','resume','correction') else None
    price_tf = next((tf for tf in ('m5', timing_tf, setup_tf, base_tf)
                     if frames[tf].get('close') is not None), None)
    price_frame = frames[price_tf] if price_tf else {}
    price = price_frame.get('close')
    state = ('evaluation_pending' if base['status'] != 'available'
             else 'review' if direction else 'skip')
    ready = False
    grade = None
    reason = '主軸の確定足・SB・スパン未確認' if state == 'evaluation_pending' else '主軸の方向未確定'
    plan = {'current': price, 'price_timeframe': price_tf, 'price_closed_at': price_frame.get('closed_at'),
            'entry': None, 'stop': None, 'target': None, 'risk_pips': None,
            'reward_pips': None, 'rr': None, 'status': 'unavailable'}
    condition = '主軸のSBと青色スパンの方向を確認'
    if record['method_version'] == ARCHIVED_METHOD:
        if direction:
            from .murphy_archive import project
            ready, grade, reason, condition = project(
                record, frames, base, direction, price, plan, higher, background, setup_tf, timing_tf)
    else:
        correction = base.get('sb_phase') == 'correction'
        if correction and not practical:
            direction = {'short': 'long', 'long': 'short'}.get(base.get('sb_direction'))
        if direction:
            state = 'review'
            sign = 1 if direction == 'long' else -1
            own = 'above' if sign == 1 else 'below'
            supported = any(frames[tf].get('direction') == direction for tf in (higher, background))
            opposed = [tf.upper() for tf in (higher, background)
                       if frames[tf].get('direction') not in (None, direction)]
            condition = '下位足のSBと青色スパンの継続を確認'
            if correction:
                condition = '主軸の調整中：下位足の短期反応を確認（元トレンドへの復帰は未確認）'
            if practical:
                condition = '下位足の方向側1σ外継続・再開を確認' if not correction else '調整中。下位足の再拡大と青色スパン回復を確認'
            plan['status'] = 'waiting'
            # Prefer the most recent confirmed timing observation.
            candidates = sorted((frames[tf] for tf in (timing_tf, setup_tf)
                                 if frames[tf].get('direction') == direction),
                                key=lambda frame: frame['closed_at'], reverse=True)
            for frame in candidates:
                span = frame['span']
                if practical and correction and (frame['sb_phase'] != 'resume' or
                        span.get('last', {}).get('blue_position') != own or
                        span.get('previous', {}).get('blue_position') != ('below' if sign == 1 else 'above')):
                    continue
                if correction and span['previous']['blue_position'] == own:
                    continue
                stop = (frame['reaction_low' if sign == 1 else 'reaction_high']
                        if practical or correction else span['last']['blue'])
                entry = frame['close']
                if sign * (entry - stop) <= 0:
                    continue
                source_tf = next(tf for tf in (timing_tf, setup_tf) if frames[tf] is frame)
                basis = '回復足の安値' if sign == 1 else '回復足の高値'
                if practical:
                    plan['signal_tf'] = source_tf
                    basis = '確定足安値' if sign == 1 else '確定足高値'
                    condition += f'。{source_tf.upper()}の{basis}が初期価格ストップ。終値撤退は別判定'
                else:
                    condition += f'。{source_tf.upper()}の' + (basis if correction else '青色スパン') + 'を撤退目安とする'
                plan.update(stop=stop, entry=entry, trigger_level=entry)
                if sign * (price - stop) <= 0:
                    plan['status'] = 'stopped'
                    break
                ready = True
                pip = pip_size(record['pair'])
                risk = sign * (price - stop)
                plan.update(status='ready', entry=price, risk_pips=round(risk / pip, 2))
                # On a recovery toward the base centre, it is a visible objective.
                if correction and not practical and sign * (base['center'] - price) > 0:
                    reward = sign * (base['center'] - price)
                    plan.update(target=base['center'], reward_pips=round(reward / pip, 2),
                                rr=round(reward / risk, 2))
                break
            if audit is not None and 'state' in audit and plan['status'] in ('ready','stopped'):
                from .scenario_guard import event
                event(audit, source_tf, frame, sign, correction, clock, plan['status'])
            if ready and (audit is not None or 'expiry_v2' in record):
                from .scenario_guard import guard
                if audit is None:
                    check = record['expiry_v2']
                    if check not in ('invalid','hold'):
                        raise ValueError('bad expiry evidence')
                else:
                    check = guard(audit, sign, plan['stop'])
                    if check == 'hold':
                        record['hold_reason'] = audit['hold_reason']
                if check not in ('ready', 'reentry'):
                    ready = False
                    plan.update(status='stopped' if check == 'invalid' else 'waiting',
                                entry=None, risk_pips=None, target=None, rr=None, reward_pips=None)
                    record['expiry_v2'] = check
                    condition = '途中到達・失効' if check == 'invalid' else HOLD_CONDITIONS.get(
                        record.get('hold_reason'), '途中経路確認待ち')
            if ready and practical and record.get('upper_reference_v1'):
                places = price_places(record['pair'], {price, plan['stop']})
                levels = reference_levels(frames, (higher, background), price, sign, places)
                if levels:
                    target = levels[0][0]
                    reward = sign*(target-price)
                    plan.update(target=target, reward_pips=round(reward/pip, 2),
                                rr=round(reward/risk, 2),
                                upper_levels=[dict(price=v, basis=name) for v, name in levels])
            grade = 'A' if ready and supported and not opposed else 'B'
            reason = '主軸は調整局面' if correction else '主軸SBと青色スパンが同方向'
            if independent and not correction:
                reason = '主軸SBのトレンドを確認'
            if opposed:
                reason += '。上位足逆行 ' + '・'.join(opposed)
        elif base.get('sb_phase') == 'transition':
            reason = condition = '転換の方向確認待ち'

    if practical and not direction:
        reason = condition = 'SB局面確認待ち'
    missing = [tf.upper() for tf in frames if tf != 'w1' and frames[tf].get('latest_closed_missing')]
    if missing or frames['m5'].get('required_gap') is True:
        state, grade, direction, ready = 'evaluation_pending', None, None, False
        reason = condition = ('最新確定足未確認 ' + '・'.join(missing)
                              if missing else 'M5必須足欠損')
        plan = dict.fromkeys(plan)
        plan['status'] = 'unavailable'

    record.update(reference_timeframe=base_tf, trigger_timeframe=timing_tf,
                  assessment=state, grade=grade, direction=direction, grade_reason=reason,
                  price_plan=plan, entry_condition=condition, ready_to_consider=ready,
                  reference_levels={'scenario_target': plan['target']},
                  reasons=[reason], formation_conditions=[condition] if direction else [],
                  currency_strength_context=interpret(record.get('currency_strength_context'),
                                                      record['pair'], strategy, direction, clock))
    return record


def selected(outlook):
    records = [row for row in outlook['strategy_assessments']
               if row['assessment'] == 'review' and row['price_plan']['status'] in ('ready', 'waiting')]
    ranked = sorted(records, key=lambda row: (
        'ABC'.index(row['grade']), not row['ready_to_consider'],
        row['currency_strength_context']['comparison_priority'],
        -(row['price_plan']['rr'] or 0), row['pair']))
    return [row for strategy in TIMEFRAMES for row in
            [candidate for candidate in ranked if candidate['strategy'] == strategy][:3]]
