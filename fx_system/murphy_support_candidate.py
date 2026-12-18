"""Decision support projection for validated current v2 producer; no execution."""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import math
import re

from .monitor_pairs import PAIR_KEYS
from .murphy_profile import TIMEFRAMES, selected, price_places, METHOD, HOLD_CONDITIONS
from .activate_time import validate_pair, research_v2
from .span_special import GRACE

JST = timezone(timedelta(hours=9))
LIMIT = 15000  # reserve 1000 bytes under existing 16000-byte limit for producer warnings
STATES = {'review', 'skip', 'evaluation_pending'}
SIGN = {'long': 1, 'short': -1}
SIDE = {'long': '買い', 'short': '売り', None: '方向なし'}
PHASE = {'trend':'継続','breakout':'放れ初動','breakout_watch':'放れ待ち',
         'resume':'再開','correction':'調整','compression':'収縮','range':'もみ合い',
         'transition':'移行','gradual_trend':'緩やか','expanding_trend':'拡大'}
LABEL = {'maintain':'順行1σ外継続','protect':'1σ内・帯収縮、利益保護を検討',
         'exit':'終値側の撤退根拠','wait':'継続条件未確認','unknown':'未確認'}
TIME_PRICE = {'above_previous_high':'前足高値を終値で上抜け',
              'below_previous_low':'前足安値を終値で下抜け','none':'前足高安の終値突破なし'}

def pos(v):
    return type(v) in (int, float) and math.isfinite(v) and v > 0

def closed(v, clock):
    return type(v) is int and 0 < v <= clock

def ts(v):
    return datetime.fromtimestamp(v, JST).strftime('%m/%d %H:%M JST')

def frame_support(frame, tf, direction, clock):
    """Separate candidate side, lag bias, phase and close evidence; no rule adoption."""
    result = {'tf':tf,'closed_at':None,'state':'unknown','phase':None,'bias':None,
              'reason':'確定足/SB未確認','protection_reference':None,
              'span':{'status':'unknown'},'correction_direction':None}
    if (not isinstance(frame,dict) or frame.get('status') != 'available'
            or not closed(frame.get('closed_at'),clock) or not pos(frame.get('close'))):
        return result
    facts = frame.get('sb_context') or {}
    phase, lag, width = facts.get('phase'), facts.get('lag'), facts.get('width')
    bias = {'above':'long','below':'short','inside':None}.get(lag)
    bands = frame.get('bands',{}).get('1',{})
    lo, hi, c = bands.get('lower'), bands.get('upper'), frame['close']
    if (lag not in ('above','below','inside') or facts.get('bias') != bias
            or width not in ('expanding','contracting','flat') or phase not in PHASE
            or not pos(lo) or not pos(hi) or lo > hi
            or type(facts.get('inside')) is not bool or facts['inside'] != (lo <= c <= hi)
            or frame.get('sb_phase') != phase):
        return result
    if bias:
        outside = c > hi if bias == 'long' else c < lo
        if type(facts.get('outside')) is not bool or facts['outside'] != outside:
            return result
    result.update(closed_at=frame['closed_at'],close=c,phase=phase,bias=bias,
                  correction_direction=('short' if bias=='long' else 'long') if phase=='correction' and bias else None)
    span = frame.get('span') or {}
    sp, prev = span.get('last',{}), span.get('previous',{})
    if (span.get('status') == 'available' and sp.get('blue_position') in ('above','below','inside')
            and prev.get('blue_position') in ('above','below','inside')):
        info = {'status':'available','blue_position':sp['blue_position'],'previous_blue':prev['blue_position'],
                'red_research_only':True}
        event = span.get('signal_event')
        if isinstance(event,dict) and (event.get('pattern') in ('forward','reverse','undetermined')
                and type(event.get('age_bars')) is int and event['age_bars'] >= 0
                and type(event.get('grace_bars')) is int and event['grace_bars'] == GRACE.get(tf)
                and type(event.get('within_grace')) is bool
                and event['within_grace'] == (event['age_bars'] < event['grace_bars'])):
            info.update(event={k:event[k] for k in ('pattern','age_bars','grace_bars','within_grace')})
        result['span'] = info
    if direction not in SIGN:
        result.update(state='wait',reason='候補方向なし。終値撤退判定の対象外')
        return result
    sign = SIGN[direction]
    opposite = sign*(c-(lo if sign==1 else hi)) < 0
    own = sign*(c-(hi if sign==1 else lo)) > 0
    if bias is not None and bias != direction or opposite:
        result.update(state='exit',reason='反対側1σ終値超過' if opposite else '遅行基調が逆方向')
    elif bias == direction and own and facts.get('was_outside') is True:
        result.update(state='maintain',reason='遅行基調一致・順行1σ外継続')
    elif bias == direction and lo <= c <= hi and width == 'contracting':
        result.update(state='protect',reason='1σ内・帯収縮')
    else:
        result.update(state='wait',reason='継続根拠の追加確認待ち')
    # This is a possible next-bar reference, not a changed stop or a trailing order.
    key = 'reaction_low' if sign==1 else 'reaction_high'
    level = frame.get(key)
    if result['state'] in ('maintain','protect') and pos(level) and sign*(c-level)>0:
        result['protection_reference'] = level
    return result

