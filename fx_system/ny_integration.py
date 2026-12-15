"""Opt-in NY17 publisher integration; performs no network requests."""
import datetime as dt
import json
import os
from pathlib import Path
from diagnostics.issue43_ny_incremental import PAIRS,UTC,snapshot
from .indicator_inputs import MACRO_TARGETS
from diagnostics.issue43_ny_runtime import observation
from .monitor_pairs import PINNED_ORIGINAL_PAIRS

class NYIntegration:
    def __init__(self,*,mode,directory,source_contract_verified=False,publication_verified=False,publication_lag_seconds=None,closed_holidays=(),evidence_profile=None,evidence_directory=None):
        if mode not in ('shadow','adopt'):raise ValueError('invalid NY mode')
        if type(source_contract_verified) is not bool or type(publication_verified) is not bool:raise ValueError('explicit evidence flags required')
        if publication_lag_seconds is not None and (type(publication_lag_seconds) is not int or publication_lag_seconds<0):raise ValueError('invalid publication lag')
        from .ny17_storage.sidecar import PartitionedSidecar
        self.mode=mode;self.sidecar=PartitionedSidecar(directory)
        self.source_verified=source_contract_verified
        self.publication_verified=publication_verified and publication_lag_seconds is not None
        self.lag=publication_lag_seconds if publication_lag_seconds is not None else 0
        self.holidays=tuple(closed_holidays);self.queue=[];self.value=None;self.failure=None;self.invalid_pairs=set()
        self.evidence_profile=evidence_profile;self.evidence_directory=evidence_directory;self.original_contracts=None
        if evidence_profile is not None:
            from .ny_observed_policy import PROFILE
            if evidence_profile!=PROFILE:raise ValueError('unsupported NY evidence profile')
            if evidence_directory is None:raise ValueError('immutable original evidence required')
            # Receipt completeness is the proposed publication policy; never a
            # claimed arbitrary provider delay such as the old 300-second fixture.
            self.lag=0

    def incoming_h1_blocks(self):
        if os.getenv('FX_NY17_RESTORE_FAILED') == '1':
            return {}
        try:
            return self.sidecar.incoming_h1_blocks()
        except Exception:
            # Leave ordinary acquisition intact; existing synchronization
            # verifies the archive and blocks adoption if it is unavailable.
            return {}

    def check_payload(self,payload,pair,now):
        """Filtered-out malformed CLOSED H1 must not silently preserve old history."""
        from .core import parse_row
        try:
            if not isinstance(payload.get('values'),list):raise ValueError('invalid source list')
            for row in payload['values']:
                date=dt.datetime.fromisoformat(row['datetime'].replace(' ','T'))
                if date.tzinfo is None:date=date.replace(tzinfo=UTC)
                stamp=int(date.timestamp())
                if stamp%3600 or (stamp+3600<=now and parse_row(row,3600,now) is None):raise ValueError('invalid closed H1')
        except (ValueError,TypeError,KeyError,OverflowError,AttributeError):self.invalid_pairs.add(pair.replace('/',''))

    def wrap_fetch(self,fetch,clock):
        def wrapped(session,key,pair,interval,limit,now):
            try:returned=fetch(session,key,pair,interval,limit,now)
            except Exception:
                if interval=='1h':self.queue.append({'pair':pair.replace('/',''),'capture_error':True})
                raise
            if interval=='1h':
                try:
                    if pair.replace('/','') in self.invalid_pairs:raise ValueError('invalid source batch')
                    self.queue.append(observation(pair,returned[0],clock()))
                except Exception:self.queue.append({'pair':pair.replace('/',''),'capture_error':True})
            return returned
        return wrapped

    def synchronize(self,production):
        if os.getenv('FX_NY17_RESTORE_FAILED') == '1':
            self.value=None;self.failure='NY remote restore failed; persistent continuity unverified'
            self.queue=[]
            return
        try:
            if self.evidence_profile is not None:
                from .ny_observed_policy import verify_originals
                self.original_contracts=verify_originals(self.evidence_directory)
                self.original_contracts={p:o for p,o in self.original_contracts.items()
                    if 'received_as_of_utc' not in o or
                    dt.datetime.fromisoformat(o['received_as_of_utc']).timestamp()<=production['evaluated_at']}
                if (Path(self.evidence_directory)/'additional-originals.json').exists():
                    self.sidecar.seed_additional_originals(self.evidence_directory,production['evaluated_at'])
                # No unpinned partial genesis for a new pair: install its complete
                # immutable seed before capturing normal rolling H1 responses.
                missing=set(PAIRS)-set(self.original_contracts)-set(PINNED_ORIGINAL_PAIRS)
                if missing:
                    production={**production,'pairs':{p:d for p,d in production['pairs'].items() if p not in missing}}
                    self.queue=[item for item in self.queue if item.get('pair') not in missing]
            self.sidecar.synchronize(production,self.queue,publication_lag_seconds=self.lag,closed_holidays=self.holidays)
            self.value=self.sidecar.load()
        except Exception:self.value=None;self.failure='NY archive unavailable; manual recovery required'
        self.queue=[]

    def pair_checkpoint(self, pair):
        if self.value is None:
            return None
        return self.sidecar.load_pair(pair)

    def context(self,pair,now):
        value = self.pair_checkpoint(pair)
        blockers=[];study=None;availability=None
        if value is None:blockers.append(self.failure or 'NY archive not synchronized')
        else:
            if pair in value['blocked_pairs']:blockers.append('NY incoming source batch rejected')
            clock=dt.datetime.fromtimestamp(now,UTC)
            from .ny_availability import observed_availability
            try:
                availability=observed_availability(value,pair,now)
                blockers.extend(availability['reasons'])
            except (ValueError,TypeError,KeyError,OverflowError):
                blockers.append('NY source availability audit failed')
            if any(r['pair']==pair and dt.datetime.fromisoformat(r['available_at_utc'])>clock for r in value['receipts']):blockers.append('NY H1 unavailable at evaluation clock')
            try:study=snapshot(value['archive'],pair,clock,publication_lag_seconds=self.lag,closed_holidays=self.holidays,
                               indicator_daily_limit=MACRO_TARGETS['d1'], daily_only=self.mode=='adopt')
            except Exception:blockers.append('NY snapshot validation failed')
        context={'mode':self.mode,'evaluated_at':now,'study':study,'blockers':list(dict.fromkeys(blockers)),
                'observed_availability':availability,
                'source_contract_verified':self.source_verified,'publication_verified':self.publication_verified}
        if self.evidence_profile is not None and value is not None:
            from .ny_observed_policy import verify_originals,apply_observed_profile
            try:
                if self.original_contracts is None:self.original_contracts=verify_originals(self.evidence_directory)
                context=apply_observed_profile(context,value,pair,self.original_contracts)
            except (ValueError,TypeError,KeyError,OverflowError,OSError):
                context.update(source_contract_verified=False,publication_verified=False)
                context['blockers'].append('NY immutable original evidence unavailable')
        if (context.get('evidence_profile') and context['source_contract_verified']
                and not context['blockers'] and study and study['calendar_ready']):
            from .ny_history_segments import extend_study
            try:
                context['study'] = extend_study(
                    self.sidecar.directory.parent / 'ny17-history', pair,
                    value['archive']['pairs'][pair], study, clock)
            except (ValueError, TypeError, KeyError, OSError, OverflowError):
                context['indicator_archive_rejected'] = True
        return context


