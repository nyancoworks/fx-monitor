"""Independent, observation-only Span event windows."""
from .span_special import GRACE, observe
from .standard_technicals import SECONDS


def update(state, frame, pair, timeframe, clock):
    if timeframe not in GRACE or frame.get('verified') is not True:
        return []
    bars = frame.get('bars', [])
    if len(bars) < 53:
        return []
    closes = [b.get('session_end_utc', b['timestamp'] + SECONDS[timeframe]) for b in bars]
    if closes != sorted(set(closes)) or closes[-1] != frame.get('closed_at') or closes[-1] > clock:
        return []
    cursor = state.get('closed_at')
    if cursor is not None and cursor >= closes[-1]:
        return []
    events = []

    def emit(kind, event_at, **details):
        events.append(dict(details, event=kind, pair=pair, timeframe=timeframe,
                           event_at=event_at, observed_at=clock,
                           recovered_between_snapshots=event_at < closes[-1],
                           receipt_status='snapshot_observation_only'))

    if cursor in closes and closes.index(cursor) >= 51:
        first = closes.index(cursor) + 1
    else:
        if cursor is not None:
            emit('coverage_reset', closes[-1], previous_closed_at=cursor)
        state.clear()
        first = len(bars)-1

    for index in range(first, len(bars)):
        closed = closes[index]
        bar = bars[index]
        result = observe(bars[max(0, index-53):index+1], timeframe,
                         transitions=True, extreme_turns=True)
        if result['status'] != 'available':
            break
        state['closed_at'] = closed
        prior = bars[index-52:index]
        high_update = bar['high'] > max(b['high'] for b in prior)
        low_update = bar['low'] < min(b['low'] for b in prior)
        slope = result['red_slope']
        old_slope = state.get('red_slope')
        state['red_slope'] = slope
        light = result['signal_event']
        cross = light['signal'] if light and light['age_bars'] == 0 else None
        red = {'up': 'long', 'down': 'short'}.get(result['red_extreme_turn'])
        if red == state.get('red_direction'):
            red = None
        if high_update or low_update or (old_slope is not None and slope != old_slope):
            emit('red_observation', closed, red_slope=slope, previous_red_slope=old_slope,
                 new_52_high=high_update, new_52_low=low_update,
                 qualifying_direction=red)
        for name, direction in (('cross', cross), ('red', red)):
            window = state.get(name)
            if direction:
                if window is not None:
                    emit('released' if name == 'red' else 'superseded', closed,
                         family=name, id=window['id'], prior_stage=window['stage'])
                if name == 'red':
                    state['red_direction'] = direction
                previous_direction = window['direction'] if window else None
                window = state[name] = dict(id=f'{pair}/{timeframe}/{name}/{closed}',
                                            direction=direction, count=0, stage='grace',
                                            high=bar['high'], low=bar['low'],
                                            previous_direction=previous_direction)
                emit('started', closed, family=name, **window, grace_bars=GRACE[timeframe],
                     pattern=light['pattern'] if name == 'cross' else None,
                     new_52_high=high_update, new_52_low=low_update)
            if window is None:
                continue
            if window['stage'] == 'grace':
                window['high'] = max(window['high'], bar['high'])
                window['low'] = min(window['low'], bar['low'])
                window['count'] += 1
                if window['count'] == GRACE[timeframe]:
                    window['stage'] = 'watch'
                    emit('grace_elapsed', closed, family=name, **window)
                continue
            if window['stage'] != 'watch':
                continue
            move = ('long' if bar['close'] > window['high'] else
                    'short' if bar['close'] < window['low'] else None)
            if move:
                window['stage'] = 'resolved'
                forward = move == window['direction']
                emit('close_break', closed, family=name, **window, break_direction=move,
                     relation='forward' if forward else 'reverse',
                     interpretation=('acceleration_candidate' if forward and
                                     move == window['previous_direction'] else
                                     'turn_candidate' if window['previous_direction'] and
                                     move != window['previous_direction'] else 'unclassified'))
            elif bar['high'] > window['high'] or bar['low'] < window['low']:
                emit('wick_only', closed, family=name, id=window['id'],
                     above=bar['high'] > window['high'], below=bar['low'] < window['low'],
                     high=window['high'], low=window['low'])
    return events