def time_support(context, clock):
    if not isinstance(context,dict) or context.get('display_revision') != 2:
        return {'status':'unknown','frames':{}}
    try:
        if not validate_pair(context,clock):
            return {'status':'unknown','frames':{}}
        frames = {}
        for tf in ('d1','w1'):
            r = research_v2(context['timeframes'][tf]['source'],tf,clock)
            if r['status'] != 'observed':
                frames[tf]={'status':'unknown'}
                continue
            anchors={a['timestamp']:a for a in r['anchors']}
            frames[tf]={'status':'observed','basic':[
                {'kind':anchors[x['anchor_at']]['kind'],'anchor_at':x['anchor_at'],
                 'confirmed_at':anchors[x['anchor_at']]['confirmed_at'],
                 'age':x['age_inclusive'],'counts':x['counts']}
                for x in r['basic']],
                'equal_time':r['equal_time'],'cycles':r['cycles'],
                'price_confirmation':r['price_confirmation'],
                'approach':r['approach'],'lag_context':r['lag_context']}
        return {'status':'available','frames':frames}
    except (ValueError,TypeError,KeyError,IndexError,ArithmeticError,AttributeError):
        return {'status':'unknown','frames':{}}

def prior_support(previous, row):
    """Only validated continuity from same current generation, prior levels and times."""
    out={'status':'unknown','stop':None,'target':None,'order':'unknown'}
    if not isinstance(previous,dict) or any(previous.get(k)!=row[k] for k in ('pair','strategy')):
        return out
    old, cur=previous.get('previous',{}),previous.get('current',{})
    f=previous.get('previous_condition_followthrough',{})
    clock=row['evaluated_at']; before=f.get('saved_evaluated_at')
    if (f.get('status')!='observed_saved_candles' or f.get('through')!=clock
            or not closed(before,clock) or before>=clock
            or f.get('missing_or_unverified_m5_count')!=0
            or old.get('direction') not in SIGN or cur.get('direction')!=row.get('direction')
            or any(cur.get('price_plan',{}).get(k)!=row['price_plan'].get(k) for k in ('entry','stop','target','status'))
            or f.get('is_entry_or_fill') is not False):
        return out
    old_plan=old.get('price_plan',{})
    if (old_plan.get('stop')!=f.get('original_invalidation')
            or old_plan.get('target')!=f.get('original_target')):
        return out
    out['status']='observed_window'
    for k,event_key,level in [('stop','invalidation_touch',f.get('original_invalidation')),
                              ('target','target_touch',f.get('original_target'))]:
        ev=f.get(event_key)
        if ev is None:
            continue
        if not isinstance(ev,dict) or not pos(level) or ev.get('level')!=level:
            return {'status':'unknown','stop':None,'target':None,'order':'unknown'}
        a,b=ev.get('bar_opened_at'),ev.get('bar_closed_at')
        if (not closed(a,clock) or not closed(b,clock) or a<before or b-a!=300
                or a%300 or ev.get('is_close_based_withdrawal') is not False):
            return {'status':'unknown','stop':None,'target':None,'order':'unknown'}
        out[k]={'level':level,'opened_at':a,'closed_at':b}
    if out['stop'] and out['target']:
        s,t=out['stop']['opened_at'],out['target']['opened_at']
        out['order']='same_bar_unknown' if s==t else 'stop_first' if s<t else 'target_first'
    return out

