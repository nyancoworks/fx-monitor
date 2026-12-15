from __future__ import annotations
from .mt4_calendar import aggregate_h4
import datetime as dt
import json
import os
import pathlib
import time
import requests
import lzma
from .dukascopy_ticks import tick_url, decode_ticks, ticks_to_m5
from .core import PAIRS, INTERVALS, aggregate, assess, parse_row, expected_closed_timestamp
from .strength import compute_strength
from .yahoo_provider import fetch_yahoo
from .provenance import record, reconcile_existing, assess_feed_consistency, key as provenance_key
from .data_quality import evaluate_pair
from .acquisition import direct_h1_review_action, request_plan, h1_recovery_needed, rebuild_verified_h1, retry_after_seconds
from .gap_recovery import reconcile, request_window
from .catchup import needs_m5_catchup, retry_window_open
from .minute_quota import MinuteQuota
from .saved_economic_calendar import build_outlook_with_saved_calendar
from .indicator_inputs import contiguous_indicator_frames
from .indicator_refresh import refresh_strategy_indicators
from .indicator_history import RETAINED_BARS, extend_from_archive, indicator_health
from .storage_paths import storage_root

ROOT=pathlib.Path(__file__).resolve().parents[1]
CACHE=storage_root(ROOT)/"data/cache.json"
OUTPUT=storage_root(ROOT)/"data/latest.json"
_NY_CAPTURE=None
from .daily_credit import LIMIT as DAILY_LIMIT, RESERVE as DAILY_RESERVE
from .daily_credit import can_request, reconcile_usage
# H1 recovery + M5 for the configured pairs shares the existing request budget.
# Keep this bounded and below the workflow's 12-minute refresh timeout.
REFRESH_DEADLINE_SECONDS=360

class ProviderRateLimit(requests.HTTPError):
    """Provider error payload reports quota rejection even with HTTP 200."""

def budget_for_day(cache,now):
    """Persist conservative request accounting, resetting at 00:00 UTC."""
    day=time.strftime("%Y-%m-%d",time.gmtime(now))
    budget=cache.get("_api_budget",{})
    if budget.get("utc_day")!=day:
        budget={"utc_day":day,"requests":0,"credits":0,"daily_limit":DAILY_LIMIT,"reserve":DAILY_RESERVE}
        cache["_api_budget"]=budget
    budget.setdefault("credits",budget.get("requests",0))  # Existing days: conservative migration.
    return budget


def fetch(session,key,pair,interval,limit,now):
    params={"symbol":pair,"interval":interval,"outputsize":limit,"timezone":"UTC","apikey":key}
    request_started_at=int(time.time())
    minute_quota=getattr(session,"_fx_minute_quota",None)
    response=session.get("https://api.twelvedata.com/time_series",params=params,timeout=(5,12))
    received_at=int(time.time())
    session._fx_response_received_at=received_at
    if minute_quota is not None:
        minute_quota.observe(response.headers,time.time(),time.monotonic())
    # Log quota headers without API keys, URLs or response bodies.
    quota_headers=("api-credits-used","api-credits-left","api-credits-request","retry-after","date")
    quota={name:response.headers.get(name) for name in quota_headers if response.headers.get(name) is not None}
    print("TWELVE_DATA_QUOTA",json.dumps({"pair":pair.replace("/",""),"interval":interval,"http_status":response.status_code,"request_started_at":request_started_at,"headers":quota}),flush=True)
    if response.status_code == 429:
        # Record only provider-defined diagnostic fields; never log URLs or API keys.
        try:
            error_payload = response.json()
        except ValueError:
            error_payload = None
        if isinstance(error_payload, dict):
            details = {k: error_payload[k] for k in ("code", "message", "status") if isinstance(error_payload.get(k), (str, int, float, bool))}
            print("TWELVE_DATA_429_DETAIL", json.dumps(details), flush=True)
    response.raise_for_status()
    payload=response.json()
    if payload.get("status")=="error":
        if payload.get("code")==429:
            raise ProviderRateLimit("provider quota rejection",response=response)
        raise RuntimeError("provider error code "+str(payload.get("code","unknown")))
    seconds={"5min":300,"1h":3600,"1day":86400}[interval]
    from .provider_contract import observe_contract
    # Metadata evidence from the SAME response; no retry or additional request.
    print("PROVIDER_CONTRACT_OBSERVATION",json.dumps(observe_contract(payload,pair,interval,request_started_at,received_at)),flush=True)
    from .h1_response_evidence import capture
    capture(response, secret=key, pair=pair, interval=interval, outputsize=limit,
            started_at=request_started_at, received_at=received_at)
    if _NY_CAPTURE is not None and interval=="1h":
        _NY_CAPTURE.check_payload(payload,pair,request_started_at)
    return [r for r in (parse_row(x,seconds,request_started_at) for x in payload.get("values",[])) if r], response.headers.get("api-credits-request")

def record_m5_observations(rows, previous, received_at, pending):
    """Record direct response evidence for new or changed M5 prices."""
    if received_at is None:
        return {}
    return {str(bar["timestamp"]): {
        "received_at":received_at,
        "kind":"revision" if bar["timestamp"] in previous else
               "gap_recovery" if str(bar["timestamp"]) in pending else "new_observation",
    } for bar in rows if previous.get(bar["timestamp"]) != bar}


