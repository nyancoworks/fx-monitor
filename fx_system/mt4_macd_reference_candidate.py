"""MT4-standard reference only, with Monitor's verified-prefix EMA seed.

Only a new generation emitted by the already validated producer may call this.
No retrieval, historical conversion, order/grade/selection changes or market calls.
The old saved MACD fields retain their original meaning; this is a separate
reference, not exact MT4 terminal numerical calibration.
"""
from copy import deepcopy
import hashlib
import json
import math
import re

from .standard_technicals import ema, SECONDS
from .monitor_pairs import PAIR_KEYS
from .murphy_profile import observation, selected
from .validate_strategy_snapshot import validate_strategy_snapshot
from .murphy_support_candidate import LIMIT

SCHEMA = 'mt4_macd_reference_v1'
PARAMETERS = [12, 26, 9]
SOURCE_KEYS = {'source_repository', 'source_commit', 'run_id', 'evaluated_at'}


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def reference_series(closes):
    """Independent SMA signal; never replace standard_technicals.macd()."""
    if not isinstance(closes, list) or any(not finite(v) or v <= 0 for v in closes):
        return []
    fast, slow = ema(closes, 12), ema(closes, 26)
    main = [a-b if a is not None and b is not None else None for a,b in zip(fast,slow)]
    result = []
    for i, value in enumerate(main):
        window = main[max(0,i-8):i+1]
        signal = math.fsum(window)/9 if len(window)==9 and all(finite(v) for v in window) else None
        difference = value-signal if value is not None and signal is not None else None
        result.append({'main':value, 'signal_sma':signal, 'difference':difference})
    return result


def sign(value):
    return 'above' if value > 0 else 'below' if value < 0 else 'equal'


def cross(previous, current):
    """Direct strict crossing only: equality is explicitly distinguished."""
    a,b = sign(previous),sign(current)
    if a==b:
        return 'none'
    if a=='equal':
        return 'from_zero'
    if b=='equal':
        return 'touch_zero'
    return 'up' if b=='above' else 'down'


def axes(previous, current):
    """Three separate axes; no fixed near-zero threshold or trade authority."""
    keys=('main','signal_sma','difference')
    if any(not isinstance(x,dict) or not all(finite(x.get(k)) for k in keys)
           or not math.isclose(x['difference'],x['main']-x['signal_sma'],rel_tol=0,abs_tol=0)
           for x in (previous,current)):
        return {'status':'unverified'}
    a,b=previous['main'],current['main']
    if sign(a)!=sign(b):
        change='side_changed'
    else:
        change='expanding' if abs(b)>abs(a) else 'contracting' if abs(b)<abs(a) else 'flat'
    return {'status':'available','main_zero_side':sign(b),'main_zero_cross':cross(a,b),
            'main_magnitude':change,'main_signal_side':sign(current['difference']),
            'signal_cross':cross(previous['difference'],current['difference']),
            'previous':dict(previous),'current':dict(current)}


def frame_reference(frame, tf, clock, quality, saved_observation):
    """Accept only the original verified current-generation full-prefix frame."""
    unknown={'status':'unverified','timeframe':tf,'reason':'verified_current_prefix_unavailable'}
    try:
        if tf not in ('h1','h4') or type(clock) is not int or clock<=0:
            return unknown
        if (frame.get('calculation_version')!=4 or frame.get('verified') is not True
                or frame.get('status')!='available' or frame.get('evaluated_at')!=clock
                or frame.get('timeframe')!=tf or quality.get('ok') is not True
                or quality.get('latest_closed_present') is False):
            return unknown
        obs=observation(frame,tf,clock,quality)
        if obs.get('status')!='available' or saved_observation!=obs:
            return unknown
        bars=frame['bars']
        if len(bars)<35:
            return unknown
        timestamps=[b['timestamp'] for b in bars]
        closed=[b.get('session_end_utc',b['timestamp']+SECONDS[tf]) for b in bars]
        if (any(type(t) is not int or type(c) is not int or not 0<t<c<=clock
                for t,c in zip(timestamps,closed))
                or any(a>=b for a,b in zip(timestamps,timestamps[1:]))
                or any(a>=b for a,b in zip(closed,closed[1:]))
                or frame['closed_at']!=closed[-1]):
            return unknown
        values=reference_series([b['close'] for b in bars])
        if len(values)<35:
            return unknown
        previous,current=values[-2:]
        old=frame['macd']['observations'][-2:]
        if len(old)!=2 or any(not finite(o.get('line')) or o['line']!=v['main']
                              for o,v in zip(old,(previous,current))):
            return unknown
        result=axes(previous,current)
        if result['status']!='available':
            return unknown
        return dict(result,timeframe=tf,previous_closed_at=closed[-2],closed_at=closed[-1],
                    parameters=list(PARAMETERS),applied_price='close',signal_method='SMA9',
                    main_ema_seed='monitor_full_verified_prefix_sma',prefix_count=len(bars),
                    terminal_numeric_parity='unverified',actual_user_settings='unverified',
                    execution_authority='none')
    except (ValueError,TypeError,KeyError,IndexError,AttributeError,ArithmeticError):
        return unknown