def support(row, time, previous):
    direction=row['direction']; plan=row['price_plan']; clock=row['evaluated_at']
    state=('評価保留' if row['assessment']=='evaluation_pending' else '見送り'
           if row['assessment']=='skip' or plan['status'] in ('stopped','target_reached')
           else '分析時成立' if row['ready_to_consider'] is True and plan['status']=='ready'
           else '待機')
    base=row['reference_timeframe']; signal=plan.get('signal_tf')
    frames=row['murphy_inputs']
    main=frame_support(frames.get(base),base,direction,clock)
    local=(frame_support(frames.get(signal),signal,direction,clock) if signal in TIMEFRAMES[row['strategy']][3:]
           else {'tf':None,'state':'unknown','reason':'実際の仕掛け足未確認','closed_at':None,
                 'protection_reference':None,'span':{'status':'unknown'}})
    stop, target, price=plan.get('stop'),plan.get('target'),plan.get('current')
    verified_price=(closed(plan.get('price_closed_at'),clock) and pos(price)
                   and plan.get('price_timeframe') in frames
                   and frames[plan['price_timeframe']].get('closed_at')==plan['price_closed_at']
                   and frames[plan['price_timeframe']].get('close')==price
                   and frames[plan['price_timeframe']].get('status')=='available')
    sign=SIGN.get(direction)
    status={k:'unknown' for k in ('stop','target')}
    if verified_price and sign:
        if pos(stop):
            status['stop']='at_reference_price' if sign*(price-stop)<=0 else 'not_at_reference_price_path_unknown'
        if pos(target):
            status['target']='at_reference_price' if sign*(price-target)>=0 else 'not_at_reference_price_path_unknown'
    if row.get('expiry_v2')=='invalid':
        status['stop']='guard_invalidated'  # saved guard, not an inferred fill
    conflict=(status['stop'] in ('at_reference_price','guard_invalidated')
              and (main['state']=='maintain' or local['state']=='maintain'))
    return {'pair':row['pair'],'strategy':row['strategy'],'evaluated_at':clock,
            'state':state,'direction':direction,'phase':main.get('phase'),'bias':main.get('bias'),
            'correction_direction':main.get('correction_direction'),'main':main,'local':local,
            'time':time,'price_stop':status['stop'],'objective':status['target'],
            'price_verified':verified_price,'prior':prior_support(previous,row),'conflict':conflict,
            'hold_reason':row.get('hold_reason'),'decision_reason':row['grade_reason'],
            'entry_condition':row['entry_condition'],'price_plan':deepcopy(plan),'position':'unknown','execution_authority':'none'}

def time_text(time, compact=False):
    if time['status']!='available':
        return 'D1/W1時間参考未確認'
    lines=[]
    for tf,item in time['frames'].items():
        if item['status']!='observed':
            lines.append(tf.upper()+'未確認');continue
        hits=[x for x in item['basic'] if x['counts']]
        labels=[('高値' if x['kind']=='high' else '安値')+f"{x['age']}本目" +
                ('起点 '+ts(x['anchor_at'])+' 確認 '+ts(x['confirmed_at']) if not compact else '')
                for x in hits]
        if any(x['near'] for x in item['equal_time']):labels.append('対等時間候補')
        if any(x['near'] for x in item['cycles']):labels.append('周期候補')
        note=TIME_PRICE.get(item['price_confirmation'],'価格根拠未確認')
        if not compact:
            change=item['approach'].get('close_change_last_three')
            if type(change) in (int,float):
                note+='／直近3間隔 '+('上向き' if change>0 else '下向き' if change<0 else '横ばい')
            lag='・'.join(f"{x['intervals']}間隔{'同方向' if x['relationship']=='same' else '逆方向' if x['relationship']=='opposite' else '横ばい'}" for x in item['lag_context'])
            if lag:note+='／遅行参考 '+lag
        lines.append(tf.upper()+' '+('・'.join(labels) or '節目候補なし')+'／'+note)
    return '；'.join(lines)+'（両端込み・独自近似、方向/許可には使わない）'