def missing_recent_m5(rows, now, count=12):
    """Missing completed M5 timestamps within the latest hour (active weekdays)."""
    latest=(now//300-1)*300
    # Do not treat ordinary weekend closures as provider failures.
    if dt.datetime.fromtimestamp(latest,dt.timezone.utc).weekday()>=5:
        return []
    present={bar["timestamp"] for bar in rows}
    return [t for t in range(latest-(count-1)*300,latest+1,300) if t not in present]

def _refresh(ny=None):
    selected=os.getenv("FX_PAIR","").replace("/","").upper().strip()
    if selected and selected not in {p.replace("/","") for p in PAIRS}:
        raise SystemExit("Unsupported FX_PAIR: "+selected)
    key=os.getenv("TWELVE_DATA_API_KEY")
    if not key:raise SystemExit("TWELVE_DATA_API_KEY is required")
    now=int(time.time())
    CACHE.parent.mkdir(parents=True,exist_ok=True)
    from .reserved_cache import reopen, replace
    reservation = json.loads(os.environ.get('FX_CREDIT_RESERVATION', 'null'))
    if reservation is not None:
        cache = reopen(CACHE, reservation, now)
        from .scenario_guard import history
        previous = json.loads(OUTPUT.read_bytes())
        proof = history(OUTPUT.parent.parent, previous, cache, reservation['run_id'],
                        json.loads(os.environ.get('FX_EXPIRY_RECEIPT', 'null')), reservation)
    else:
        try: cache=json.loads(CACHE.read_text())
        except (OSError,ValueError):cache={}
    result={"generated_at":now,"source":"Twelve Data","pairs":{},"quality":{},"ready_pairs":[]}
    budget=budget_for_day(cache,now)
    if reservation is not None:
        budget['credits'] = max(budget['credits'], reservation['baseline'])
        budget['usage_checked'] = reservation['prior_usage_checked']
        reservation['request_limit'] = budget['requests'] + reservation['credits'] - reservation['baseline']
    session=requests.Session()
    minute_quota=MinuteQuota()
    session._fx_minute_quota=minute_quota
    # One account-level diagnostic per UTC day; never log credentials or raw payload.
    if not budget.get("usage_checked") and can_request(budget, reservation, time.time()) and time.time()>=cache.get("_primary_retry_after_until",0):
        budget["usage_checked"]=True
        budget["requests"]+=1
        budget["credits"]+=1
        try:
            minute_quota.reserve(time.monotonic())
            usage_response=session.get("https://api.twelvedata.com/api_usage",
                                       headers={"Authorization":"apikey "+key},timeout=(5,12))
            minute_quota.observe(usage_response.headers,time.time(),time.monotonic())
            usage_response.raise_for_status()
            usage_payload=usage_response.json()
            if isinstance(usage_payload,dict):
                reconcile_usage(budget, usage_payload)
                print("TWELVE_DATA_USAGE_SCHEMA",json.dumps({"fields":sorted(usage_payload.keys()),"status":usage_payload.get("status")}),flush=True)
            else:
                print("TWELVE_DATA_USAGE_SCHEMA",json.dumps({"type":type(usage_payload).__name__}),flush=True)
        except (requests.RequestException,ValueError) as exc:
            print("TWELVE_DATA_USAGE_CHECK_FAILED",type(exc).__name__,flush=True)
    refresh_started=time.monotonic()
    deadline=refresh_started+REFRESH_DEADLINE_SECONDS
    rate_wait = 0.0
    provider_blocked_until=time.monotonic()+max(0,cache.get("_primary_retry_after_until",0)-time.time())
    dukascopy_blocked=False
    yahoo_blocked=False
    yahoo_attempts=0
    YAHOO_MAX_ATTEMPTS=26
    rotation=(now//3600)%len(PAIRS) if not selected else 0
    ordered_pairs=PAIRS[rotation:]+PAIRS[:rotation]
    print("RESCUE_PRIORITY",json.dumps({"rotation":rotation,"pairs":ordered_pairs}),flush=True)
    ny_h1_blocks = ny.incoming_h1_blocks() if ny is not None else {}
    for pair in (p for p in ordered_pairs if not selected or p.replace("/","")==selected):
        name=pair.replace("/","")
        cached=cache.setdefault(name,{})
        errors={}
        raw={"m5":cached.get("m5",[]),"h1":cached.get("h1",[]),"d1":[]}
        provenance={}
        for source_tf in ('m5','h1'):
            reconcile(cached, source_tf, now)
            provenance.update(reconcile_existing(cached,source_tf))
        from .new_pair_bootstrap import due, plan as bootstrap_plan, mark_attempt
        bootstrap=due(name,cached,os.getenv("FX_NEW_PAIR_H1_BOOTSTRAP")=="1")
        plan=bootstrap_plan(name,cached,request_plan(cached,provenance,now),bootstrap)
        m5_observations={}
        acquisition={tf:{"priority":i+1,"attempted":False,"status":"cached","stage":"h1_bootstrap" if tf=="h1" and bootstrap else
                         "h1_recovery" if tf=="h1" else "regular"}
                     for i,(tf,_,_) in enumerate(plan)}
        for tf,provider,limit in plan:
            review_action = (direct_h1_review_action(ny_h1_blocks[name], int(time.time()), limit)
                             if tf == "h1" and name in ny_h1_blocks else None)
            if tf=="h1" and review_action != "recover" and not bootstrap and not h1_recovery_needed(cached,provenance,int(time.time())):
                # Complete hourly candles are reconstructed from the already-fetched M5 data.
                # A gap forces the provider fallback; never manufacture missing candles.
                rebuilt,provenance=rebuild_verified_h1(cached.get("h1",[]),raw["m5"],provenance,int(time.time()))
                recent=(int(time.time())//3600-1)*3600
                # A fresh last bar alone does not repair a gap between the old
                # cache and today's M5 window. Recheck the rebuilt decision
                # segment before skipping the existing native-H1 request slot.
                rebuilt_cache={"h1":rebuilt,"m5":raw["m5"]}
                if (any(b["timestamp"]==recent for b in rebuilt)
                        and not h1_recovery_needed(rebuilt_cache,provenance,int(time.time()))):
                    raw[tf]=rebuilt
                    cached[tf]=raw[tf]
                    continue

            if review_action == "defer":
                errors[tf] = "NY H1 review timestamps outside existing recovery window"
                continue

            # A throttled primary must not bypass independent rescue providers.
            primary_unavailable_reason=None
            if budget.get("provider_daily_exhausted"):
                primary_unavailable_reason="provider daily API credits exhausted; wait until next UTC day"
            elif time.monotonic() < provider_blocked_until:
                primary_unavailable_reason="provider rate limit active"
            elif time.monotonic() >= deadline:
                primary_unavailable_reason="refresh deadline exceeded"
            if primary_unavailable_reason:
                errors[tf]=primary_unavailable_reason
                raw[tf]=cached.get(tf,[])
            else:
                # Prefer provider remaining credits; use 6/65s only when evidence is absent.
                if not can_request(budget, reservation, time.time()):
                    errors[tf]="daily request safety budget exhausted; using cached candles"
                    raw[tf]=cached.get(tf,[])
                    primary_unavailable_reason="daily API budget exhausted"
                if not primary_unavailable_reason and minute_quota.delay(time.monotonic())>0:
                    delay=minute_quota.delay(time.monotonic())
                    if time.monotonic()+delay+15 >= deadline:
                        errors[tf]='rate-limit wait exceeds deadline; cached data only'
                        raw[tf]=cached.get(tf,[])
                        primary_unavailable_reason="provider wait exceeds deadline"
                    if not primary_unavailable_reason and delay:
                        rate_wait += delay
                        time.sleep(delay)
                if not primary_unavailable_reason and not can_request(budget, reservation, time.time()):
                    primary_unavailable_reason = "daily credit reservation unavailable"
                if not primary_unavailable_reason:
                    acquisition[tf]["attempted"]=True
                    budget["requests"]+=1  # Count attempts, including provider errors.
                    budget["credits"]+=1  # Reserve at least one credit before any request.
                    try:
                        request_now=int(time.time())
                        minute_quota.reserve(time.monotonic())
                        if bootstrap and tf=="h1":mark_attempt(cached,request_now)
                        normal_limit = limit
                        limit = request_window(cached, tf, limit, request_now, RETAINED_BARS[tf])
                        session._fx_response_received_at=None
                        rows,credit_header=fetch(session,key,pair,provider,limit,request_now)
                        if limit > normal_limit:
                            # Keep ordinary refresh semantics for the normal window.
                            # The extended prefix may only supply previously missing slots.
                            normal_stamps = set(sorted({bar["timestamp"] for bar in rows})[-normal_limit:])
                            pending = cached["gap_recovery_v1"][tf]["pending"]
                            present = {bar["timestamp"] for bar in cached.get(tf, [])}
                            rows = [bar for bar in rows if bar["timestamp"] in normal_stamps
                                    or (str(bar["timestamp"]) in pending and bar["timestamp"] not in present)]
                        acquisition[tf].update({"status":"received" if rows else "received_empty",
                            "request_as_of":request_now,"returned_closed_bars":len(rows),
                            "returned_latest_closed":max((b["timestamp"] for b in rows),default=None)})
                        if not rows:
                            errors[tf]="provider returned no completed candles"
                        try: actual_credits=max(1,int(credit_header))
                        except (ValueError,TypeError): actual_credits=1
                        budget["credits"]+=actual_credits-1
                        merged={r["timestamp"]:r for r in cached.get(tf,[])}
                        if tf=="m5":
                            m5_observations=record_m5_observations(
                                rows,merged,session._fx_response_received_at,
                                cached["gap_recovery_v1"]["m5"]["pending"])
                        merged.update({r["timestamp"]:r for r in rows})
                        provenance=record(provenance,tf,rows,'Twelve Data')
                        raw[tf]=sorted(merged.values(),key=lambda r:r["timestamp"])[-RETAINED_BARS[tf]:]
                        cached[tf]=raw[tf]
                    except (requests.RequestException,ValueError,RuntimeError) as exc:
                        errors[tf]=type(exc).__name__
                        acquisition[tf]["status"]="failed"
                        if isinstance(exc,requests.HTTPError) and exc.response is not None:
                            acquisition[tf]["http_status"]=exc.response.status_code
                            errors[tf]="HTTP "+str(exc.response.status_code)
                            try: actual_credits=max(1,int(exc.response.headers.get("api-credits-request","1")))
                            except (ValueError,TypeError): actual_credits=1
                            budget["credits"]+=actual_credits-1
                        if isinstance(exc,requests.HTTPError) and exc.response is not None and (exc.response.status_code==429 or isinstance(exc,ProviderRateLimit)):
                            try:
                                detail=exc.response.json()
                            except ValueError:
                                detail={}
                            if isinstance(detail,dict) and detail.get("code")==429 and "out of api credits for the day" in str(detail.get("message","")).lower():
                                budget["provider_daily_exhausted"]=True
                                print("TWELVE_DATA_DAILY_EXHAUSTED",json.dumps({"utc_day":budget["utc_day"]}),flush=True)
                            retry_after=retry_after_seconds(exc.response.headers.get('Retry-After'),time.time())
                            provider_blocked_until=time.monotonic()+retry_after
                            cache["_primary_retry_after_until"]=int(time.time())+retry_after
                            errors[tf]='provider rate limit; honor Retry-After; cached data only'
                        raw[tf]=cached.get(tf,[])
            if bootstrap and tf=="h1":
                # A failed bootstrap never launches an independent history rescue.
                continue
            # Independent no-credential rescue; only use completed, missing bars.
            if tf in ("m5","h1") and not yahoo_blocked and yahoo_attempts<YAHOO_MAX_ATTEMPTS and time.monotonic()+12<deadline:
                interval={"m5":300,"h1":3600}[tf]
                last_complete=(now//interval-1)*interval
                if (max((b["timestamp"] for b in raw.get(tf,[])),default=0)<last_complete or (tf=="m5" and missing_recent_m5(raw.get("m5",[]),now))):
                    try:
                        acquisition[tf]["yahoo"]={"status":"attempted"}
                        yahoo_attempts+=1
                        rescue=fetch_yahoo(session,pair,tf,now)
                        existing={b["timestamp"]:b for b in raw.get(tf,[])}
                        overlap=[(existing[b["timestamp"]],b) for b in rescue if b["timestamp"] in existing and provenance.get(provenance_key(tf,b["timestamp"]))=="Twelve Data"]
                        threshold=0.03 if name.endswith("JPY") else 0.0003
                        max_diff=max((abs(a[field]-b[field]) for a,b in overlap for field in ("open","high","low","close")),default=None)
                        errors[tf+"_yahoo_comparison"]={"matched_bars":len(overlap),"max_abs_ohlc_diff":max_diff,"threshold":threshold,"passed":False,"reference_provenance_verified":False,"reason":"cached reference may contain Yahoo bars; comparison is diagnostic only"}
                        missing=[b for b in rescue if b["timestamp"] not in existing]
                        existing.update({b["timestamp"]:b for b in missing})
                        provenance=record(provenance,tf,missing,'Yahoo')
                        raw[tf]=sorted(existing.values(),key=lambda b:b["timestamp"])[-RETAINED_BARS[tf]:]
                        cached[tf]=raw[tf]
                        acquisition[tf]["yahoo"]={"status":"retained_unverified" if missing else "no_missing_rows","rows":len(missing),"http_status":200}
                        errors[tf+"_yahoo_filled"]=len(missing)
                        print("YAHOO_RESCUE",json.dumps({"pair":name,"timeframe":tf,"filled":len(missing),"attempt":yahoo_attempts}),flush=True)
                    except (requests.RequestException,ValueError,KeyError,TypeError,IndexError) as exc:
                        acquisition[tf]["yahoo"]={"status":"rejected","reason":type(exc).__name__,
                            "http_status":exc.response.status_code if isinstance(exc,requests.HTTPError) and exc.response is not None else None}
                        errors[tf+"_yahoo_error"]=str(exc)
                        print("YAHOO_RESCUE_ERROR",json.dumps({"pair":name,"timeframe":tf,"error_type":type(exc).__name__,"attempt":yahoo_attempts}),flush=True)
                        if isinstance(exc,requests.HTTPError) and exc.response is not None and exc.response.status_code in (403,429):
                            yahoo_blocked=True
            # Repair a missing completed hour before H1 reconstruction.
            last_hour=(now//3600-1)*3600
            if tf=="m5" and not dukascopy_blocked and (max((b["timestamp"] for b in raw.get("m5",[])),default=0)<last_hour+3300 or missing_recent_m5(raw.get("m5",[]),now)) and time.monotonic()+15<deadline:
                acquisition[tf]["dukascopy"]={"status":"attempted"}
                try:
                    # Rescue the earliest missing completed M5 candle whose entire
                    # UTC hour is closed; the old code always retried last_hour.
                    missing=missing_recent_m5(raw.get("m5",[]),now)
                    closed_hours=sorted({t//3600*3600 for t in missing if t//3600*3600+3600<=now})
                    rescue_hour=closed_hours[0] if closed_hours else last_hour
                    hour=dt.datetime.fromtimestamp(rescue_hour,dt.timezone.utc)
                    response=session.get(tick_url(name,hour),timeout=(3,8))
                    acquisition[tf]["dukascopy"]["http_status"]=response.status_code
                    response.raise_for_status()
                    bars=ticks_to_m5(decode_ticks(response.content,name),hour)
                    if len(bars)==12 and [b["timestamp"] for b in bars]==[rescue_hour+i*300 for i in range(12)]:
                        existing={b["timestamp"]:b for b in raw.get("m5",[])}
                        missing=[b for b in bars if b["timestamp"] not in existing]
                        existing.update({b["timestamp"]:{k:v for k,v in b.items() if k!="tick_count"} for b in missing})
                        provenance=record(provenance,'m5',missing,'Dukascopy bid')
                        raw["m5"]=sorted(existing.values(),key=lambda b:b["timestamp"])[-RETAINED_BARS['m5']:]
                        acquisition[tf]["dukascopy"].update(status="retained" if missing else "no_missing_rows",rows=len(missing))
                        errors["m5_fallback_filled_bars"]=len(missing)
                        cached["m5"]=raw["m5"]
                        errors["m5_source"]="Dukascopy bid fallback for previous complete hour; provider boundary"
                        boundaries=cached.setdefault("provider_boundaries",[])
                        if not any(x.get("hour")==rescue_hour and x.get("timeframe")=="m5" for x in boundaries):
                            boundaries.append({"provider":"Dukascopy bid","timeframe":"m5","hour":rescue_hour})
                        cached["provider_boundaries"]=boundaries[-48:]
                    else:
                        acquisition[tf]["dukascopy"].update(status="rejected",reason="incomplete_hour")
                        errors["m5_fallback"]="Dukascopy hour incomplete"
                except (requests.RequestException,lzma.LZMAError,ValueError) as exc:
                    acquisition[tf]["dukascopy"].update(status="rejected",reason=type(exc).__name__)
                    errors["m5_fallback"]=str(exc)
                    if isinstance(exc,requests.HTTPError) and exc.response is not None and exc.response.status_code in (403,429):
                        dukascopy_blocked=True
                        errors["m5_fallback"]="Dukascopy access blocked; skip remaining pairs this run"
        # Also reconstruct after M5 when recovery changed the interval order.
        raw['h1'],provenance=rebuild_verified_h1(raw['h1'],raw['m5'],provenance,int(time.time()))
        cached['h1']=raw['h1']
        for source_tf in ('m5', 'h1'):
            reconcile(cached, source_tf, now)
        # Native provider D1 is not a certified NY17 candle; discard legacy cache.
        cached.pop("d1",None)
        cached.pop("d1_last_confirmed_day",None)
        for tf in acquisition:
            if tf in errors:
                acquisition[tf]["reason"]=errors[tf]
                if not acquisition[tf]["attempted"]:
                    acquisition[tf]["status"]="skipped"
        cached['bar_provenance']={provenance_key(tf,b['timestamp']):provenance.get(provenance_key(tf,b['timestamp']),'unknown') for tf in ('m5','h1') for b in raw[tf]}
        evaluation_now=int(time.time())
        frames={"m5":raw["m5"],"m15":aggregate(raw["m5"],300,900),"h1":raw["h1"],"h4":aggregate_h4(raw["h1"]),"d1":[],"w1":[]}
        result["pairs"][name]={tf:{"candles":rows[-100:],"quality":assess(rows,tf,evaluation_now)} for tf,rows in frames.items()}
        result["pairs"][name]["decision_data"]={"raw":{tf:raw[tf] for tf in ("m5","h1","d1")},"provenance":cached['bar_provenance'], "m5_observations":m5_observations}
        _,decision_quality=evaluate_pair(result["pairs"][name],int(time.time()))
        result["pairs"][name]["decision_quality"]=decision_quality
        result["pairs"][name]["acquisition"]=acquisition

        checks={tf:assess(rows,tf,evaluation_now) for tf,rows in frames.items()}
        # Retained-data checks are combined with verified decision-data readiness.
        required=("m5","h1","h4","d1")
        ok=all(checks[tf]["ok"] for tf in required)
        # READY must mean the latest completed M5 and H1 bars are actually present.
        # Do not promote stale cache to a tradable signal merely because counts pass.
        freshness={}
        for tf,seconds in (("m5",300),("h1",3600)):
            expected=(evaluation_now//seconds-1)*seconds
            newest=max((b["timestamp"] for b in frames[tf]),default=0)
            freshness[tf]={"expected_last_closed":expected,"actual_last":newest,
                           "latest_closed_present":newest>=expected}
        ok=ok and all(v["latest_closed_present"] for v in freshness.values()) and decision_quality["ready"]
        feed_quality=assess_feed_consistency(provenance,raw)
        mixed_sources=feed_quality["mixed_source_warning"]
        feed_consistent=feed_quality["execution_feed_consistent"]
        result["quality"][name]={"ok":ok,"required_timeframes":list(required),"timeframes":checks,"provider_errors":errors,"closed_candle_freshness":freshness,"mixed_source_warning":mixed_sources,"execution_feed_consistent":feed_consistent,"requires_single_feed_confirmation":not feed_consistent,"screening_data_ready":ok,"signal_quality_note":"Mixed provider prices: confirm swing and trigger against one consistent feed" if mixed_sources else "Freshness and required history passed"}
        if ok:result["ready_pairs"].append(name)
        result["quality"][name].update({"decision_data_ready":decision_quality["ready"],
            "data_quality_reasons":decision_quality["reasons"],
            "signal_quality_note":"; ".join(decision_quality["reasons"]) if not decision_quality["ready"] else
                "Verified decision data available for discretionary scenario review"})
        print(name,"READY" if ok else "NOT_READY",json.dumps({tf:{"ok":v["ok"],"count":v["count"]} for tf,v in checks.items()}),flush=True)
    # One bounded final M5 catch-up pass: earlier pairs may become stale while
    # the remaining pairs are fetched. Never bypass provider budgets or cooldowns.
    target = os.getenv("FX_COLLECTION_TARGET", "")
    # Allow a late data repair only with an assigned slot. Keep 45 seconds
    # for final analysis/validation and publication after the acquisition.
    retry_deadline = deadline
    if target.isdecimal():
        retry_deadline = min(deadline, time.monotonic() + int(target) - time.time() - 45)
    for name,data in result["pairs"].items():
        attempt=data.get("acquisition",{}).get("m5",{})
        catchup = attempt.setdefault("catchup", {"status":"not_needed"})
        first_request=attempt.get("request_as_of")
        catchup_now=int(time.time())
        expected=(catchup_now//300-1)*300
        provenance = data["decision_data"]["provenance"]
        missing = []
        if target.isdecimal():
            verified_rows = [bar for bar in data["decision_data"]["raw"]["m5"]
                             if provenance.get(f'm5:{bar["timestamp"]}') == "Twelve Data"]
            missing = missing_recent_m5(verified_rows, catchup_now)
        if not needs_m5_catchup(first_request, catchup_now, provenance, missing_recent=missing):
            continue
        if (not can_request(budget, reservation, time.time())
                or time.monotonic()<provider_blocked_until
                or not retry_window_open(time.monotonic(), retry_deadline, 0)):
            catchup.update(status="skipped",reason="budget_cooldown_or_deadline")
            print("M5_CATCHUP",json.dumps({"pair":name,"status":"skipped","reason":"budget_cooldown_or_deadline"}),flush=True)
            continue
        delay = minute_quota.delay(time.monotonic())
        if delay > 0:
            if not retry_window_open(time.monotonic(), retry_deadline, delay):
                catchup.update(status="skipped",reason="rate_window_deadline")
                print("M5_CATCHUP",json.dumps({"pair":name,"status":"skipped","reason":"rate_window_deadline"}),flush=True)
                continue
            if delay:
                rate_wait += delay
                time.sleep(delay)
        if (not can_request(budget, reservation, time.time())
                or not retry_window_open(time.monotonic(), retry_deadline, 0)
                or time.strftime("%Y-%m-%d", time.gmtime()) != budget["utc_day"]):
            catchup.update(status="skipped",reason="budget_day_or_deadline")
            continue
        budget["requests"]+=1
        budget["credits"]+=1
        try:
            request_at=int(time.time())
            pair=next(p for p in PAIRS if p.replace("/","")==name)
            minute_quota.reserve(time.monotonic())
            session._fx_response_received_at=None
            rows,credit_header=fetch(session,key,pair,"5min",288,request_at)
            try:actual_credits=max(1,int(credit_header))
            except (ValueError,TypeError):actual_credits=1
            budget["credits"]+=actual_credits-1
            raw=data["decision_data"]["raw"]
            merged={b["timestamp"]:b for b in raw["m5"]}
            observed=data["decision_data"]["m5_observations"]
            observed.update(record_m5_observations(
                rows,merged,session._fx_response_received_at,
                cache[name]["gap_recovery_v1"]["m5"]["pending"]))
            merged.update({b["timestamp"]:b for b in rows})
            raw["m5"]=sorted(merged.values(),key=lambda b:b["timestamp"])[-RETAINED_BARS['m5']:]
            cache[name]["m5"]=raw["m5"]
            reconcile(cache[name], "m5", request_at)
            provenance=data["decision_data"]["provenance"]
            provenance=record(provenance,"m5",rows,"Twelve Data")
            data["decision_data"]["provenance"]=provenance
            cache[name]["bar_provenance"]=provenance
            catchup.update(status="received",http_status=200,rows=len(rows))
            attempt["catchup_request_as_of"]=request_at
            attempt["catchup_returned_latest_closed"]=max((b["timestamp"] for b in rows),default=None)
            print("M5_CATCHUP",json.dumps({"pair":name,"status":"received","rows":len(rows),
                "expected":expected,"returned_latest":attempt["catchup_returned_latest_closed"]}),flush=True)
        except (requests.RequestException,ValueError,RuntimeError) as exc:
            catchup.update(status="failed",reason=type(exc).__name__,
                           http_status=exc.response.status_code if isinstance(exc,requests.HTTPError) and exc.response is not None else None)
            print("M5_CATCHUP",json.dumps({"pair":name,"status":"failed","error_type":type(exc).__name__}),flush=True)
            if isinstance(exc,requests.HTTPError) and exc.response is not None:
                try:actual_credits=max(1,int(exc.response.headers.get("api-credits-request","1")))
                except (ValueError,TypeError):actual_credits=1
                budget["credits"]+=actual_credits-1
            if isinstance(exc,requests.HTTPError) and exc.response is not None and (exc.response.status_code==429 or isinstance(exc,ProviderRateLimit)):
                try:details=exc.response.json()
                except ValueError:details={}
                if isinstance(details,dict) and details.get("code")==429 and "out of api credits for the day" in str(details.get("message","")).lower():
                    budget["provider_daily_exhausted"]=True
                retry_after=retry_after_seconds(exc.response.headers.get("Retry-After"),time.time())
                provider_blocked_until=time.monotonic()+retry_after
                cache["_primary_retry_after_until"]=int(time.time())+retry_after
    from .direct_week import migrate, pending, estimate, fetch_week, KEY
    final_now=int(time.time())
    weekly_cache=cache
    weekly_deadline=min(deadline,retry_deadline)
    due=False
    if reservation and not selected:
        migrate(cache, OUTPUT.parent.parent, final_now)
        count=len(pending(cache,final_now))
        due=bool(count and target.isdecimal() and time.monotonic()>=provider_blocked_until)
        current=all(any(row['timestamp']==(final_now//seconds-1)*seconds
                        for row in data['decision_data']['raw'][tf])
                    for data in result['pairs'].values()
                    for tf,seconds in (('m5',300),('h1',3600)))
        # Keep the ordinary M5 reference clock if responses cross a bar boundary.
        remaining=min(weekly_deadline-time.monotonic(),300-time.time()%300)
        if due and current and estimate(count)<remaining:
            from copy import deepcopy
            before={KEY:deepcopy(cache.get(KEY,{}))}
            fetch_week(cache,reservation,minute_quota,weekly_deadline,key)
            done=int(time.time())
            if done//300==final_now//300 and time.monotonic()<weekly_deadline:
                final_now=done
            else:
                weekly_cache=before
            due=False
    result["collection_diagnostics"]={"rate_wait_seconds":round(rate_wait,3),
        "deadline_remaining_seconds":round(deadline-time.monotonic(),3),
        "credit_baseline":reservation["baseline"] if reservation else None,
        "credit_reserved_total":reservation["credits"] if reservation else None}
    result["evaluated_at"]=final_now
    finalize_pairs(result, ny, final_now, weekly_cache=weekly_cache)
    result['refresh_elapsed_seconds']=round(time.monotonic()-refresh_started,2)
    # Evaluate the two Murphy strategies directly from verified indicator frames.
    result["scheduled_outlook"]=build_outlook_with_saved_calendar(
        result["pairs"],result["quality"],evaluated_at=final_now)
    if not selected and reservation is not None:
        from .scenario_guard import apply
        apply(result, cache, previous, reservation['run_id'], proof)
    assessments=result["scheduled_outlook"]["strategy_assessments"]
    print("SCHEDULED_STRATEGY_SUMMARY",json.dumps({
        "evaluated_at":final_now,"assessment_count":len(assessments),
        "assessment_counts":result["scheduled_outlook"]["assessment_counts"],
        "canonical_assessment_field":"strategy_assessments","advisory_only":True
    },ensure_ascii=False),flush=True)
    result["ready_count"]=len(result["ready_pairs"])
    result["intraday_monitoring"]={"ready_pairs":[name for name,q in result["quality"].items()
        if q.get("intraday_monitoring_ready")],
        "scope":"verified M5/H1/H4 observation only; not macro or trade clearance"}
    print("INTRADAY_MONITORING",json.dumps(result["intraday_monitoring"]),flush=True)
    from .h1_response_evidence import status as evidence_status
    result["h1_response_evidence"]=evidence_status()
    result["all_pairs_ready"]=len(result["ready_pairs"])==(1 if selected else len(PAIRS))
    result["provider_metrics"]={"yahoo_attempts":yahoo_attempts,"dukascopy_circuit_open":dukascopy_blocked,"yahoo_circuit_open":yahoo_blocked}
    result["currency_strength"]=compute_strength(result,now=final_now)
    print("CURRENCY_STRENGTH",json.dumps({k:result["currency_strength"][k] for k in
        ("algorithm","advisory_only","evaluated_at","status","universe","lookback_h1_bars",
         "coverage_pairs","expected_pairs","start_closed_at","end_closed_at",
         "scores","ranking","observations","fit_rmse_log_pct")},ensure_ascii=False),flush=True)
    if due and result["all_pairs_ready"]:
        fetch_week(cache,reservation,minute_quota,weekly_deadline,key)
    result["api_budget"]={**budget,"remaining_safe_requests":max(0,DAILY_LIMIT-DAILY_RESERVE-budget["credits"])}
    print("API_BUDGET",json.dumps(result["api_budget"]),flush=True)
    if selected:
        result["on_demand_pair"]=selected
        target=storage_root(ROOT)/"data"/"on_demand"/(selected+".json")
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_text(json.dumps(result,separators=(",",":")))
        print("ON_DEMAND_OUTPUT",target,flush=True)
    else:
        if reservation is None:
            replace(CACHE, cache)
        else:
            fingerprint = replace(CACHE, cache)
            result['reserved_cache'] = [reservation['reservation_id'], fingerprint]
        replace(OUTPUT, result)
    print("READY_PAIRS",len(result["ready_pairs"]),"/",len(PAIRS),flush=True)


def finalize_pairs(result, ny, final_now, *, weekly_cache=None):
    result["ready_pairs"]=[]
    if ny is not None:
        ny.synchronize(result)
    for name,data in result["pairs"].items():
        # The published candle view must reflect the same verified catch-up inputs
        # used by the final decision and by independent snapshot validation.
        refreshed_m5=data["decision_data"]["raw"]["m5"]
        data["m5"]={"candles":refreshed_m5[-100:],"quality":assess(refreshed_m5,"m5",final_now)}
        ny_context=ny.context(name,final_now) if ny is not None else None
        verified,quality=evaluate_pair(data,final_now,ny_context=ny_context)
        from .direct_week import bind
        bind(verified,quality,weekly_cache or {},name[:3]+'/'+name[3:],final_now)
        data["decision_quality"]=quality
        indicator_frames, input_quality = contiguous_indicator_frames(
            verified, quality, ny_study=(ny_context or {}).get("study"))
        data["indicator_input_quality"] = input_quality
        indicator_frames, data['indicator_history'] = extend_from_archive(
            indicator_frames, ny.pair_checkpoint(name) if ny is not None else None, name,
            ny_context or {}, quality, final_now)
        # D1 uses NY17. W1 is provider-only.
        for macro_tf in ("d1","w1"):
            data[macro_tf]={"candles":verified[macro_tf][-100:],
                            "quality":quality["timeframes"][macro_tf]}
        # Current standard-only profile from verified retained candles.
        # No new provider requests or changes to the collection budget.
        data['murphy_profile_version'] = 2
        refresh_strategy_indicators(data,verified,indicator_frames,quality,{})
        data['standard_technical_health'] = indicator_health(data['standard_technical_frames'], quality)
        q=result["quality"][name]
        q.update({"ok":quality["ready"] and all(quality["timeframes"][tf]["ok"] for tf in ("m5","h1","h4","d1")),"decision_data_ready":quality["ready"],
                  "intraday_monitoring_ready":quality["intraday_monitoring_ready"],
                  "intraday_monitoring_reasons":quality["intraday_monitoring_reasons"],
                  "data_quality_reasons":quality["reasons"],"closed_candle_freshness":quality["closed_candle_freshness"],
                  "retained_timeframes":q["timeframes"],"timeframes":quality["timeframes"]})
        q["screening_data_ready"]=q["ok"]
        if not quality["ready"]:
            q["signal_quality_note"]="; ".join(quality["reasons"])
        if q["ok"]:
            result["ready_pairs"].append(name)
        # Compare each provider request clock with the final verification clock.
        # Diagnostic only: this never changes readiness or the source of a candle.
        timeline={}
        for tf in ("m5","h1","d1"):
            attempt=data.get("acquisition",{}).get(tf,{})
            closed=quality.get("closed_candle_freshness",{}).get(tf,{})
            seconds=INTERVALS[tf]
            request_at=attempt.get("request_as_of")
            expected_at_request=expected_closed_timestamp(tf,request_at) if type(request_at) is int else None
            timeline[tf]={"request_as_of":request_at,
                "request_expected_last_closed":expected_at_request,
                "provider_returned_last_closed":attempt.get("returned_latest_closed"),
                "final_expected_last_closed":closed.get("expected_last_closed"),
                "final_verified_last_closed":closed.get("actual_last"),
                "crossed_close_boundary":(expected_at_request is not None and
                    closed.get("expected_last_closed") is not None and
                    expected_at_request!=closed["expected_last_closed"]),
                "request_to_final_seconds":(final_now-request_at if type(request_at) is int else None)}
        if ny is not None and ny.mode=="adopt":
            timeline["d1"]["request_calendar"]="native_provider_UTC_assumption"
            timeline["d1"]["final_calendar"]="America/New_York 17:00"
            timeline["d1"]["crossed_close_boundary"]=None
        data["freshness_timeline"]=timeline
        print("FRESHNESS_TIMELINE",json.dumps({"pair":name,"evaluated_at":final_now,
            "timeframes":timeline}),flush=True)
        print("FINAL_QUALITY",json.dumps({"pair":name,"evaluated_at":final_now,
              "ready":q["ok"],"intraday_monitoring_ready":quality["intraday_monitoring_ready"],
              "reasons":quality["reasons"],"m5_publication":quality["m5_publication"]}),flush=True)

def main():
    """Default-off publisher; NY storage and selection are explicit opt-ins."""
    from .ny_integration import configured
    ny=configured(storage_root(ROOT),CACHE,OUTPUT)
    if ny is None:return _refresh()
    global fetch,_NY_CAPTURE
    original=fetch
    previous_capture=_NY_CAPTURE
    _NY_CAPTURE=ny
    fetch=ny.wrap_fetch(original,lambda:dt.datetime.fromtimestamp(int(time.time()),dt.timezone.utc))
    try:return _refresh(ny)
    except BaseException:
        # Retain responses already received even if legacy publication fails.
        try:ny.sidecar.update(ny.queue)
        except Exception:pass
        raise
    finally:
        fetch=original
        _NY_CAPTURE=previous_capture


if __name__=="__main__":main()