def configured(root,cache_path,output_path):
    mode=os.getenv('FX_NY17_MODE','off')
    if mode=='off':return None
    directory=Path(os.environ['FX_NY17_ARCHIVE_DIR'])
    if not directory.is_absolute():raise ValueError('absolute private archive directory required')
    resolved=directory.resolve()
    if resolved==Path(root).resolve() or resolved==Path(cache_path).parent.resolve() or resolved==Path(output_path).parent.resolve():raise ValueError('independent archive directory required')
    for legacy in (Path(cache_path).resolve(),Path(output_path).resolve()):
        if resolved==legacy or resolved in legacy.parents:raise ValueError('legacy destination forbidden')
    lag=os.getenv('FX_NY17_PUBLICATION_LAG_SECONDS')
    profile=os.getenv('FX_NY17_EVIDENCE_PROFILE') or None
    integration = NYIntegration(mode=mode,directory=directory,source_contract_verified=os.getenv('FX_NY17_SOURCE_CONTRACT_VERIFIED')=='1',publication_verified=os.getenv('FX_NY17_PUBLICATION_VERIFIED')=='1',publication_lag_seconds=int(lag) if lag is not None else None,closed_holidays=json.loads(os.getenv('FX_NY17_CLOSED_HOLIDAYS','[]')),
                         evidence_profile=profile,evidence_directory=Path(root)/'evidence/issue43-h1-originals' if profile else None)

    return integration