def _price_state(ref):
    return {'unknown':'未確認','at_reference_price':'保存価格が水準に到達',
            'not_at_reference_price_path_unknown':'保存価格は水準外・途中不明',
            'guard_invalidated':'保存ガードで失効'}[ref]

def _span_text(data):
    if data['status']!='available':return 'Span未確認'
    ev=data.get('event')
    return '青位置 '+{'above':'上','below':'下','inside':'一致'}[data['blue_position']]+(
        '／'+{'forward':'順行','reverse':'逆行','undetermined':'未判定'}[ev['pattern']]+
        f"点灯 {ev['age_bars']}/{ev['grace_bars']}本"+('猶予内' if ev['within_grace'] else '猶予外') if ev else '')

def _frame_text(data, pair, clock):
    """A compact, time-labelled reference, not a change to the initial stop."""
    state=data['state']
    label={'maintain':'1σ外継続','protect':'1σ内収縮・保護検討',
           'exit':'撤退参考（'+data['reason']+'）','wait':'継続未確認',
           'unknown':'未確認'}[state]
    text=(data['tf'] or '足').upper()+' '+label
    if data['closed_at']:
        dt=datetime.fromtimestamp(data['closed_at'],JST)
        today=datetime.fromtimestamp(clock,JST)
        text+=' '+dt.strftime('%H:%M' if dt.date()==today.date() else '%m/%d %H:%M')
    if data.get('protection_reference') is not None:
        level=data['protection_reference']
        text+='・前足高安参考 '+f"{level:.{price_places(pair,{level,data.get('close',level)})}f}"
    return text

def _condition_text(row, data):
    # Compress only exact fixed phrases; arbitrary conditions remain intact.
    value=row['entry_condition']
    suffix='。終値撤退は別判定'
    tf=row['price_plan'].get('signal_tf')
    if tf and data['state']=='分析時成立' and value.endswith(suffix):
        value=value[:-len(suffix)]
        for word in ('安値','高値'):
            value=value.replace(f'。{tf.upper()}の確定足{word}が初期価格ストップ',
                                f'｜停止根拠 {tf.upper()}{word}')
    return value.replace('下位足の方向側1σ外継続・再開を確認','下位SB順行1σ外・再開').replace(
        '調整中。下位足の再拡大と青色スパン回復を確認','調整中：下位SB再拡大・青Span回復')

def _current_wait_text(row, data):
    """Explain only the saved current decision; never infer a previous hold.

    Mirrors the documented lower-frame eligibility checks for display only.
    Unknown or contradictory evidence is not turned into a reason.
    """
    condition = row['entry_condition']
    hold = row.get('hold_reason')
    if hold in HOLD_CONDITIONS:
        explanation = HOLD_CONDITIONS[hold]
        return '現行待機：'+explanation+('｜確認条件：'+condition if condition != explanation else '')
    if row.get('expiry_v2') == 'hold':
        return '現行待機：'+condition
    expected = {
        '下位足の方向側1σ外継続・再開を確認': False,
        '調整中。下位足の再拡大と青色スパン回復を確認': True,
    }
    check = expected.get(condition)
    direction = row.get('direction')
    if (condition not in expected or direction not in SIGN
            or row.get('ready_to_consider') is not False
            or row.get('price_plan', {}).get('status') != 'waiting'):
        return '現行待機理由未確認｜確認条件：'+condition
    frames = row['murphy_inputs']
    base = frames.get(row['reference_timeframe'], {})
    if (base.get('sb_phase') == 'correction') != check:
        return '現行待機理由未確認｜確認条件：'+condition
    sign = SIGN[direction]
    own, opposite = ('above','below') if sign == 1 else ('below','above')
    reasons = []
    for tf in TIMEFRAMES[row['strategy']][-2:]:
        frame = frames.get(tf, {})
        current = frame.get('direction')
        phase = frame.get('sb_phase')
        if frame.get('status') != 'available' or not closed(frame.get('closed_at'), row['evaluated_at']):
            reason = '確定足/SB未確認'
        elif current is None:
            reason = SIDE[direction]+'方向未成立'+('（'+PHASE[phase]+'）' if phase in PHASE else '')
        elif current != direction:
            reason = SIDE[current]+'方向（逆行）' if current in SIGN else '方向未確認'
        elif check and phase != 'resume':
            reason = '再開局面未成立'
        elif check:
            span = frame.get('span') or {}
            last = span.get('last', {}).get('blue_position')
            previous = span.get('previous', {}).get('blue_position')
            if last not in ('above','below','inside') or previous not in ('above','below','inside'):
                reason = '青Span回復未確認'
            elif (last, previous) != (own, opposite):
                reason = '青Span回復未成立'
            else:
                reason = None
        else:
            reason = None
        if reason is None:
            entry = frame.get('close')
            stop = frame.get('reaction_low' if sign == 1 else 'reaction_high')
            if not pos(entry) or not pos(stop):
                reason = '初期停止根拠未確認'
            elif sign*(entry-stop) <= 0:
                reason = '初期価格停止幅未成立'
            else:
                # Matching saved prerequisites without a recorded hold cannot
                # explain a waiting decision. Do not make up a blocker.
                return '現行待機理由未確認｜確認条件：'+condition
        reasons.append(tf.upper()+' '+reason)
    return ('現行待機：'+'／'.join(reasons)+'｜確認条件：'+_condition_text(row,data))


