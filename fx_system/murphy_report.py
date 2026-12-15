"""Render Issue #124 cards using only same-generation saved evidence."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import math
import re

from .activate_time import swing_line
from .economic_calendar_report import _event_clock
from .murphy_profile import TIMEFRAMES, selected, price_places

JST = timezone(timedelta(hours=9))
LABELS = {'swing': 'スイング', 'daytrade': 'デイトレード'}
DIRECTIONS = {'long': '↑', 'short': '↓', None: '→'}
STATES = {'ready': '仕掛け条件観測済み・現在値を再確認', 'waiting': '条件待ち',
          'stopped': '見送り・停止水準到達', 'target_reached': '見送り・目標到達',
          'unavailable': '価格計画未確認'}


def _clock(value):
    return datetime.fromtimestamp(value, JST).strftime('%m/%d %H:%M JST')


def _number(value):
    return f'{value:.8f}'.rstrip('0').rstrip('.') if value is not None else '未確認'


def _strength(record, *, explain=True, gauge=True):
    context = record['currency_strength_context']
    scores = context.get('display_scores')
    if context['status'] != 'available' or not scores:
        return '通貨強弱未確認'
    changes = context.get('display_changes', {})
    relation = {'aligned': '整合', 'opposed': '逆行', 'balanced': '均衡',
                'not_directional': '方向未確定'}[context['relation']]
    currencies = (record['pair'][:3], record['pair'][3:])
    scale = max(abs(scores[c]) for c in currencies)
    lines = []
    for currency in currencies:
        value, change = scores[currency], changes.get(currency)
        arrow = '？' if change is None else '↑' if change > 1e-8 else '↓' if change < -1e-8 else '→'
        size = round(4 * abs(value) / scale) if scale else 0
        left = size if value < 0 else 0
        right = size if value > 0 else 0
        bar = '·' * (4-left) + '■' * left + '│' + '■' * right + '·' * (4-right)
        lines.append(f'{currency} {bar+" " if gauge else ""}{value:+.4f} {arrow}')
    result = '／'.join(lines) + f'｜差 {context["difference"]:+.4f}｜{relation}'
    hours = context["lookback_h1_bars"]
    if explain:
        return result + (f'（{hours}時間、対数変化率の相対推定、'
                         '各端は両通貨の絶対値の最大、矢印は比較可能な前の同期間）')
    return result + f'（{hours}時間）'


def _fundamentals(record, *, delivery_details=False):
    context = record.get('economic_calendar_context', {})
    if delivery_details and 'official' in context:
        return _official_fundamentals(context['official'], record['pair'])
    pair = record['pair']
    currencies = (pair[:3], pair[3:])
    facts = context.get('policy_reference', {}).get('facts', [])
    policies, rates, dates = [], [], []
    for currency in currencies:
        candidates = [fact for fact in facts if fact['currency'] == currency]
        if not candidates:
            policies.append(f'{currency} ⚪ 不明・政策資料なし')
            continue
        fact = max(candidates, key=lambda item: (item['published_date'], item['observed_at_utc']))
        rate = fact['rate_text']
        decision = {'raised': '引上げ', 'lowered': '引下げ', 'held': '据置き',
                    'changed': '変更'}[fact['decision']]
        if delivery_details:
            policies.append(f'{currency} {fact["source_name"][:35]} '
                            f'{fact["instrument"][:40]} {rate[:32]}（{decision}、公表 {fact["published_date"]}、'
                            f'資料確認 {_clock(fact["observed_at_utc"])}）')
        else:
            policies.append(f'{currency} ⚪ 不明・{fact["source_name"][:35]} '
                            f'{fact["instrument"][:40]} {rate[:32]}（{decision}、{fact["published_date"]}）')
        match = re.fullmatch(r'\s*(-?\d+(?:\.\d+)?)\s*%\s*', rate)
        if len(candidates) == 1 and match and fact.get('effective_date'):
            rates.append(float(match[1]))
            dates.append(fact['effective_date'])
    diff = f'保存公表値の差 {rates[0]-rates[1]:+.2f}ポイント（適用日 {dates[0]} / {dates[1]}）' if len(rates) == 2 else '比較可能な金利差は未確認'
    events = [event for event in context.get('events', []) if event.get('timing') in ('upcoming', 'uncertain')
              and event.get('provider_status') != 'cancelled']
    events.sort(key=lambda item: (item.get('impact') != 'high', item.get('scheduled_at_utc') or float('inf')))
    events_text = '／'.join(
        f'{event["currency"]} {str(event.get("title") or event.get("name") or "名称未確認")[:42]} '
        f'{_event_clock(event, _clock)}（{"重要" if event.get("impact") == "high" else "関連"}'
        f'{"・古い出典" if event.get("freshness") == "stale" else ""}）'
        for event in events[:2])
    risk = '⚠️ 重要指標の急変動に注意' if any(e.get('impact') == 'high' for e in events) else '急変動リスク未確認'
    observed = context.get('observed_at_utc')
    age = f'{_clock(observed)}取得、鮮度・網羅性未検証' if observed else '取得・鮮度未確認'
    relation = 'テクニカルとの関係 不明'
    if delivery_details:
        relation = '政策資料の最新性未検証。方向判断への影響は未評価'
        age = f'Finance Calendarの保存済み最終取得 {_clock(observed)}、鮮度・網羅性未検証' if observed else 'カレンダー取得・鮮度未確認'
        if context.get('collection_reason') == 'provider_payment_required':
            age = '今回取得不可（提供元が支払いを要求）｜' + age
        elif context.get('collection_status') == 'unavailable':
            age = '今回取得不可｜' + age
    return ('／'.join(policies) + f'｜{diff}｜{relation}\n'
            f'  {events_text or "関連する保存予定未確認"}｜{risk}｜{age}')


def _official_fundamentals(official, pair):
    label = {'saved': '取得済み', 'unavailable': '今回取得失敗', 'unverified': '今回取得未確認'}

    def acquisition(value):
        status = '今回取得未確認' if official.get('refresh_failed') else label[value['status']]
        observed = value.get('observed_at_utc')
        return f'{status}・最終成功 {_clock(observed)}' if observed else status

    lines = []
    currencies = (pair[:3], pair[3:])
    for currency in currencies:
        rate, policy = official['rates'][currency], official['policy'][currency]
        numeric = (f'{rate["value"]}%（観測日 {rate["date"]}、{rate["observation_age_days"]}日前）'
                   if 'value' in rate else '未確認')
        decision = f'{policy["date"]} 公表資料' if 'date' in policy else '公表資料未確認'
        lines.append(f'{currency} {rate["instrument"]} {numeric}（BIS、{acquisition(rate)}）'
                     f'／{policy["bank"]} {decision}（{acquisition(policy)}）')
    difference = official.get('difference')
    lines.append(f'{difference["date"]}の翌日物目標金利差（左−右）{difference["points"]}ポイント'
                 if difference else '比較可能な金利差は未確認')
    for currency in currencies:
        seen = False
        for name, calendar in official['calendars'].items():
            if calendar['currency'] != currency:
                continue
            seen = True
            clock = official['evaluated_at']
            date_here = datetime.fromtimestamp(clock, timezone.utc).date().isoformat()
            events = [e for e in calendar['events'] if
                      (e['scheduled_at_utc'] > clock if e['scheduled_at_utc'] is not None else e['date'] >= date_here)]
            if name == 'BoJ':
                events.sort(key=lambda e: e['title'] != 'Statement on Monetary Policy')
            dates = '／'.join(f'{e["title"]} {_event_clock(e, _clock)}'
                            + (f'（出典 {e["timezone"]}）' if e['timezone'] else '') for e in events[:2])
            lines.append(f'{currency} {name}公式日程 {dates or "直近の予定は未確認"}'
                         f'（{acquisition(calendar)}、対象限定）')
        if not seen:
            lines.append(f'{currency} 公式発表予定は未確認')
    lines.append('政策姿勢・テクニカル方向との関係・急変動リスクは未評価')
    return '\n  '.join(lines)


def _supplement(base):
    bars = base.get('macd', [])
    histograms = [bar['histogram'] for bar in bars]
    histogram = histograms[-1] if histograms else None
    arrow = ''
    if len(histograms) == 2 and None not in histograms:
        previous, current = histograms
        arrow = ' ↑' if current > previous else ' ↓' if current < previous else ' →'
    values = base.get('rci', {})
    return 'MACDヒストグラム '+_number(histogram)+arrow+'｜RCI '+ ' / '.join(
        f'{period} {_number(values.get(period, {}).get("value"))}' for period in ('9', '26', '52'))


def _technical_context(base):
    span = base.get('span', {})
    blue_side = {'above': '上', 'below': '下', 'inside': '一致'}.get(
        span.get('last', {}).get('blue_position'), '未確認')
    sb_phase = {'gradual_trend': '緩やかなトレンド', 'trend':'トレンド', 'expanding_trend':'拡大トレンド',
                'breakout': '放れ初動', 'breakout_watch': '放れ確認待ち', 'resume': '回帰候補',
                'compression': '収縮', 'correction': '調整', 'range': 'もみ合い', 'transition':'移行'}.get(base.get('sb_phase'), '未確認')
    return span, blue_side, sb_phase


def _previous_change(previous, *, include_plan_status=False):
    changes = [label for key, label in (
        ('direction', '方向'), ('grade', '評価'), ('entry_condition', '仕掛け条件'),
        ('price_plan', '価格計画'),
        ('reference_levels', '目標水準')) if key in previous.get('changed_fields', [])]
    change_text = '・'.join(changes)+'に変化' if changes else '同方向・同評価・同水準' if previous else '比較未確認'
    if previous:
        old, new = previous['previous'], previous['current']
        if include_plan_status:
            before = old.get('price_plan', {}).get('status')
            after = new.get('price_plan', {}).get('status')
            if before != after:
                stages = {'ready': '分析時に成立', 'waiting': '条件待ち', 'stopped': '撤退水準到達',
                          'unavailable': '評価・価格計画未確認'}
                change_text += f'／仕掛け {stages.get(before, "未確認")} → {stages.get(after, "未確認")}'
        if 'direction' in previous['changed_fields']:
            labels = {'long': '買い', 'short': '売り', None: '方向なし'}
            change_text += f'／{labels.get(old.get("direction"), "不明")} → {labels.get(new.get("direction"), "不明")}'
        if 'grade' in previous['changed_fields']:
            change_text += f'／評価 {old.get("grade") or "なし"} → {new.get("grade") or "なし"}'
        if 'entry_condition' in previous['changed_fields'] and old.get('entry_condition'):
            change_text += '／前回条件 ' + old['entry_condition']
        if 'previous_rank' in previous and 'current_rank' in previous:
            prior_rank, current_rank = previous['previous_rank'], previous['current_rank']
            if prior_rank != current_rank:
                prior_label = f'{prior_rank}位' if prior_rank else 'TOP3圏外'
                current_label = f'{current_rank}位' if current_rank else 'TOP3圏外'
                change_text += f'／順位 {prior_label} → {current_label}'
    follow = previous.get('previous_condition_followthrough', {})
    levels = [label for name, label in (('invalidation_touch', '前回損切り'),
                                        ('target_touch', '前回利確目安'))
              if follow.get(name)]
    if levels:
        change_text += '／'+'・'.join(levels)+'への到達を保存足で観測'
    return change_text


def _card(record, time_context, previous, *, delivery_details):
    pair, strategy = record['pair'], record['strategy']
    direction, plan = record['direction'], record['price_plan']
    action = {'long': '🟢 買い', 'short': '🔴 売り', None: '⚪ 見送り'}[direction]
    label = STATES[plan['status']]
    heading = f'{pair[:3]}/{pair[3:]}｜{LABELS[strategy]}｜{action} {record["grade"] or ""}｜{label}'
    frame = record['murphy_inputs']
    base = frame[record['reference_timeframe']]
    price = _number(plan['current'])
    if plan['price_closed_at']:
        price += f'（{plan["price_timeframe"].upper()} {_clock(plan["price_closed_at"])}確定）'
    timing = ' '.join(tf.upper()+(
        DIRECTIONS[frame[tf].get('direction')] if frame[tf]['status'] == 'available' else '？')
        for tf in TIMEFRAMES[strategy])
    lines = [f'### {heading}', f'- **現在価格の参考** {price}']
    if record['method_version'] == 'murphy_sb_span_v2':
        target = _number(plan['target']) if plan['target'] is not None else '未確定'
        lines.append(f'- **価格計画** 🛑 損切り {_number(plan["stop"])} → ▶ エントリー目安 {_number(plan["entry"])} → 🎯 利確目安 {target}')
        if plan['risk_pips'] is not None:
            risk = f'リスク {plan["risk_pips"]} pips'
            if plan['rr'] is not None:
                risk += f'／リワード {plan["reward_pips"]} pips、RR 1:{plan["rr"]}・費用前'
            lines.append('- ' + risk)
        lines.append(f'- **条件** {record["entry_condition"]}')
    elif plan['entry'] is not None:
        lines += [
            f'- **価格計画** 🛑 損切り {_number(plan["stop"])} → ▶ エントリー目安 {_number(plan["entry"])}'
            f' → 🎯 利確目安 {_number(plan["target"])}（リスク {_number(plan["risk_pips"])} pips'
            f'／リワード {_number(plan["reward_pips"])} pips、RR 1:{_number(plan["rr"])}・費用前）',
            f'- **条件** 基準 {_number(plan["trigger_level"])}。{record["entry_condition"]}。損切りは価格到達時',
        ]
    else:
        lines.append(f'- **条件** {record["entry_condition"]}')
    span, blue_side, sb_phase = _technical_context(base)
    change_text = _previous_change(previous)
    lines += [
        f'- **時間足** {timing}｜{record["reference_timeframe"].upper()} SB {sb_phase}、価格は青色スパンの{blue_side}。{record["grade_reason"]}',
        f'- **補助** {_supplement(base)}｜前回比 {change_text}',
        f'- **通貨強弱** {_strength(record)}',
        f'- **ファンダメンタルズ** {_fundamentals(record, delivery_details=delivery_details)}',
    ]
    event = span.get('signal_event')
    age = (f'{record["reference_timeframe"].upper()}のスパン信号変化から確定足{event["age_bars"]}本'
           if event else '主軸スパンの変化経過は未確認')
    timing_note = '／'+swing_line(time_context) if strategy == 'swing' else ''
    lines.append('- **時間分析** '+age+timing_note)
    return {'pair': pair, 'strategy': strategy, 'heading': heading,
            'excluded_target_reached': False, 'text': '\n'.join(lines)}


def render(outlook, *, include_all=False, strength=None, previous=None, target=None,
           delivery_details=False):
    counts = outlook['assessment_counts']
    title = _clock(target) if target else '保存評価'
    lines = [f'# FX監視候補｜{title}（{_clock(outlook["evaluated_at"])}保存）',
             f'32評価｜検討 {counts["review"]}、見送り {counts["skip"]}、評価保留 {counts["evaluation_pending"]}']
    if strength is not None:
        from .strength_export import render_strength_summary
        lines += ['## 通貨強弱ランキング', render_strength_summary(strength, outlook['evaluated_at']).splitlines()[0]]
        if strength.get('ranking'):
            lines.append('24時間の相対スコア（対数変化率単位） '+'｜'.join(
                f'{currency} {strength["scores"][currency]:+.4f}' for currency in strength['ranking']))
    sections = {strategy: [] for strategy in LABELS}
    rows = outlook['strategy_assessments'] if include_all else selected(outlook)
    official = [r['economic_calendar_context']['official'] for r in rows
                if 'official' in r.get('economic_calendar_context', {})]
    if delivery_details and official:
        calendars = {name: item['url'] for context in official for name, item in context['calendars'].items()}
        links = '・'.join(f'[{name}]({url})' for name, url in sorted(calendars.items()))
        policies = {item['bank']: item['url'] for context in official
                    for item in context['policy'].values() if 'url' in item}
        statements = '・'.join(f'[{name}]({url})' for name, url in sorted(policies.items()))
        lines.append('ファンダメンタルズ出典 [BIS政策金利](https://data.bis.org/topics/CBPOL)'
                     + (f'｜政策公表 {statements}' if statements else '')
                     + (f'｜公式日程 {links}' if links else ''))
    for record in rows:
        key = (record['pair'], record['strategy'])
        time_context = outlook.get('activate_time_context', {}).get(key[0])
        sections[key[1]].append(_card(record, time_context, (previous or {}).get(key, {}),
                                      delivery_details=delivery_details))
    for strategy, label in LABELS.items():
        lines.append('## '+label+(' 全評価' if include_all else ' TOP3'))
        lines.extend(c['text'] for c in sections[strategy])
        if not sections[strategy]:
            lines.append('掲載候補なし')
    return '\n\n'.join(lines), sections


def _concentration(rows):
    """Describe candidate exposure by currency without estimating position size."""
    exposures = Counter()
    pairs = Counter()
    for row in rows:
        base, quote = row['pair'][:3], row['pair'][3:]
        side = row['direction']
        if side not in ('long', 'short'):
            continue
        opposite = 'short' if side == 'long' else 'long'
        exposures.update(((base, side), (quote, opposite)))
        pairs[row['pair']] += 1
    clustered = [f"{currency}{'買い' if side == 'long' else '売り'} {count}件"
                 for (currency, side), count in sorted(exposures.items(),
                     key=lambda item: (-item[1], item[0])) if count >= 2]
    repeated = [f'{pair[:3]}/{pair[3:]}' for pair in sorted(pairs) if pairs[pair] > 1]
    notes = []
    if clustered:
        notes.append('同方向の通貨偏り ' + '、'.join(clustered))
    if repeated:
        notes.append('両戦略で掲載 ' + '、'.join(repeated))
    return '｜'.join(notes)


def _profit_outlook(record, ready, places):
    plan = record['price_plan']
    if not ready:
        return '条件成立時に再評価'
    tf = record['reference_timeframe']
    frames = record.get('murphy_inputs', {})
    if record.get('upper_reference_v1'):
        levels = plan.get('upper_levels')
        if not levels:
            return '上位足の順行水準未確定'
        return '参考 ' + '／'.join(f"{item['basis']} {item['price']:.{places}f}" for item in levels)
    if 'sb_context' in frames.get(tf, {}):
        sign = 1 if record['direction'] == 'long' else -1
        levels = []
        for upper in TIMEFRAMES[record['strategy']][:2]:
            f = frames[upper]
            if f['status'] != 'available':
                continue
            for name, value in [('中心', f['center'])] + [
                    (side+n+'σ', band[key]) for n, band in f['bands'].items()
                    for side,key in (('+','upper'),('−','lower'))]:
                if sign*(value-plan['entry']) > 0 and round(value,places) != round(plan['entry'],places):
                    levels.append((abs(value-plan['entry']), f'{upper.upper()}{name} {value:.{places}f}'))
        return '参考 ' + '／'.join(v for _,v in sorted(levels)[:2]) if levels else '上位足の順行水準未確認'
    if plan['target'] is not None:
        return f"第1目安 {plan['target']:.{places}f}（{tf.upper()}センター）｜第2は次の確定足で再評価"
    frame = record.get('murphy_inputs', {}).get(tf, {})
    sign = 1 if record['direction'] == 'long' else -1
    side = 'upper' if sign == 1 else 'lower'
    levels = []
    if frame.get('status') == 'available' and frame.get('sb_phase') in (
            'trend', 'expanding_trend', 'gradual_trend'):
        for sigma in ('1', '2', '3'):
            value = frame.get('bands', {}).get(sigma, {}).get(side)
            if value is not None and sign*(value-plan['entry']) > 0:
                label = f'{value:.{places}f}'
                if label != f"{plan['entry']:.{places}f}" and label not in [v for v, _ in levels]:
                    levels.append((label, sigma))
    if not levels:
        return f'動的管理｜{tf.upper()}確定足でトレンド継続を再確認'
    parts = [f'第{i}観測 {value}（{tf.upper()}順行{sigma}σ）'
             for i, (value, sigma) in enumerate(levels[:2], 1)]
    if len(parts) == 1:
        parts.append('第2は次の確定足で再評価')
    return '／'.join(parts)


DELIVERY_PRESENTATION = '表示 v34'


def _sb_position(frame, direction):
    close = frame.get('close')
    center = frame.get('center')
    side = {'long': 'upper', 'short': 'lower'}.get(direction)
    if side is None or close is None or center is None:
        return '主軸終値の位置未確認'
    sign = 1 if side == 'upper' else -1
    bands = frame.get('bands', {})
    for sigma in ('3', '2', '1'):
        value = bands.get(sigma, {}).get(side)
        if value is not None and sign * (close - value) >= 0:
            return f'主軸終値は順行{sigma}σ到達'
    if bands.get('1', {}).get(side) is None:
        return '主軸終値の帯位置未確認'
    return ('主軸終値は順行側1σの内側' if sign * (close - center) > 0
            else '主軸終値はセンターまたは反対側')


def _span_event_line(span):
    event = span.get('signal_event')
    if not isinstance(event, dict):
        return None
    label = {'forward': '順行', 'reverse': '逆行', 'undetermined': '未判定'}.get(event.get('pattern'))
    age, limit = event.get('age_bars'), event.get('grace_bars')
    if label is None or type(age) is not int or type(limit) is not int or age < 0 or limit <= 0:
        return None
    grace = f'猶予内（経過{age}本／{limit}本）' if event.get('within_grace') else '猶予外'
    return f'{label}点灯｜{grace}'


def _delivery_card(record, time_context, previous, events, *, compact=False):
    pair, strategy = record['pair'], record['strategy']
    plan = record['price_plan']
    prices = {plan[k] for k in ('current', 'entry', 'stop', 'target') if plan[k] is not None}
    places = price_places(pair, prices)

    def price(key):
        value = plan[key]
        return f'{value:.{places}f}' if value is not None else '未確定'

    direction = {'long': '買い', 'short': '売り', None: '方向未確認'}[record['direction']]
    pending = record['assessment'] == 'evaluation_pending'
    ready = record['ready_to_consider'] and plan['status'] == 'ready'
    status = '評価保留' if pending else direction if ready else f'待機（{direction}候補）'
    if not pending and plan['status'] == 'stopped':
        status = '見送り（保存価格が撤退水準に到達）'
    elif not record['direction'] and not (pending or ready):
        status = '待機'
    signal = '分析時に成立' if ready else '評価保留' if pending else '確認待ち'
    if ready:
        signal += '｜仕掛け可否は報告時未確認'
    elif not pending and plan['status'] == 'stopped':
        signal = '分析時に失効'
    marker = '' if compact else {'買い': '🟢 ', '売り': '🔴 '}.get(status, '⚪ ')
    heading = f'{pair[:3]}/{pair[3:]}｜{LABELS[strategy]}｜{record["grade"] or "評価なし"}'
    entry_label = 'エントリー目安' if ready else '条件確認の基準'
    risk = plan.get('risk_pips')
    valid_width = ready and type(risk) in (int, float) and math.isfinite(risk) and risk > 0
    metrics = f'保存時の初期幅 {_number(risk)} pips' if valid_width else '保存時の初期幅 未確定'
    if not valid_width:
        metrics += '｜RR未確定' if ready else '｜RRは条件成立後に評価'
    elif plan['reward_pips'] is not None and plan['rr'] is not None:
        metrics += f'｜想定利益幅 {_number(plan["reward_pips"])} pips｜RR 1:{_number(plan["rr"])}（費用前）'
    else:
        metrics += '｜参考RR未確定' if record.get('upper_reference_v1') else '｜固定目標RRなし'
    if valid_width and risk < 5:
        metrics += f'｜狭い撤退幅・仮定往復1 pipで幅の{100/risk:.0f}%（参照価格基準）'
    lines = [
        f'### {heading}',
        f'- **{marker}{status}**｜仕掛け条件 {signal}',
        f'- **{entry_label}** {price("entry")}｜**初期損切り** {price("stop")}｜**利益の目安** {_profit_outlook(record, ready, places)}',
        f'- **幅・RR** {metrics}',
    ]
    closed = plan.get('price_closed_at')
    reference = (f'{price("current")}（{plan["price_timeframe"].upper()} {_clock(plan["price_closed_at"])}確定）'
                 if type(closed) is int and 0 < closed <= record['evaluated_at']
                 and plan.get('price_timeframe') and plan.get('current') is not None else '未確認')
    condition, separator, stop_reason = record['entry_condition'].partition('。')
    if not separator or not stop_reason.endswith('を撤退目安とする') or plan['stop'] is None:
        condition, stop_reason = record['entry_condition'], ''
    if compact:
        condition = condition[:160]
    condition_label = '仕掛け根拠' if ready else '次に確認'
    lines.extend((
        f'- **保存価格** {reference}',
        f'- **{condition_label}** {condition}',
    ))
    if stop_reason:
        lines.append(f'- **初期損切りの根拠** {stop_reason}')
    if events:
        lines.append('- **'+('注意' if compact else '🟡 注意')+'** '+'／'.join(events))
    frames = record['murphy_inputs']
    timing = ' '.join(tf.upper()+(
        DIRECTIONS[frames[tf].get('direction')] if frames[tf]['status'] == 'available' else '？')
        for tf in TIMEFRAMES[strategy])
    base_tf = record['reference_timeframe'].upper()
    base = frames[record['reference_timeframe']]
    span, _, sb_phase = _technical_context(base)
    lines.extend((
        f'- **相場環境** {base_tf} SB {sb_phase}｜{_sb_position(base, record["direction"])}',
        f'- **現行の判定根拠** {record["grade_reason"][:100]}',
        f'- **時間足別** {timing}',
        f'- **通貨強弱** {_strength(record, explain=False, gauge=not compact)}',
    ))
    if span_context := _span_event_line(span):
        lines.append(f'- **{base_tf}スパン点灯** {span_context}')
    if not compact:
        lines.append(f'- **補助指標** {_supplement(base)}')
        if strategy == 'swing' and time_context:
            label = '時間分析' if (time_context or {}).get('display_revision') == 2 else '日足の時間分析'
            lines.append(f'- **{label}** {swing_line(time_context)}')
    for item in (previous or {}).get('previous_condition_followthrough', {}).get('sb_follow', []):
        stamp = datetime.fromtimestamp(item['closed_at'], JST).strftime('%m/%d %H:%M JST') if 'closed_at' in item else ''
        lines.append(f"- **前回案の終値確認** {(item['tf'] or '不明').upper()} {stamp} {item['reason']}")
    change = _previous_change(previous, include_plan_status=True)
    lines.append(f'- **前回比** {change[:130] if compact else change}')
    return {'pair': pair, 'strategy': strategy, 'heading': heading,
            'excluded_target_reached': False, 'text': '\n'.join(lines)}


def _delivery_fundamentals(rows, clock):
    rates, policies, calendars, important = {}, {}, {}, {}
    for row in rows:
        context = row.get('economic_calendar_context', {})
        official = context.get('official', {})
        for currency, rate in official.get('rates', {}).items():
            rates[currency] = rate
        for currency, policy in official.get('policy', {}).items():
            policies[currency] = policy
        calendars.update(official.get('calendars', {}))
        for event in context.get('events', []):
            if (event.get('impact') == 'high' and event.get('timing') in ('upcoming', 'uncertain')
                    and event.get('provider_status') != 'cancelled'):
                title = str(event.get('title') or event.get('name') or '名称未確認')[:60]
                important[(event['currency'], _event_clock(event, _clock), title)] = event

    facts = []
    if rates or policies:
        facts.append('## 政策・公式日程')
        for currency in sorted(rates.keys() | policies.keys()):
            rate, policy = rates.get(currency, {}), policies.get(currency, {})
            rate_text = f'{rate["value"]}%（観測日 {rate["date"]}）' if 'value' in rate else '金利未確認'
            if rate.get('status') != 'saved' and 'value' in rate:
                rate_text += '・保存値'
            policy_text = (f'[{policy["bank"]} {policy["date"]}]({policy["url"]})'
                           if all(k in policy for k in ('bank', 'date', 'url')) else '政策公表資料未確認')
            facts.append(f'- **{currency}** {rate_text}｜{policy_text}')
        facts.append('[BIS政策金利](https://data.bis.org/topics/CBPOL)')
    events_by_currency = {}
    official_events = {}
    today = datetime.fromtimestamp(clock, JST).date().isoformat()
    for name, calendar in sorted(calendars.items()):
        events = [e for e in calendar['events'] if
                  (e['scheduled_at_utc'] > clock if e['scheduled_at_utc'] is not None else e['date'] >= today)]
        events.sort(key=lambda e: (e['date'], e.get('scheduled_at_utc') or 0,
                                   name == 'BoJ' and e['title'] != 'Statement on Monetary Policy'))
        if events:
            e = events[0]
            date = _event_clock(e, _clock)
            title = str(e['title'])[:60]
            facts.append(f'- [{name}公式日程]({calendar["url"]}) {title} {date}')
            official_events.setdefault(calendar['currency'], []).append((title, date))
    for (currency, date, title), event in sorted(
            important.items(), key=lambda item: (item[1].get('scheduled_at_utc') or float('inf'), item[0])):
        if event.get('freshness') == 'stale':
            date += '・保存情報の鮮度未確認'
        events_by_currency.setdefault(currency, []).append((title, date))
    for currency, events in official_events.items():
        events_by_currency.setdefault(currency, []).extend(events)
    for currency, events in sorted(events_by_currency.items()):
        if any(key[0] == currency for key in important):
            title, date = events[0]
            facts.append(f'- {currency} 重要イベント {title} {date}')
    if facts:
        facts.append('政策姿勢・テクニカル方向との関係・急変動リスクは未評価。日程は保存資料の範囲。')
    return facts, events_by_currency


def _render_delivery(outlook, scores, previous, target, *, compact=False):
    rows = selected(outlook)
    counts = outlook['assessment_counts']
    title = _clock(target) if target else '対象枠未確認'
    lines = [f'# FX監視候補｜{title}（分析 {_clock(outlook["evaluated_at"])}）',
             f'全32戦略｜検討 {counts["review"]}・見送り {counts["skip"]}・評価保留 {counts["evaluation_pending"]}']
    separate = []
    for row in outlook['strategy_assessments']:
        tf = row['reference_timeframe']
        obs = row.get('murphy_inputs', {}).get(tf, {}).get('sb_observation_v1')
        if isinstance(obs, dict) and obs.get('eligibility') == 'available':
            direction = {'long': '上向き', 'short': '下向き'}.get(obs.get('direction'), '方向未確定')
            _, _, phase = _technical_context({'sb_phase': obs.get('phase')})
            separate.append(f'{row["pair"]} {tf.upper()} {phase}・{direction}')
    if separate:
        suffix = f'／ほか{len(separate)-4}件' if len(separate) > 4 else ''
        lines.append('**SB観測のみ** スパン未確認。仕掛け条件は従来の判定欄を確認。'
                     + '／'.join(separate[:4]) + suffix)
    if caution := _concentration(rows):
        lines.append(f'**通貨集中の注意** {caution}。待機を含む候補の売買方向別件数。実保有額や相関リスクは示しません。')
    lines.append('**報告を確認した時点の仕掛け可否は未確認。** 受信後は手元の気配で初期損切りまでの残り幅を再確認。'
                 '保存足以降の高安も確認し、撤退水準に到達済み・条件消失なら見送り。')
    lines.append('**費用** 実測スプレッド・滑り・手数料は未確認。想定する往復費用（pips）÷再確認した残り幅（正のpips）で負担割合を確認。'
                 '幅が狭いほど同じ費用の影響が大きくなります。')
    if any('sb_context' in row['murphy_inputs'][row['reference_timeframe']] for row in outlook['strategy_assessments']):
        lines.append('**判定** 主軸・下位足のSBを確認。青色スパンは調整時の回復確認に使用。'
                     '上位足は参考水準。分割利確は裁量。60分間隔では途中の変化を捉え切れず、約定・建玉は未確認。')
    elif any(row.get('candidate_policy') == 'primary_sb_v1' for row in outlook['strategy_assessments']):
        lines.append(f'**判定** 主軸のトレンド方向はSBで判断（{DELIVERY_PRESENTATION}）。'
                     '青色スパンは下位足の仕掛けや一部の損切りに使用。')
    else:
        lines.append(f'**判定** 現行SB＋スパン（{DELIVERY_PRESENTATION}）。青色スパンは方向・仕掛け・一部の損切りに使用。')
    lines.append('**監視の順序** 初期損切りは価格水準を確認。仕掛け失敗は下位足、主軸失効は主軸の確定足で確認。'
                 '順行帯は利益伸長の観測点。利益保護と最終撤退の追加ルールは未採用。')
    lines.append('時間足の矢印 ↑上向き・↓下向き・→優位方向なし・？未確認。')
    if not compact:
        lines.append('強弱ゲージの中央はゼロ、両端は各ペア内の最大絶対値。矢印は前の同期間との差。')
    if scores and not compact:
        from .strength_export import render_strength_summary
        lines.extend(('## 通貨強弱ランキング',
                      render_strength_summary(scores, outlook['evaluated_at']).splitlines()[0]))
        if scores.get('ranking'):
            lines.append('24時間相対スコア '+'｜'.join(
                f'{currency} {scores["scores"][currency]:+.4f}' for currency in scores['ranking']))
    facts, events = _delivery_fundamentals(rows, outlook['evaluated_at'])
    sections = {strategy: [] for strategy in LABELS}
    for row in rows:
        key = (row['pair'], row['strategy'])
        pair_events = [f'{currency} {title} {date}' for currency in (key[0][:3], key[0][3:])
                       for title, date in events.get(currency, [])[:1]]
        sections[key[1]].append(_delivery_card(
            row, outlook.get('activate_time_context', {}).get(key[0]), previous.get(key, {}),
            pair_events, compact=compact))
    for strategy, label in LABELS.items():
        lines.append(f'## {label} TOP3')
        lines.extend(c['text'] for c in sections[strategy])
        if not sections[strategy]:
            lines.append('掲載候補なし')
    if compact:
        lines.append('簡潔版。補助指標と政策資料の詳細は保存評価を参照。')
    else:
        lines.extend(facts or ['**政策資料・公式日程** 確認できる保存資料なし。政策姿勢・急変動リスクは未評価。'])
    return '\n\n'.join(lines), sections


def task_report(report, strength, slot, continuity, outlook):
    source, blob = report['source'], report['snapshot_git_blob_sha']

    def same(candidate, status):
        return (isinstance(candidate, dict) and candidate.get('source') == source
                and candidate.get('snapshot_git_blob_sha') == blob and candidate.get('status') == status)

    target = slot['target_scheduled_for'] if same(slot, 'assigned') else None
    previous = {(row['pair'], row['strategy']): row for row in continuity['rows']} if same(continuity, 'saved') else {}
    scores = strength['currency_strength'] if same(strength, 'saved') else {}
    # Use the new layout on delivery only. Stored strategy reports verify their original text.
    if outlook.get('murphy_profile_version') == 2:
        body, sections = _render_delivery(outlook, scores, previous, target)
        if len(body.encode('utf-8')) > 16_000:
            body, sections = _render_delivery(outlook, scores, previous, target, compact=True)
    else:
        body, sections = render(outlook, strength=scores, previous=previous, target=target,
                                delivery_details=True)
        body = body.replace(f'（{_clock(outlook["evaluated_at"])}保存）',
                            f'（分析 {_clock(outlook["evaluated_at"])}）', 1)
        if caution := _concentration(selected(outlook)):
            annotated = body + '\n\n**掲載候補の集中（条件待ちを含む）** ' + caution
            if len(annotated.encode('utf-8')) <= 16_000:
                body = annotated
    return {'schema': 'saved_task_report_v1', 'source': source, 'snapshot_git_blob_sha': blob,
            'target_scheduled_for': target, 'assessment_counts': outlook['assessment_counts'],
            'status': 'saved', 'sections': sections, 'report_text': body}
