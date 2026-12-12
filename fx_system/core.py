from __future__ import annotations
import datetime as dt
import math

from .monitor_pairs import PAIRS
INTERVALS = {"m5":300,"m15":900,"h1":3600,"h4":14400,"d1":86400,"w1":604800}
MIN_BARS = {"m5":24,"m15":24,"h1":24,"h4":12,"d1":60,"w1":35}
MAX_AGE_MIN = {"m5":15,"m15":30,"h1":90,"h4":300,"d1":2160,"w1":11520}

def expected_closed_timestamp(timeframe, now):
    """Legacy UTC grid, not an attestation of native provider daily sessions."""
    stamp=(int(now)//INTERVALS[timeframe]-1)*INTERVALS[timeframe]
    if timeframe=="d1":
        while dt.datetime.fromtimestamp(stamp,dt.timezone.utc).weekday()>=5:
            stamp-=86400
    return stamp

def parse_row(item, interval_seconds, now):
    try:
        raw = item["datetime"].replace(" ", "T") + "Z"
        stamp = int(dt.datetime.fromisoformat(raw.replace("Z","+00:00")).timestamp())
        values = [float(item[k]) for k in ("open","high","low","close")]
        if stamp % interval_seconds or stamp + interval_seconds > now or not all(math.isfinite(x) and x>0 for x in values):
            return None
        o,h,l,c=values
        if h < max(o,c) or l > min(o,c):
            return None
        return {"timestamp":stamp,"open":o,"high":h,"low":l,"close":c}
    except (ValueError,TypeError,KeyError,OverflowError):
        return None

def aggregate(rows, source_seconds, target_seconds, min_parts=None):
    if target_seconds % source_seconds: raise ValueError("invalid interval ratio")
    required=min_parts or target_seconds//source_seconds
    buckets={}
    for row in rows:
        t=row["timestamp"]//target_seconds*target_seconds
        buckets.setdefault(t,{})[row["timestamp"]]=row
    out=[]
    for t,items in sorted(buckets.items()):
        expected=[t+i*source_seconds for i in range(required)]
        if any(k not in items for k in expected):continue
        group=[items[k] for k in expected]
        out.append({"timestamp":t,"open":group[0]["open"],"high":max(x["high"] for x in group),"low":min(x["low"] for x in group),"close":group[-1]["close"]})
    return out

def weekly(daily, now=None):
    groups={}
    for r in daily:
        date=dt.datetime.fromtimestamp(r["timestamp"],dt.timezone.utc).date()
        monday=date-dt.timedelta(days=date.weekday())
        t=int(dt.datetime.combine(monday,dt.time(),dt.timezone.utc).timestamp())
        groups.setdefault(t,[]).append(r)
    out=[]
    for t,items in sorted(groups.items()):
        if now is not None and t + 7*86400 > now:
            continue  # Current week is not yet complete.
        items.sort(key=lambda x:x["timestamp"])
        # A completed calendar week can legitimately have fewer trading days
        # around holidays. Preserve the candle, but flag missing weekdays.
        weekdays={dt.datetime.fromtimestamp(x["timestamp"],dt.timezone.utc).weekday() for x in items}
        if not weekdays:continue
        out.append({"timestamp":t,"open":items[0]["open"],"high":max(x["high"] for x in items),"low":min(x["low"] for x in items),"close":items[-1]["close"],"weekday_count":len(weekdays),"missing_weekdays":sorted({0,1,2,3,4}-weekdays)})
    return out

def assess(rows,tf,now):
    rows=sorted(rows,key=lambda x:x["timestamp"])
    last=rows[-1]["timestamp"] if rows else None
    age=(now-(last+INTERVALS[tf]))/60 if last is not None else None
    # Measure freshness from the close of the latest completed candle.
    fresh=age is not None and 0<=age<=MAX_AGE_MIN[tf]
    sufficient=len(rows)>=MIN_BARS[tf]
    return {"ok":fresh and sufficient,"fresh":fresh,"structure_sufficient":sufficient,"count":len(rows),"age_minutes":round(age,2) if age is not None else None}

def closed_structure_state(rows, historical_structure, highs, lows):
    """Historical pivots do not attest that their structure remains intact.

    Read only completed inputs. A close breach after pivot confirmation stays
    broken against that same pivot; a bounce alone is not verified recovery.
    This diagnostic never reverses direction or grants entry permission.
    """
    result={"state":"unknown","historical_structure":historical_structure,
            "basis":"completed_close_vs_confirmed_pivot","entry_permission":False}
    if not rows or historical_structure not in ('HH_HL','LH_LL'):
        return result
    pivots=lows if historical_structure=='HH_HL' else highs
    if not pivots:return result
    pivot=pivots[-1]
    positions=[i for i,r in enumerate(rows) if r['timestamp']==pivot['timestamp']]
    if not positions or positions[0]+2>=len(rows):return result
    confirmed=rows[positions[0]+2]['timestamp']
    subsequent=rows[positions[0]+3:]
    broken=[r for r in subsequent if (r['close']<pivot['price'] if historical_structure=='HH_HL' else r['close']>pivot['price'])]
    latest=rows[-1]
    result.update({"state":"broken" if broken else "at_boundary" if latest['close']==pivot['price'] else "intact",
                   "pivot_timestamp":pivot['timestamp'],"confirmation_bar_timestamp":confirmed,
                   "evaluated_bar_timestamp":latest['timestamp'],
                   "break_bar_timestamp":broken[0]['timestamp'] if broken else None,
                   "recovery_verified":False if broken else None})
    return result


def technical(rows):
    """Completed-candle ATR(14) and confirmed 2-left/2-right swings.
    Advisory indicators only: not an A/B entry signal.
    """
    r=sorted(rows,key=lambda x:x["timestamp"])
    if len(r)<15:
        return {"status":"insufficient","count":len(r),"required":15}
    tr=[max(r[i]["high"]-r[i]["low"],abs(r[i]["high"]-r[i-1]["close"]),abs(r[i]["low"]-r[i-1]["close"])) for i in range(1,len(r))]
    atr=sum(tr[-14:])/14
    highs=[{"timestamp":r[i]["timestamp"],"price":r[i]["high"]} for i in range(2,len(r)-2) if all(r[i]["high"]>r[j]["high"] for j in (i-2,i-1,i+1,i+2))]
    lows=[{"timestamp":r[i]["timestamp"],"price":r[i]["low"]} for i in range(2,len(r)-2) if all(r[i]["low"]<r[j]["low"] for j in (i-2,i-1,i+1,i+2))]
    structure="unconfirmed"
    if len(highs)>=2 and len(lows)>=2:
        h0,h1=highs[-2:];l0,l1=lows[-2:]
        structure="HH_HL" if h1["price"]>h0["price"] and l1["price"]>l0["price"] else "LH_LL" if h1["price"]<h0["price"] and l1["price"]<l0["price"] else "mixed"
    return {"status":"ok","count":len(r),"atr14":atr,"confirmed_swing_highs":highs[-2:],"confirmed_swing_lows":lows[-2:],"structure":structure,
            "historical_swing_structure":structure,"closed_bar_structure":closed_structure_state(r,structure,highs,lows),
            "basis":"completed_candles","advisory_only":True}


def ny17_frames(study, now):
    """Distinct NY-close schema; never route these candles through UTC D1 parsing.

    Input must be freshly reconstructed from the validated private H1 archive.
    The timestamp is session OPEN, while closedness uses the explicit NY end.
    """
    from zoneinfo import ZoneInfo
    ny=ZoneInfo("America/New_York")
    frames={"d1":[],"w1":[]}
    for tf in frames:
        previous=-1
        for bar in study[tf]:
            if tf=="d1":
                day=dt.date.fromisoformat(bar["trading_date_ny"])
                end=int(dt.datetime.combine(day,dt.time(17),ny).timestamp())
                start=end-86400
                if day.weekday()>4 or bar["h1_count"]!=24 or bar["session_start_utc"]!=start or bar["session_end_utc"]!=end:
                    raise ValueError("invalid NY daily session")
            else:
                monday=dt.date.fromisoformat(bar["week_start_ny"])
                end=int(dt.datetime.combine(monday+dt.timedelta(days=4),dt.time(17),ny).timestamp())
                start=int(dt.datetime.combine(monday,dt.time(17),ny).timestamp())-86400
                if monday.weekday()!=0 or bar["d1_count"]!=5 or bar["close_utc"]!=end:
                    raise ValueError("invalid NY weekly session")
            values=[bar["ohlc"][k] for k in ("open","high","low","close")]
            if start<=previous or end>now or not all(type(v) in (int,float) and math.isfinite(v) and v>0 for v in values):
                raise ValueError("invalid NY candle")
            o,h,l,c=values
            if l>min(o,c) or h<max(o,c):raise ValueError("invalid NY OHLC")
            frames[tf].append(dict(timestamp=start,session_end_utc=end,open=o,high=h,low=l,close=c))
            previous=start
    return frames
