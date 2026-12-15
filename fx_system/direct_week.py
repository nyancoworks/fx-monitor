"""Twelve Data weekly labels. UTC ordinals are not exchange close timestamps."""
import hashlib
import json
import math
import time
from zoneinfo import ZoneInfo
from datetime import datetime, timedelta, timezone
from .daily_credit import can_request, utc_day, SAFE
from .monitor_pairs import PAIRS

KEY = '_twelve_week'
CALENDAR = 'Twelve Data 1week / inferred'
SEED = '54147b9af6240595660419d610aa95e4131f73530206a30abed2d010f0dc3bc6'
INVALID = (KeyError, ValueError, TypeError, OverflowError, AttributeError, IndexError)


def cycle(now):
    # Sydney calendar selects the expected Monday. Only the response can confirm it.
    d = datetime.fromtimestamp(now, ZoneInfo('Australia/Sydney')).date()
    return d - timedelta(days=d.weekday())


def eligible(now):
    # Ordinary Monday 07:00 JST slot starts at 06:50. No extra weekend launch.
    start = datetime.combine(cycle(now),datetime.min.time(),ZoneInfo('Asia/Tokyo'))
    return now >= start.timestamp()+6*3600+50*60


def check(rows, week):
    if not 53 <= len(rows) <= 79:
        raise ValueError('weekly count')
    for i,b in enumerate(reversed(rows),1):
        if b['label'] != (week-timedelta(weeks=i)).isoformat():
            raise ValueError('weekly gap')
        o,h,l,c = [b[k] for k in ('open','high','low','close')]
        if not (all(type(x) in (int,float) and math.isfinite(x) for x in (o,h,l,c))
                and 0 < l <= min(o,c) <= max(o,c) <= h):
            raise ValueError('weekly price')


def decode(raw, pair, now, prior):
    d = json.loads(raw)
    m,v = d['meta'],d['values']
    week = cycle(now)
    if (m['symbol'] != pair or m['interval'] != '1week' or m['type'] != 'Physical Currency'
            or not eligible(now) or not 54 <= len(v) <= 80 or v[0]['datetime'] != week.isoformat()):
        raise ValueError('weekly source')
    rows = [dict(label=x['datetime'], **{k:float(x[k]) for k in ('open','high','low','close')})
            for x in reversed(v[1:])]
    check(rows, week)
    old = {b['label']:b for b in prior}
    if any(b != old.get(b['label'],b) for b in rows):
        raise ValueError('weekly revision')
    return rows


def migrate(cache, root, now):
    if KEY in cache or not eligible(now):
        return
    path = root/'recovery84.json'
    if not path.is_file() or path.is_symlink():
        return
    try:
        raw = path.read_bytes()
    except OSError:
        return
    if hashlib.sha256(raw).hexdigest()!=SEED:
        return
    attempts=json.loads(raw)['attempts']
    if now < 1797317753 or cycle(now)!=cycle(attempts[-1]['time']):
        return
    batch={}
    for pair,x in zip(PAIRS,attempts[1:-1]):
        if x['http']!=200 or hashlib.sha256(x['body'].encode()).hexdigest()!=x['sha256']:
            return
        batch[pair]=decode(x['body'],pair,now,[])
    if len(batch)==16:
        cache[KEY]=dict(week=cycle(now).isoformat(),received=1797317753,bars=batch)


def claim(ledger, previous, cache, now):
    # Same atomic C4 commit. Unknown outcome must not trigger duplicate sends.
    week=cycle(now).isoformat()
    prior=(previous or {}).get('weekly_claim',{})
    if prior.get('week')==week and (not previous.get('settled') or prior.get('blocked')):
        ledger['weekly_claim']=dict(week=week,blocked=True)
    elif eligible(now) and pending(cache,now):
        ledger['weekly_claim']=dict(week=week,run=ledger['run_id'])


def pending(cache,now):
    item=cache.get(KEY,{})
    if item.get('week')!=cycle(now).isoformat():
        return list(PAIRS)
    if item.get('stopped'):
        return []
    return [p for p in PAIRS if p not in item['bars']
            and item.get('attempts',{}).get(p,0)<2]