def short_reference(ref):
    if ref['status']!='available':
        return 'MACD標準参考 未確認'
    side={'above':'上','below':'下','equal':'一致'}
    movement={'expanding':'伸長','contracting':'縮小','flat':'横ばい','side_changed':'側変化'}
    crossings={'up':'上抜け','down':'下抜け','touch_zero':'一致到達','from_zero':'一致から離脱','none':''}
    def fact(side_key,cross_key):
        c=crossings[ref[cross_key]]
        return side[ref[side_key]]+('('+c+')' if c else '')
    return ('MACD標準参考 '+ref['timeframe'].upper()+' メイン0'+fact('main_zero_side','main_zero_cross')
            +'・'+movement[ref['main_magnitude']]+'・信号'+fact('main_signal_side','signal_cross'))


def project_new_generation(snapshot_bytes, task_report, *, expected_source_commit, expected_run_id):
    """Opt-in only after normal same-generation task report creation.

    Returns a copy with all32 references and compact optional annotations.
    Any generation mismatch retains original untouched. Caller must invoke
    solely from the new generation's validated save path (not historical reads).
    """
    before=deepcopy(task_report)
    try:
        source=before['source']
        if (not isinstance(snapshot_bytes,bytes) or not isinstance(source,dict)
                or set(source)!=SOURCE_KEYS or source.get('source_repository')!='nyancoworks/fx-monitor'
                or not isinstance(expected_source_commit,str)
                or re.fullmatch('[0-9a-f]{40}',expected_source_commit) is None
                or source.get('source_commit')!=expected_source_commit
                or type(expected_run_id) is not int or expected_run_id<=0
                or type(source.get('run_id')) is not int or source['run_id']!=expected_run_id
                or before.get('schema')!='saved_task_report_v1' or before.get('status')!='saved'):
            return before
        if SCHEMA in before:
            return before  # no re-projection of an enriched report
        blob=hashlib.sha1(b'blob '+str(len(snapshot_bytes)).encode()+b'\0'+snapshot_bytes).hexdigest()
        if before.get('snapshot_git_blob_sha')!=blob:
            return before
        snapshot=json.loads(snapshot_bytes)
        clock=snapshot['evaluated_at']
        if type(clock) is not int or clock<=0 or source['evaluated_at']!=clock or validate_strategy_snapshot(snapshot):
            return before
        outlook=snapshot['scheduled_outlook']
        if outlook.get('murphy_profile_version')!=2 or before['assessment_counts']!=outlook['assessment_counts']:
            return before
        records=outlook['strategy_assessments']
        keys={(r['pair'],r['strategy']) for r in records}
        if len(records)!=32 or keys!={(p,s) for p in PAIR_KEYS for s in ('swing','daytrade')}:
            return before
        supports=before['support_candidate_v1']
        if len(supports)!=32 or [(r['pair'],r['strategy'],r['direction'],r['price_plan']) for r in records]!=[(s['pair'],s['strategy'],s['direction'],s['price_plan']) for s in supports]:
            return before
        chosen=selected(outlook)
        cards=[c for strategy in ('swing','daytrade') for c in before['sections'][strategy]]
        if [(c['pair'],c['strategy']) for c in cards]!=[(r['pair'],r['strategy']) for r in chosen]:
            return before
        isolated=before.get('isolated_pairs', [])
        if (not isinstance(isolated,list) or any(p not in PAIR_KEYS for p in isolated)
                or isolated!=sorted(set(isolated))):
            return before
        pairs,quality=snapshot.get('pairs',{}),snapshot.get('quality',{})
        refs={}
        for row in records:
            p,s=row['pair'],row['strategy'];tf=row['reference_timeframe']
            expected_tf='h4' if s=='swing' else 'h1'
            if tf!=expected_tf:
                return before
            d=pairs.get(p,{})
            ref=({'status':'unverified','timeframe':tf,'reason':'pair_isolated'}
                 if p in isolated else frame_reference(
                    d.get('standard_technical_frames',{}).get(tf,{}),tf,clock,
                    quality.get(p,{}).get('timeframes',{}).get(tf,{}),
                    row['murphy_inputs'].get(tf,{})))
            refs[(p,s)]=dict(ref,pair=p,strategy=s)
        out=deepcopy(before)
        projection={'source':deepcopy(source),'snapshot_git_blob_sha':blob,
                    'status':'computed','execution_authority':'none',
                    'parameters':list(PARAMETERS),'applied_price':'close',
                    'actual_user_settings':'unverified','terminal_numeric_parity':'unverified',
                    'observations':list(refs.values()),'display_status':'included'}
        body=before['report_text']
        if not isinstance(body,str) or not body or len(body.encode('utf-8'))>16_000:
            return before
        for strategy in ('swing','daytrade'):
            for card in out['sections'][strategy]:
                text=card['text']
                if body.count(text)!=1 or text.count('- **参考** ')!=1:
                    return before
                # Append to existing reference line: no new bullet or omitted warning.
                parts=text.split('\n')
                for index,part in enumerate(parts):
                    if part.startswith('- **参考** '):
                        parts[index]=part+'｜'+short_reference(refs[(card['pair'],card['strategy'])])
                revised='\n'.join(parts)
                body=body.replace(text,revised,1)
                card['text']=revised
        if cards:
            body+='\n\nMACD参考：MT4標準式12/26/9・終値（メインEMA12−EMA26、信号SMA9）。Monitor初期化、本人設定・端末値一致未確認・非ゲート。'
        if len(body.encode('utf-8'))>LIMIT:
            # The optional projection cannot invalidate or truncate a valid report.
            # Explicitly record omission in the structured supplement only.
            out=deepcopy(before)
            projection['display_status']='omitted_capacity_original_preserved'
        else:
            out['report_text']=body
        out[SCHEMA]=projection
        return out
    except (ValueError,TypeError,KeyError,IndexError,AttributeError,ArithmeticError):
        return before
