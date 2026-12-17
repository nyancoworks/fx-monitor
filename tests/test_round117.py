"""Round 117 isolated synthetic tests; no real candles or API calls."""
from copy import deepcopy
import json
import math
import unittest
from unittest.mock import patch

from fx_system.mt4_macd_reference_candidate import (
    SCHEMA, reference_series, axes, frame_reference, project_new_generation)
from fx_system.standard_technicals import macd
from fx_system.murphy_profile import selected
from fx_system.monitor_pairs import PAIR_KEYS
from fx_system.scheduled_outlook import build_murphy_outlook
from fx_system.strategy_report_export import build_strategy_report_export
from fx_system.task_report import build_task_report, build_delivery_report
from fx_system.murphy_support_candidate import LIMIT, candidate_task_report
from test_murphy_profile import inputs, CLOCK, SOURCE


def point(main, signal):
    return dict(main=main, signal_sma=signal, difference=main-signal)


class MacdReference(unittest.TestCase):
    def test_initialization_linear(self):
        vals=reference_series(list(range(1,81)))
        self.assertIsNone(vals[24]['main'])
        self.assertEqual(vals[25]['main'],7)
        self.assertIsNone(vals[32]['signal_sma'])
        for v in vals[33:]:
            self.assertAlmostEqual(v['main'],7)
            self.assertAlmostEqual(v['signal_sma'],7)
            self.assertAlmostEqual(v['difference'],0)
        self.assertEqual(reference_series([]),[])
        self.assertIsNone(reference_series([1]*25)[-1]['main'])
        self.assertIsNone(reference_series([1]*33)[-1]['signal_sma'])
        self.assertEqual(reference_series([1]*34)[-1]['signal_sma'],0)

    def test_sma_ema_difference_with_independent_window(self):
        closes=[100+i*.02+math.sin(i*.19)*2+math.cos(i*.43) for i in range(180)]
        baseline=macd(closes)
        result=reference_series(closes)
        for i in range(33,len(closes)):
            expected=sum(baseline[j]['line'] for j in range(i-8,i+1))/9
            self.assertAlmostEqual(result[i]['signal_sma'],expected,places=12)
            self.assertEqual(result[i]['main'],baseline[i]['line'])
        self.assertNotAlmostEqual(result[-1]['signal_sma'],baseline[-1]['signal'],places=8)
        self.assertTrue(any((r['difference']>0)!=(b['histogram']>0)
                            for r,b in zip(result[33:],baseline[33:])))

    def test_verified_prefix_is_not_truncated(self):
        x=[100+i*.04+math.sin(i*.3) for i in range(180)]
        self.assertNotAlmostEqual(reference_series(x)[-1]['main'],reference_series(x[-35:])[-1]['main'],places=8)
        self.assertNotAlmostEqual(reference_series(x)[-1]['signal_sma'],reference_series(x[-35:])[-1]['signal_sma'],places=8)

    def test_zero_cross_is_not_signal_cross(self):
        a=axes(point(-2,-3),point(2,3))
        self.assertEqual(a['main_zero_cross'],'up')
        self.assertEqual(a['signal_cross'],'down')
        self.assertEqual(a['main_zero_side'],'above')
        self.assertEqual(a['main_signal_side'],'below')
        self.assertEqual(a['main_magnitude'],'side_changed')
        a=axes(point(2,3),point(-2,-3))
        self.assertEqual(a['main_zero_cross'],'down')
        self.assertEqual(a['signal_cross'],'up')
        self.assertEqual(a['main_zero_side'],'below')

    def test_signal_cross_without_zero_cross(self):
        a=axes(point(2,1),point(1,2))
        self.assertEqual((a['main_zero_side'],a['main_zero_cross'],a['main_magnitude'],
                          a['main_signal_side'],a['signal_cross']),
                         ('above','none','contracting','below','down'))
        a=axes(point(-2,-1),point(-1,-2))
        self.assertEqual((a['main_zero_side'],a['main_zero_cross'],a['main_magnitude'],
                          a['main_signal_side'],a['signal_cross']),
                         ('below','none','contracting','above','up'))

    def test_stretch_both_signs_and_equality(self):
        for sign in (1,-1):
            self.assertEqual(axes(point(sign,0),point(sign*2,0))['main_magnitude'],'expanding')
            self.assertEqual(axes(point(sign*2,0),point(sign,0))['main_magnitude'],'contracting')
            self.assertEqual(axes(point(sign,0),point(sign,0))['main_magnitude'],'flat')
        self.assertEqual(axes(point(-1,0),point(0,0))['main_zero_cross'],'touch_zero')
        self.assertEqual(axes(point(0,0),point(1,0))['main_zero_cross'],'from_zero')
        self.assertEqual(axes(point(1,1),point(1,1))['main_signal_side'],'equal')

    def test_missing_invalid_and_boolean(self):
        for bad in (None,True,math.inf,math.nan,-1,0,'1'):
            self.assertEqual(reference_series([1]*40+[bad]),[])
        for bad in (None,True,math.inf,math.nan):
            self.assertEqual(axes(point(1,0),{'main':bad,'signal_sma':0,'difference':0})['status'],'unverified')
        self.assertEqual(axes(point(1,0),{'main':2,'signal_sma':1,'difference':2})['status'],'unverified')


