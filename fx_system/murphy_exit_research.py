"""Fixed shadow-only rules using already verified Super Bollinger and Span Model data."""

from .advisory_indicators import stddev_bands
from .span_special import GRACE, observe

RULES = ('sigma1_departure_v1', 'sigma2_departure_v1', 'center_departure_v1',
         'sb_lag_reversal_v1', 'mature_sigma2_touch_v1')
MAIN = {'swing': 'h4', 'daytrade': 'h1'}


def context(main, frame, direction):
    if main.get('status') != 'available' or frame.get('closed_at') != main['closed_at']:
        return {}
    bars = frame.get('bars', [])
    if len(bars) < 53 or not frame.get('verified'):
        return {}
    sb = frame['super_bollinger']
    if sb.get('status') != 'calculated':
        return {}
    sign = 1 if direction == 'long' else -1
    side = 'upper' if sign == 1 else 'lower'
    own = 'above' if sign == 1 else 'below'
    opposite = 'below' if sign == 1 else 'above'
    recent = bars[-29:]
    history = stddev_bands([b['close'] for b in recent])
    prev, current = history[-2:]
    close, before = recent[-1]['close'], recent[-2]['close']

    def departed(line, old_line):
        return sign * (before - old_line) >= 0 and sign * (close - line) < 0

    # SB uses lag 21. A passage through the old candle counts on the first
    # close fully opposite, including a transition from inside its range.
    lag = sb['lagging_span']['location']
    past = bars[-23]
    was_opposite = before < past['low'] if sign == 1 else before > past['high']
    sustained = all(sign * (b['close'] - h['bands']['1'][side]) > 0
                    for b, h in zip(recent[-8:], history[-8:]))
    aligned = lag == own and main['span']['last']['blue_position'] == own
    phase = main['sb_phase'] if aligned and main['sb_direction'] == direction else 'other'
    departures = {
        RULES[0]: departed(current['bands']['1'][side], prev['bands']['1'][side]),
        RULES[1]: departed(current['bands']['2'][side], prev['bands']['2'][side]),
        RULES[2]: departed(current['middle'], prev['middle']),
        RULES[3]: lag == opposite and not was_opposite,
    }
    return {'closed_at': main['closed_at'], 'phase': phase, 'mature': sustained and aligned,
            'sigma3_delta': {side: current['bands']['3'][side] - prev['bands']['3'][side]
                             for side in ('upper', 'lower')},
            'departures': departures, 'mature_limit': main['bands']['2'][side]}


def signal_observation(frame, tf):
    """Record point-in-time observations. These do not gate the live setup."""
    bars = frame.get('bars', [])
    observed = observe(bars, tf, transitions=True, extreme_turns=True)
    if observed['status'] != 'available':
        return None
    last = bars[-1]
    previous = bars[-53:-1]
    event = observed['signal_event']
    outcome = {'closed_at': frame['closed_at'], 'red_slope': observed['red_slope'],
               'red_extreme_turn': observed['red_extreme_turn'],
               'red_direction_changes': [change for change in observed['confirmed_changes']
                                         if change['component'] == 'red_slope'],
               'new_52_high': last['high'] > max(b['high'] for b in previous),
               'new_52_low': last['low'] < min(b['low'] for b in previous),
               'signal': event}
    if event:
        age = event['age_bars']
        bands = frame.get('super_bollinger', {}).get('bands', {}).get('2', {})
        long = event['signal'] == 'long'
        level = bands.get('upper' if long else 'lower')
        outcome['close_outside_directional_sigma2'] = (
            (last['close'] > level if long else last['close'] < level)
            if level is not None else None)
        window = bars[-age-1:][:GRACE[tf]]
        high = max(b['high'] for b in window)
        low = min(b['low'] for b in window)
        outcome.update(window_high=high, window_low=low,
                       close_relation='within_window', wick_break=False)
        if age >= GRACE[tf]:
            close = last['close']
            beyond = close > high if long else close < low
            wick = last['high'] > high if long else last['low'] < low
            outcome.update(close_relation='forward_break' if beyond else
                           'reverse_watch' if (close < high if long else close > low)
                           else 'at_boundary', wick_break=wick)
    return outcome