def _time_brief(time):
    """Retain price evidence and time hits without repeating the common caution."""
    text=time_text(time,True).removesuffix('（両端込み・独自近似、方向/許可には使わない）')
    parts=text.split('；')
    if len(parts)==2 and parts[0].startswith('D1 ') and parts[1].startswith('W1 ') and parts[0][3:]==parts[1][3:]:
        return 'D1/W1 '+parts[0][3:]
    return text

def _render(outlook, rows, metadata, previous, scores, target, *, compact):
    from .murphy_report import _strength, _concentration, _delivery_fundamentals, _profit_outlook
    clock=outlook['evaluated_at']
    count=outlook['assessment_counts']
    states=Counter(d['state'] for d in metadata.values())
    lines=[f'# FX監視候補｜{ts(target)}（分析 {ts(clock)}）',
           f"全32：検討{count['review']}（成立{states['分析時成立']}／待機{states['待機']}）"
           f"・見送り{states['見送り']}・評価保留{states['評価保留']}",
           '**共通注意** 成立は分析時点。報告時の有効性、現在値、約定・保有は未確認。'
           ' 保存後の経路・残り停止幅を確認。価格停止と終値条件は別、利益目安は固定利確でない（RRは費用前・実費不明）。',
           '主軸SB・通常下位SB、調整は青Span回復。赤Span独立窓は隔離研究のみ。'
           '終値・前足高安は参考（停止変更・分割指示なし）。時間は両端込み・独自近似、補助とともに許可に使わない。'
           ' デイトレ日内完結：終了時刻は利用者判断・未確認。']
    # Existing review count includes stopped plans; retain independent state totals.
    if count['skip']!=states['見送り'] or count['review']!=states['分析時成立']+states['待機']:
        lines[1]=(f"全32：検討{count['review']}・見送り{count['skip']}・評価保留{count['evaluation_pending']}｜"
                  f"状態：成立{states['分析時成立']}・待機{states['待機']}・見送り{states['見送り']}・保留{states['評価保留']}")
    holds=Counter(d['hold_reason'] for d in metadata.values() if d['hold_reason'])
    if holds:lines.append('保留：'+'／'.join(f'{HOLD_CONDITIONS.get(k,k)} {n}件' for k,n in sorted(holds.items())))
    if c:=_concentration(rows):lines.append('**通貨集中の注意** '+c+'（候補件数）')
    if scores and scores.get('ranking'):
        lines.append('24h相対強弱 '+'｜'.join(f"{c} {scores['scores'][c]:+.4f}" for c in scores['ranking']))
    else:lines.append('通貨強弱未確認（全体）')
    facts, events=_delivery_fundamentals(rows,clock)
    # Currency-specific dates are listed once; every warning returned by the
    # approved producer helper survives both presentations.
    warnings=list(dict.fromkeys(f'{c} {title} {date}' for c,items in sorted(events.items())
                               for title,date in items))
    lines.append('**重要日程** '+('／'.join(warnings) if warnings else '保存範囲で未確認・なしとは断定しない'))
    sections={'swing':[],'daytrade':[]}
    all_prior_unknown=bool(rows) and all(metadata[(r['pair'],r['strategy'])]['prior']['status']=='unknown' for r in rows)
    all_strength_unknown=bool(rows) and all(r.get('currency_strength_context',{}).get('status')!='available' or not r.get('currency_strength_context',{}).get('display_scores') for r in rows)
    if all_prior_unknown:lines.append('前回経路：全掲載候補で未確認')
    if all_strength_unknown:lines.append('ペア別も全掲載候補で未確認')
    for row in rows:
        key=(row['pair'],row['strategy']); d=metadata[key]; pair=row['pair']; plan=row['price_plan']
        places=price_places(pair,{plan[k] for k in ('current','entry','stop','target') if pos(plan.get(k))})
        def price(k):return f"{plan[k]:.{places}f}" if pos(plan.get(k)) else '未確定'
        head=f"### {pair[:3]}/{pair[3:]}｜{row['grade'] or '評価なし'}｜{SIDE[d['direction']]}｜{d['state']}"
        condition=_current_wait_text(row,d) if d['state']=='待機' else _condition_text(row,d)
        base=f"SB基調{SIDE[d['bias']]}・{PHASE.get(d['phase'],'未確認')}"
        if d['correction_direction']:base+='（調整方向概念 '+SIDE[d['correction_direction']]+'、候補とは別）'
        reason=row['grade_reason']
        # Remove only duplicate exact descriptions when the displayed phase
        # already establishes them; preserve opposed upper-frame cautions.
        if d['phase']=='trend':reason=reason.removeprefix('主軸SBのトレンドを確認').lstrip('。')
        if d['phase']=='correction':reason=reason.removeprefix('主軸は調整局面').lstrip('。')
        card=[head,'- **根拠／待機** '+base+'｜'+condition+('｜'+reason if reason and reason!=condition else '')]
        if d['hold_reason'] and HOLD_CONDITIONS.get(d['hold_reason'],d['hold_reason']) not in condition:
            card[-1]+='｜'+HOLD_CONDITIONS.get(d['hold_reason'],d['hold_reason'])
        price_line=[]
        if d['state']=='分析時成立':
            risk=plan.get('risk_pips')
            price_line.append(f"入口 {price('entry')}｜初期価格停止 {price('stop')}｜利益目安 "+_profit_outlook(row,True,places))
            price_line.append((f"幅 {risk}pips" if pos(risk) else '初期幅未確認')+
                              (f"・RR 1:{plan['rr']}" if pos(plan.get('rr')) else '・RR未確定'))
            if pos(risk) and risk<5:price_line.append(f"狭い停止幅、仮定往復1pipで幅の{100/risk:.0f}%")
        # Waiting candidates retain any real reference levels; never invent entry.
        elif d['state']=='待機':
            # Keep actual reference levels, but group unset plan parts on one
            # line; missing levels are never an assertion of non-arrival.
            fields = (('entry','入口'),('stop','停止'),('target','利益目安'))
            known = [label+' '+price(k) for k,label in fields if pos(plan.get(k))]
            missing = [label for k,label in fields if not pos(plan.get(k))]
            if known:
                price_line.append('条件参考 '+'・'.join(known))
            if missing:
                suffix = '；価格停止・第1利益観測未確認' if not known and d['price_stop']==d['objective']=='unknown' else ''
                price_line.append('価格計画未確定（'+'・'.join(missing)+suffix+'）')
        elif pos(plan.get('entry')) or pos(plan.get('stop')) or pos(plan.get('target')):
            price_line.append(f"条件参考 入口 {price('entry')}｜停止 {price('stop')}｜利益目安 {price('target')}")
        if d['price_verified']:price_line.append(f"保存 {price('current')} {plan['price_timeframe'].upper()} {ts(plan['price_closed_at'])}")
        else:price_line.append('保存価格・時刻未確認')
        card.append('- **価格** '+'｜'.join(price_line))
        stop,obj=d['price_stop'],d['objective']
        if stop==obj:
            price_status='価格停止/第1利益観測：'+_price_state(stop)
        else:
            price_status='価格停止：'+_price_state(stop)+'／第1利益観測：'+_price_state(obj)
        if (d['state']=='待機' and stop==obj=='unknown'
                and not any(pos(plan.get(k)) for k in ('entry','stop','target'))):
            # Already stated in the grouped price line. Retain both close-based
            # references, including any real protection levels.
            price_status = ''
        card.append('- **撤退・保護** '+(price_status+'｜' if price_status else '')+
                    '主軸終値参考 '+_frame_text(d['main'],pair,clock)+
                    '／局所終値参考 '+_frame_text(d['local'],pair,clock))
        prior=d['prior']; notes=[]
        if d['conflict']:notes.append('競合：価格停止/失効の確認を優先、終値継続を入口許可にしない')
        if prior['status']=='observed_window':
            if prior['stop']:notes.append('前回案：価格停止水準到達 '+ts(prior['stop']['closed_at']))
            if prior['target']:notes.append('前回案：利益目安到達 '+ts(prior['target']['closed_at']))
            if prior['order']=='same_bar_unknown':notes.append('前回同一足で両水準到達・順序不明')
            if not prior['stop'] and not prior['target']:notes.append('前回案：確認範囲で到達観測なし')
        elif not all_prior_unknown:notes.append('前回経路未確認')
        old=previous.get(key,{})
        if old:
            from .murphy_report import _previous_change
            old_view=deepcopy({k:v for k,v in old.items() if k!='previous_condition_followthrough'})
            # Only an identical previous condition is redundant; preserve other prior warnings.
            if old_view['previous'].get('entry_condition')==row['entry_condition']:
                old_view['previous'].pop('entry_condition',None)
            notes.append('前回比較 '+_previous_change(old_view,include_plan_status=True))
        if notes:card.append('- **注意** '+'｜'.join(notes))
        # Both formats expose Span and D1/W1 evidence, especially missing data,
        # without repeating common method warnings or complete raw observations.
        detail=['主軸'+_span_text(d['main']['span']),'局所'+_span_text(d['local']['span']),_time_brief(d['time'])]
        if not compact:
            detail.append(' '.join(tf.upper()+{'long':'↑','short':'↓',None:'→'}[row['murphy_inputs'][tf].get('direction')]
                          if row['murphy_inputs'][tf]['status']=='available' else tf.upper()+'？' for tf in TIMEFRAMES[row['strategy']]))
            if not all_strength_unknown:detail.append(_strength(row,explain=False,gauge=False))
        else:
            st=row.get('currency_strength_context',{})
            if (st.get('status')!='available' or not st.get('display_scores')) and not all_strength_unknown:detail.append('通貨強弱未確認')
            elif st.get('relation')=='opposed':detail.append('通貨強弱逆行')
            # Missing upper-frame data remains visible in compact presentation.
            missing=[tf.upper() for tf in TIMEFRAMES[row['strategy']] if row['murphy_inputs'][tf]['status']!='available']
            if missing:detail.append('未確認足 '+ '・'.join(missing))
        card.append('- **参考** '+'｜'.join(detail))
        section={'pair':pair,'strategy':row['strategy'],'heading':head.removeprefix('### '),
                 'excluded_target_reached':False,'text':'\n'.join(card)}
        sections[row['strategy']].append(section)
    for strategy,label in [('swing','スイング'),('daytrade','デイトレ')]:
        lines.append('## '+label+' TOP3')
        lines.extend(c['text'] for c in sections[strategy])
        if not sections[strategy]:lines.append('掲載候補なし（全件見送りとは限らない）')
    if facts and not compact:
        # Important dates already shown above; retain optional official source links.
        lines.extend(f for f in facts if ' 重要イベント ' not in f and not f.startswith('政策姿勢・'))
    if compact:lines.append('簡潔版：補足スコア・政策資料詳細は同世代保存評価。')
    lines.append('政策・日程は保存範囲、政策姿勢・急変動リスク未評価。詳細は同世代保存評価。')
    return '\n\n'.join(lines),sections