def estimate(n):
    return 65*((n+7)//8)+2*n+5


def collect(cache, reservation, quota, deadline, request, wall=time.time,
            mono=time.monotonic, sleep=time.sleep):
    now=wall()
    week=cycle(now).isoformat()
    b=cache['_api_budget']
    targets=pending(cache,now)
    item=cache.get(KEY,{})
    if (not targets or not eligible(now) or item.get('last_run')==reservation['run_id']
            or reservation.get('weekly_claim')!=dict(week=week,run=reservation['run_id'])
            or b['utc_day']!=utc_day(now) or not b.get('usage_checked')
            or now<cache.get('_primary_retry_after_until',0)
            or deadline-mono()<estimate(len(targets)) or not can_request(b,reservation,now)
            or min(SAFE,reservation['credits'])-b['credits']<len(targets)
            or reservation['request_limit']-b['requests']<len(targets)):
        return
    if item.get('week')!=week:
        item=dict(week=week,bars={},attempts={},received=0,
                  previous=item.get('bars',{}))
        cache[KEY]=item
    item['last_run']=reservation['run_id']
    for i,pair in enumerate(targets):
        # Separate from ordinary calls and separate groups of at most eight.
        wait=max(65 if i%8==0 else 0,quota.delay(mono()))
        if mono()+wait+8>=deadline:
            break
        if wait:
            sleep(wait)
        if (mono()+8>=deadline or not can_request(b,reservation,wall())
                or quota.delay(mono())>0 or week!=cycle(wall()).isoformat()):
            break
        quota.reserve(mono())
        b['requests']+=1
        b['credits']+=1
        item['attempts'][pair]=item['attempts'].get(pair,0)+1
        try:
            raw,cost,status=request(pair)
            if cost!=1 or status in (401,403,429):
                if cost!=1:
                    b['credits']=max(b['credits'],reservation['credits'])
                item['stopped']=True
                break
            if status==200:
                data=json.loads(raw)
                if data.get('code') in (401,403,429):
                    item['stopped']=True
                    break
                bars=decode(raw,pair,wall(),item['previous'].get(pair,[]))
                item['bars'][pair]=bars
                item['previous'].pop(pair,None)
        except INVALID + (OSError,):
            continue
    item['received']=int(wall())
    if not pending(cache,wall()):
        item.pop('previous',None)


def fetch_week(cache,reservation,quota,deadline,key):
    import requests
    with requests.Session() as s:
        s.trust_env=False
        def request(pair):
            r=s.get('https://api.twelvedata.com/time_series',
                    params=dict(symbol=pair,interval='1week',outputsize=80),
                    headers={'Authorization':'apikey '+key},allow_redirects=False,timeout=(2,4))
            quota.observe(r.headers,time.time(),time.monotonic())
            return r.content,int(r.headers.get('api-credits-request','1')),r.status_code
        collect(cache,reservation,quota,deadline,request)


def bind(frames, quality, cache, pair, now):
    item=cache.get(KEY,{})
    rows=[]
    try:
        week=cycle(now)
        if (eligible(now) and item['week']==week.isoformat() and item['received']<=now
                and eligible(item['received']) and cycle(item['received'])==week):
            source=item['bars'][pair]
            check(source,week)
            for b in source:
                stamp=int(datetime.fromisoformat(b['label']).replace(tzinfo=timezone.utc).timestamp())
                rows.append(dict(b,timestamp=stamp,session_end_utc=stamp+604800))
    except INVALID + (OSError,):
        rows=[]
    frames['w1']=rows
    last=rows[-1]['timestamp'] if rows else None
    quality['timeframes']['w1']=dict(calendar=CALENDAR,ok=bool(rows),count=len(rows),
        required=53,fresh=bool(rows),latest_closed_present=bool(rows),last_timestamp=last,
        enough=bool(rows),structure_sufficient=bool(rows),finality='inferred' if rows else 'unknown')
    quality['closed_candle_freshness']['w1']=dict(latest_closed_present=bool(rows),
        actual_last=last,calendar=CALENDAR,expected_last_closed=int(
            datetime.combine(cycle(now)-timedelta(weeks=1),datetime.min.time(),timezone.utc).timestamp()))
