"""Offline, advisory-only economic calendar context for saved FX assessments.

Input is a separately verified snapshot, never a live network request.
No entry permission, trading action, grade, or direction is derived here.
"""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from .monitor_pairs import PAIR_KEYS
from .economic_background import summarize_background
from .saved_economic_policy import normalize_policy_reference

WINDOWS = {"swing": (86400, 7 * 86400), "daytrade": (6 * 3600, 36 * 3600)}


def _in_window(event, start, end):
    when = event.get("scheduled_at_utc")
    if type(when) is int:
        return start <= when <= end
    # Only normalized provider records may have an explicitly uncertain time.
    if "time_precision" not in event:
        return False
    first, last = event.get("time_window_start_utc"), event.get("time_window_end_utc")
    if type(first) is int and type(last) is int and first <= last:
        return first <= end and last >= start
    # A publisher date has no verified UTC instant. Include boundary days
    # conservatively across jurisdictions, without manufacturing midnight.
    lower = event.get("date_window_start") or event.get("date")
    upper = event.get("date_window_end") or event.get("date")
    try:
        if not lower or not upper:
            return True  # undated relevant event remains an explicit uncertainty
        return (date.fromisoformat(lower) <= datetime.fromtimestamp(end, timezone.utc).date() + timedelta(days=1)
                and date.fromisoformat(upper) >= datetime.fromtimestamp(start, timezone.utc).date() - timedelta(days=1))
    except (ValueError, TypeError, OverflowError, OSError):
        return True