class Projection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pair,quality=inputs()
        for q in quality['timeframes'].values():
            q['latest_closed_present']=True
        cls.pairs={p:deepcopy(pair) for p in PAIR_KEYS}
        cls.quality={p:deepcopy(quality) for p in PAIR_KEYS}
        cls.outlook=build_murphy_outlook(cls.pairs,cls.quality,evaluated_at=CLOCK)

    def reports(self, *, compact=False, mutate=None):
        snapshot={'scheduled_outlook':deepcopy(self.outlook),'evaluated_at':CLOCK,
                  'pairs':deepcopy(self.pairs),'quality':deepcopy(self.quality)}
        if mutate:
            mutate(snapshot)
        raw=json.dumps(snapshot,ensure_ascii=False,allow_nan=False).encode()
        outlook=snapshot['scheduled_outlook']
        export=build_strategy_report_export(raw,SOURCE)
        self.assertEqual(export['status'],'saved')
        slot={'source':SOURCE,'snapshot_git_blob_sha':export['snapshot_git_blob_sha'],
              'status':'assigned','target_scheduled_for':CLOCK+600}
        report=candidate_task_report(export,None,slot,None,outlook,force_compact=compact)
        self.assertEqual(report['status'],'saved')
        return snapshot,raw,report

    def project(self,raw,report):
        return project_new_generation(raw,report,expected_source_commit=SOURCE['source_commit'],
                                      expected_run_id=SOURCE['run_id'])

    def test_full32_and_non_gate_and_warning_preservation(self):
        for compact in (False,True):
            snapshot,raw,report=self.reports(compact=compact)
            before=deepcopy(report)
            projected=self.project(raw,report)
            self.assertEqual(report,before)
            extra=projected[SCHEMA]
            self.assertEqual(extra['display_status'],'included')
            self.assertEqual(extra['execution_authority'],'none')
            self.assertEqual(extra['snapshot_git_blob_sha'],report['snapshot_git_blob_sha'])
            self.assertEqual(len(extra['observations']),32)
            self.assertTrue(all(r['status']=='available' for r in extra['observations']))
            self.assertEqual([{k:v for k,v in o.items() if k in ('pair','strategy')} for o in extra['observations']],
                             [{k:r[k] for k in ('pair','strategy')} for r in snapshot['scheduled_outlook']['strategy_assessments']])
            self.assertEqual(projected['support_candidate_v1'],report['support_candidate_v1'])
            self.assertEqual(projected['assessment_counts'],report['assessment_counts'])
            self.assertEqual([(r['pair'],r['strategy']) for r in selected(snapshot['scheduled_outlook'])],
                             [(c['pair'],c['strategy']) for cs in projected['sections'].values() for c in cs])
            restored=projected['report_text']
            for strategy in ('swing','daytrade'):
                for old,new in zip(report['sections'][strategy],projected['sections'][strategy]):
                    self.assertEqual({k:v for k,v in old.items() if k!='text'},
                                     {k:v for k,v in new.items() if k!='text'})
                    self.assertEqual(old['text'].count('\n- '),new['text'].count('\n- '))
                    restored=restored.replace(new['text'],old['text'],1)
            restored=restored.split('\n\nMACD参考：MT4標準式')[0]
            self.assertEqual(restored,report['report_text'])
            self.assertLessEqual(len(projected['report_text'].encode()),LIMIT)
            diagnostic=dict(source=SOURCE,snapshot_git_blob_sha=report['snapshot_git_blob_sha'],
                            validation={'passed':True},pairs=dict.fromkeys(PAIR_KEYS))
            delivery=build_delivery_report(projected,diagnostic)
            self.assertEqual(delivery['status'],'saved')
            self.assertEqual(delivery['report_text'],projected['report_text'])
            self.assertEqual(json.loads(raw),snapshot)
            print(f'synthetic compact={compact} body before={len(report["report_text"].encode())} after={len(projected["report_text"].encode())} all32={len(extra["observations"])}')

    def test_source_hash_same_generation_and_no_reprojection(self):
        _,raw,report=self.reports()
        self.assertEqual(self.project(raw+b' ',report),report)
        self.assertEqual(project_new_generation(raw,report,expected_source_commit='b'*40,expected_run_id=1),report)
        self.assertEqual(project_new_generation(raw,report,expected_source_commit=SOURCE['source_commit'],expected_run_id=2),report)
        already=self.project(raw,report)
        self.assertEqual(self.project(raw,already),already)

    def test_missing_primary_prefix_unverified_no_gate(self):
        pair=PAIR_KEYS[0]
        def mutate(s):
            s['pairs'][pair]['standard_technical_frames']['h4']['verified']=False
        _,raw,report=self.reports(mutate=mutate)
        output=self.project(raw,report)
        self.assertEqual(next(r['status'] for r in output[SCHEMA]['observations'] if r['pair']==pair and r['strategy']=='swing'),'unverified')
        self.assertEqual(output['support_candidate_v1'],report['support_candidate_v1'])

    def test_reference_rejects_future_invalid_and_insufficient(self):
        p=PAIR_KEYS[0]; data=self.pairs[p];tf='h1'
        frame=data['standard_technical_frames'][tf]
        quality=self.quality[p]['timeframes'][tf]
        row=next(r for r in self.outlook['strategy_assessments'] if r['pair']==p and r['strategy']=='daytrade')
        observed=row['murphy_inputs'][tf]
        self.assertEqual(frame_reference(frame,tf,CLOCK,quality,observed)['status'],'available')
        for mode in ('future','short','duplicate','mismatch','unverified','clock'):
            f=deepcopy(frame)
            if mode=='future': f['bars'][-1]['timestamp']=CLOCK+1
            elif mode=='short': f['bars']=f['bars'][-34:]
            elif mode=='duplicate': f['bars'][0]['timestamp']=f['bars'][1]['timestamp']
            elif mode=='mismatch': f['macd']['observations'][-1]['line']+=1
            elif mode=='unverified': f['verified']=False
            else: f['evaluated_at']=CLOCK-1
            self.assertEqual(frame_reference(f,tf,CLOCK,quality,observed)['status'],'unverified',mode)
        self.assertEqual(frame_reference(frame,tf,CLOCK,dict(quality,latest_closed_present=False),observed)['status'],'unverified')

    def test_optional_capacity_original_preserved(self):
        _,raw,report=self.reports()
        body=report['report_text']
        # Valid original exactly at budget; optional supplement must not remove warnings.
        report['report_text']=body+'X'*(LIMIT-len(body.encode()))
        original=deepcopy(report)
        out=self.project(raw,report)
        self.assertEqual(out[SCHEMA]['display_status'],'omitted_capacity_original_preserved')
        self.assertEqual({k:v for k,v in out.items() if k!=SCHEMA},original)

    def test_tampered_selection_or_plan_no_projection(self):
        _,raw,report=self.reports()
        for mode in ('selected','plan','count','no_report'):
            bad=deepcopy(report)
            if mode=='selected': bad['sections']['swing'].reverse()
            elif mode=='plan': bad['support_candidate_v1'][0]['price_plan']['stop']=0
            elif mode=='count': bad['assessment_counts']['review']=31
            else: bad['status']='unavailable'
            self.assertEqual(self.project(raw,bad),bad)
