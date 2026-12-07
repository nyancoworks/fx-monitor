"""Fail a refresh run when the snapshot cannot support a live FX decision.

Validation runs after saving diagnostics, so failed market-data refreshes remain visible.
"""
from __future__ import annotations
import json
import pathlib
import re
import sys
import time
from .core import PAIRS
from .data_quality import evaluate_pair
from .storage_paths import storage_root

ROOT=pathlib.Path(__file__).resolve().parents[1]

def validate(snapshot, now=None, *, ny=None, require_strategies=False, isolated_pairs=None):
    """Collect hard failures and optionally report independently verified pair outages."""
    isolated = {}
    outlook = snapshot.get('scheduled_outlook')
    records = outlook.get('strategy_assessments', []) if isinstance(outlook, dict) else []
    now=int(time.time()) if now is None else int(now)
    failures=[]
    if require_strategies or 'scheduled_outlook' in snapshot:
        from .validate_strategy_snapshot import validate_strategy_snapshot
        failures.extend(validate_strategy_snapshot(snapshot))
    transport=snapshot.get('ny17_transport')
    if transport is not None and (transport.get('restore_ok') is not True or transport.get('save_ok') is not True):
        failures.append('NY archive persistence evidence unverified')
    if now-int(snapshot.get("generated_at",0))>600:
        failures.append("snapshot older than 10 minutes")
    if int(snapshot.get("generated_at",0))>now:
        failures.append("snapshot generation time is in the future")
    # Verify the saved decision at its own clock. Wall time still governs
    # snapshot age above; validation must not demand bars closed after evaluation.
    evaluated=snapshot.get("evaluated_at", now)
    if type(evaluated) is not int or evaluated > now or evaluated <= 0 or evaluated < int(snapshot.get("generated_at",0)):
        failures.append("invalid snapshot evaluation clock")
        return failures
    for pair in PAIRS:
        name=pair.replace("/","")
        data=snapshot.get("pairs",{}).get(name,{})
        quality=snapshot.get("quality",{}).get(name,{})
        pair_failures = []
        if not quality.get("ok"):
            pair_failures.append('NOT_READY')
        context=ny.context(name,evaluated) if ny is not None else None
        _,decision_quality=evaluate_pair(data,evaluated,ny_context=context)
        pair_failures.extend(decision_quality["reasons"])
        window_failures = []
        for tf,seconds in (("m5",300),("h1",3600)):
            rows=data.get(tf,{}).get("candles",[])
            expected=(evaluated//seconds-1)*seconds
            timestamps=[bar.get("timestamp") for bar in rows]
            if any(type(t) is not int for t in timestamps):
                window_failures.append(tf+" invalid timestamp")
                continue
            if not timestamps or timestamps[-1]<expected:
                window_failures.append(tf+" missing latest closed candle")
            # Require a contiguous recent trading window, not merely a fresh final bar.
            # Weekend/session closures may legitimately interrupt FX candles, so this
            # gate checks only the last 60 minutes on active weekday sessions.
            weekday=__import__("datetime").datetime.fromtimestamp(expected,__import__("datetime").timezone.utc).weekday()
            if weekday<5 and tf=="m5":
                recent=set(t for t in timestamps if isinstance(t,int))
                missing=[t for t in range(expected-11*300,expected+1,300) if t not in recent]
                if missing:
                    window_failures.append("m5 recent 12-bar window has "+str(len(missing))+" gaps")
            if timestamps!=sorted(set(timestamps)):
                window_failures.append(tf+" unsorted or duplicate candles")
        if not pair_failures and not window_failures:
            continue
        pending = ([r for r in records if isinstance(r, dict) and r.get('pair') == name]
                   if isinstance(records, list) else [])
        missing_required = any(
            'latest verified closed candle missing' in reason or 'recent 12-bar window' in reason
            for reason in decision_quality["reasons"])
        if (isolated_pairs is not None and missing_required and not quality.get('ok')
                and {r.get('strategy') for r in pending} == {'swing', 'daytrade'}
                and all(r.get('assessment') == 'evaluation_pending'
                        and r.get('ready_to_consider') is False
                        and r.get('price_plan', {}).get('status') == 'unavailable' for r in pending)
                and all(_is_pair_availability_failure(reason) for reason in pair_failures + window_failures)
                and not any(v.get('invalid_candle') for v in decision_quality['exclusions'].values())):
            isolated[name] = pair_failures + window_failures
        else:
            failures.extend(name+': '+reason for reason in pair_failures)
            failures.extend(name+':'+reason for reason in window_failures)
    if isolated:
        expected = {pair.replace('/', '') for pair in PAIRS}
        if (set(snapshot.get('pairs', {})) != expected or set(snapshot.get('quality', {})) != expected
                or set(isolated) == expected or not isinstance(transport, dict)):
            failures.append('partial snapshot requires complete pair identities, archive evidence and a healthy pair')
        elif not failures:
            isolated_pairs.update(isolated)
    return failures


def _is_pair_availability_failure(reason):
    return reason == 'NOT_READY' or re.fullmatch(
        r'(?:m5|m15|h1|h4): (?:verified history insufficient \(\d+/\d+\)|'
        r'verified completed candles stale or missing|latest verified closed candle missing)'
        r'|(?:m5|h1) missing latest closed candle|m5:? recent 12-bar window has \d+ gaps', reason
    ) is not None


def main():
    root=storage_root(ROOT)
    data=json.loads((root/"data/latest.json").read_text())
    from .ny_integration import configured
    ny=configured(root,root/"data/cache.json",root/"data/latest.json")
    if ny is not None:
        try:ny.value=ny.sidecar.load()
        except Exception:ny.failure="NY archive unavailable; manual recovery required"
    from .acceptance_target import enabled
    import os
    clock = int(os.environ["FX_ACCEPTANCE_CLOCK"]) if enabled() else None
    isolated = {}
    failures=validate(data,now=clock,ny=ny,require_strategies=True,isolated_pairs=isolated)
    print("SNAPSHOT_VALIDATION",json.dumps({"passed":not failures,"failures":failures,
                                           "isolated_pairs":isolated if not failures else {}}))
    if failures:
        sys.exit(1)

if __name__=="__main__":
    main()