def enrich_outlook(outlook, calendar):
    """Attach calendar evidence to exactly 32 canonical assessments.

    The caller must provide a trustworthy acquisition clock and explicit
    completeness flag. Absent/unverified input stays unavailable.
    """
    if not isinstance(outlook, dict) or type(outlook.get("evaluated_at")) is not int:
        raise ValueError("invalid outlook")
    result = deepcopy(outlook)
    clock = result["evaluated_at"]
    assessments = result.get("strategy_assessments")
    if not isinstance(assessments, list) or len(assessments) != 32:
        raise ValueError("expected 32 assessments")
    valid = (isinstance(calendar, dict) and isinstance(calendar.get("events"), list)
             and type(calendar.get("observed_at_utc")) is int
             and 0 < calendar["observed_at_utc"] <= clock)
    events = calendar["events"] if valid else []
    seen = set()
    for assessment in assessments:
        if not isinstance(assessment, dict):
            raise ValueError("invalid assessment")
        pair, strategy = assessment.get("pair"), assessment.get("strategy")
        if (not isinstance(pair, str) or len(pair) != 6 or not pair.isalpha()
                or pair not in PAIR_KEYS or strategy not in WINDOWS or (pair, strategy) in seen):
            raise ValueError("invalid or duplicate assessment")
        seen.add((pair, strategy))
        before, after = WINDOWS[strategy]
        selected = []
        for event in events:
            if not isinstance(event, dict):
                continue
            observed = event.get("observed_at_utc")
            when = event.get("scheduled_at_utc")
            currency = event.get("currency")
            if (type(observed) is not int or not 0 < observed <= calendar["observed_at_utc"]
                    or event.get("reference_only") is not True
                    or currency not in (pair[:3], pair[3:])
                    or not _in_window(event, clock - before, clock + after)):
                continue
            item = deepcopy(event)
            if type(when) is not int or when > clock or observed < when:
                for key in ("actual", "actual_raw", "surprise"):
                    item[key] = None
                item["status"] = ("time_unconfirmed" if type(when) is not int else
                                  "scheduled" if when > clock else "release_unverified")
                item["numeric_comparison_verified"] = False
            item["relation"] = "base" if currency == pair[:3] else "quote"
            item["timing"] = ("uncertain" if type(when) is not int else
                              "upcoming" if when > clock else "past_release_window")
            selected.append(item)
        selected.sort(key=lambda x: (type(x.get("scheduled_at_utc")) is not int,
                                     x.get("scheduled_at_utc") or 0, x["currency"]))
        assessment["economic_calendar_context"] = {
            "status": ("available" if calendar.get("complete") is True else "partial")
                      if valid else "unavailable",
            "events": selected,
            "attribution_url": calendar.get("attribution_url") if valid else None,
            "attribution": deepcopy(calendar.get("attribution")) if valid else None,
            "observed_at_utc": calendar["observed_at_utc"] if valid else None,
            "acquisition_age_seconds": clock-calendar["observed_at_utc"] if valid else None,
            "freshness": "unverified",
            "coverage": calendar.get("coverage", "unverified") if valid else "unverified",
            "page_complete": calendar.get("page_complete") if valid else None,
            "omitted_count": calendar.get("omitted_count", 0) if valid else 0,
            "warnings": deepcopy(calendar.get("warnings", [])) if valid else [],
            "load_reason": calendar.get("load_reason") if isinstance(calendar, dict) else None,
            "collection_status": calendar.get("collection_status") if isinstance(calendar, dict) else None,
            "advisory_only": True, "changes_grade": False,
            "market_reaction": "unassessed",
            "policy_interpretation": "unassessed",
            "background": summarize_background(selected, (pair[:3], pair[3:])),
            "value_evidence_version": 2,
        }
        if isinstance(calendar, dict) and calendar.get('collection_reason') == 'provider_payment_required':
            assessment['economic_calendar_context']['collection_reason'] = 'provider_payment_required'
        if isinstance(calendar, dict) and 'official' in calendar:
            from .official_economic_collection import for_pair
            try:
                official = for_pair(calendar['official'], pair, clock)
            except (TypeError, KeyError, AttributeError, ValueError, ArithmeticError):
                official = for_pair({}, pair, clock)
                official['refresh_failed'] = True
            if calendar.get('official_refresh_failed'):
                official['refresh_failed'] = True
                official.pop('difference', None)
            assessment['economic_calendar_context']['official'] = official
        if isinstance(calendar, dict) and isinstance(calendar.get('policy_reference'), dict):
            reference = calendar['policy_reference']
            # Keep only the two relevant currencies, even if calendar loading failed.
            normalized = normalize_policy_reference({
                'schema': 'saved_policy_reference_v1', 'facts': reference.get('facts')},
                evaluated_at=clock) if reference.get('status') == 'saved_reference' else {
                    'status': 'unavailable', 'facts': [], 'freshness': 'unverified', 'complete': False}
            normalized['facts'] = [f for f in normalized.get('facts', [])
                                   if f['currency'] in (pair[:3], pair[3:])]
            for key in ('rejected_count', 'omitted_count', 'superseded_count'):
                count = reference.get(key, 0)
                normalized[key] = normalized.get(key, 0) + (count if type(count) is int and count >= 0 else 0)
            assessment['economic_calendar_context']['policy_reference'] = normalized
        # Practical event priority depends on the final enriched calendar.
        # Reconcile before copying rows or validating/rendering the snapshot.
        if 'practical_review' in assessment:
            from .practical_review import review
            review(assessment)
    if seen != {(p, s) for p in PAIR_KEYS for s in WINDOWS}:
        raise ValueError("missing canonical assessments")
    # Snapshot validator requires row copies to match canonical assessments.
    canonical = {(a["pair"], a["strategy"]): a for a in assessments}
    rows = result.get("rows")
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("invalid outlook row")
            saved = row.get("strategy_assessments")
            if not isinstance(saved, dict) or set(saved) != set(WINDOWS):
                raise ValueError("invalid row strategy assessments")
            for strategy in WINDOWS:
                key = (row.get("pair"), strategy)
                if key not in canonical:
                    raise ValueError("unknown row strategy")
                row["strategy_assessments"][strategy] = deepcopy(canonical[key])
    result["economic_calendar_context"] = {
        "status": ("available" if calendar.get("complete") is True else "partial")
                  if valid else "unavailable",
        "observed_at_utc": calendar["observed_at_utc"] if valid else None,
        "advisory_only": True, "changes_grades": False,
    }
    if result.get('pair_context_version') in (1,2,3,4):
        from .pair_market_context import attach
        attach(result)
    return result