def candidate_task_report(report,strength,slot,continuity,outlook,*,force_compact=False):
    """Producer projection only. All 32 structured supports; original records unchanged."""
    source,blob=report['source'],report['snapshot_git_blob_sha']
    unavailable={'schema':'saved_task_report_v1','status':'unavailable','source':source,
                 'snapshot_git_blob_sha':blob,'report_text':None,'sections':{}}
    def same(v,status):
        return isinstance(v,dict) and v.get('source')==source and v.get('snapshot_git_blob_sha')==blob and v.get('status')==status
    clock=outlook.get('evaluated_at')
    if (not isinstance(source,dict) or source.get('source_repository')!='nyancoworks/fx-monitor'
            or not isinstance(source.get('source_commit'),str) or not re.fullmatch(r'[0-9a-f]{40}',source['source_commit'])
            or type(source.get('run_id')) is not int or source['run_id']<=0
            or not isinstance(blob,str) or not re.fullmatch(r'[0-9a-f]{40}',blob)
            or not isinstance(slot,dict) or type(slot.get('target_scheduled_for')) is not int):
        return unavailable
    if (report.get('schema')!='saved_strategy_report_v1' or not same(report,'saved') or not same(slot,'assigned') or type(clock) is not int
            or source.get('evaluated_at')!=clock or not closed(clock,slot.get('target_scheduled_for',0))
            or clock>=slot['target_scheduled_for'] or outlook.get('murphy_profile_version')!=2):
        return unavailable
    records=outlook['strategy_assessments']
    keys=[(r['pair'],r['strategy']) for r in records]
    if (len(keys)!=32 or set(keys)!={(p,s) for p in PAIR_KEYS for s in TIMEFRAMES}
            or any(r.get('method_version')!=METHOD or r.get('evaluated_at')!=clock
                   or r.get('assessment') not in STATES for r in records)
            or dict(Counter(r['assessment'] for r in records))!={k:v for k,v in outlook['assessment_counts'].items() if v}
            or set(outlook['assessment_counts'])!=STATES
            or report.get('assessment_counts')!=outlook['assessment_counts']
            or report.get('assessment_summaries')!=[{k:r.get(k) for k in ('pair','strategy','assessment','grade','direction')} for r in records]):
        return unavailable
    previous={}
    if same(continuity,'saved'):
        old=continuity.get('previous_source',{})
        if (old.get('source_repository')==source['source_repository'] and closed(old.get('evaluated_at'),clock)
                and old['evaluated_at']<clock and old.get('run_id')!=source['run_id']):
            for r in continuity.get('rows',[]):
                # Keep comparison even if the path cannot be bound. Do not preserve raw events in that case.
                r=deepcopy(r)
                if (continuity.get('followthrough_status')!='same_snapshot_saved_candles_checked'
                        or r.get('previous_condition_followthrough',{}).get('saved_evaluated_at')!=old['evaluated_at']):
                    r.pop('previous_condition_followthrough',None)
                previous[(r['pair'],r['strategy'])]=r
    times={p:time_support(outlook.get('activate_time_context',{}).get(p),clock) for p in PAIR_KEYS}
    metadata={(r['pair'],r['strategy']):support(r,times[r['pair']],previous.get((r['pair'],r['strategy']))) for r in records}
    scores=strength['currency_strength'] if same(strength,'saved') else {}
    rows=selected(outlook)
    body,sections=_render(outlook,rows,metadata,previous,scores,slot['target_scheduled_for'],compact=force_compact)
    if not force_compact and len(body.encode('utf-8'))>LIMIT:
        body,sections=_render(outlook,rows,metadata,previous,scores,slot['target_scheduled_for'],compact=True)
    if len(body.encode('utf-8'))>LIMIT:
        return unavailable
    return dict(unavailable,status='saved',target_scheduled_for=slot['target_scheduled_for'],
                assessment_counts=outlook['assessment_counts'],report_text=body,sections=sections,
                support_candidate_v1=list(metadata.values()))
