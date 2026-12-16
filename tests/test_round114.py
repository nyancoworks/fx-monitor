"""Pure synthetic cases; no live fetch, writes only examples local to this round."""
import unittest
from copy import deepcopy
import test_murphy_profile as fixtures
SOURCE, CLOCK = fixtures.SOURCE, fixtures.CLOCK
from fx_system.murphy_profile import selected
from fx_system.monitor_pairs import PAIR_KEYS
from fx_system.murphy_support_candidate import (
    candidate_task_report, frame_support, support, prior_support, time_support, LIMIT)
from fx_system.task_report import build_task_report, build_delivery_report
from fx_system.delivery_bundle import build_bundle, read_for_slot, encode_bundle

class Candidate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.MurphyProfileTest.setUpClass()
        cls.outlook=fixtures.MurphyProfileTest.outlook
    def setUp(self):
        self.o=deepcopy(self.outlook)
        self.r={'schema':'saved_strategy_report_v1','status':'saved','source':SOURCE.copy(),'snapshot_git_blob_sha':'a'*40}
        self.sync_report()
        self.slot={**self.r,'status':'assigned','target_scheduled_for':CLOCK+600}
    def sync_report(self):
        self.r['assessment_counts']=deepcopy(self.o['assessment_counts'])
        self.r['assessment_summaries']=[{k:r.get(k) for k in ('pair','strategy','assessment','grade','direction')} for r in self.o['strategy_assessments']]
    def run_candidate(self,**kw):
        return candidate_task_report(self.r,None,self.slot,None,self.o,**kw)
    def test_all32_and_selection_unchanged(self):
        before=deepcopy(self.o)
        for mode in (False,True):
            result=self.run_candidate(force_compact=mode)
            self.assertEqual(result['status'],'saved')
            self.assertEqual(len(result['support_candidate_v1']),32)
            self.assertEqual({(r['pair'],r['strategy']) for r in result['support_candidate_v1']},
                             {(p,s) for p in PAIR_KEYS for s in ('swing','daytrade')})
            actual=[(r['pair'],r['strategy']) for rows in result['sections'].values() for r in rows]
            self.assertEqual(actual,[(r['pair'],r['strategy']) for r in selected(self.o)])
            self.assertLessEqual(len(result['report_text'].encode()),LIMIT)
            for word in ('報告時の有効性','初期価格停止','主軸終値参考','局所終値参考','費用前','重要日程','赤Span独立窓','日内完結'):
                self.assertIn(word,result['report_text'])
            self.assertEqual(before,self.o)
    def test_short_mobile_projection_retains_all_levels_and_common_warnings_once(self):
        for compact in (False,True):
            result=self.run_candidate(force_compact=compact)
            body=result['report_text']
            self.assertEqual(result['status'],'saved')
            self.assertLess(len(body.encode()),7000)
            for value in ('報告時の有効性','赤Span独立窓','日内完結','重要日程','前回経路：全掲載候補で未確認'):
                self.assertEqual(body.count(value),1)
            cards=[c for cs in result['sections'].values() for c in cs]
            self.assertEqual(len(cards),6)
            for c in cards:
                self.assertLessEqual(sum(line.startswith('- ') for line in c['text'].splitlines()),5)
                self.assertIn('利益目安',c['text'])
                self.assertIn('狭い停止幅',c['text'])
                self.assertIn('撤退・保護',c['text'])
            self.assertEqual([d['price_plan'] for d in result['support_candidate_v1']],
                             [r['price_plan'] for r in self.o['strategy_assessments']])
    def test_symmetry_and_exact_boundaries(self):
        frame={'status':'available','closed_at':CLOCK,'close':12,
               'sb_phase':'trend','sb_context':{'phase':'trend','lag':'above','bias':'long','width':'expanding','inside':False,'outside':True,'was_outside':True},
               'bands':{'1':{'lower':9,'upper':11}},'reaction_low':10,'reaction_high':13}
        for side in ('long','short'):
            x=deepcopy(frame)
            if side=='short':
                x.update(close=8,reaction_low=7,reaction_high=10)
                x['sb_context'].update(lag='below',bias='short')
            self.assertEqual(frame_support(x,'h1',side,CLOCK)['state'],'maintain')
            x['close']=11 if side=='long' else 9
            x['sb_context'].update(inside=True,outside=False,width='contracting')
            self.assertEqual(frame_support(x,'h1',side,CLOCK)['state'],'protect')
            x['close']=9 if side=='long' else 11
            x['sb_context'].update(width='flat')
            self.assertEqual(frame_support(x,'h1',side,CLOCK)['state'],'wait')
            x['close']=8 if side=='long' else 12
            x['sb_context'].update(inside=False)
            self.assertEqual(frame_support(x,'h1',side,CLOCK)['state'],'exit')
            x['closed_at']=CLOCK+1
            self.assertEqual(frame_support(x,'h1',side,CLOCK)['state'],'unknown')
    def test_correction_and_span_roles(self):
        row=deepcopy(selected(self.o)[0]);base=row['murphy_inputs'][row['reference_timeframe']]
        base.update(sb_phase='correction',close=base['center'])
        base['sb_context'].update(phase='correction',inside=True,outside=False,width='contracting')
        result=support(row,{'status':'unknown'},None)
        self.assertEqual(result['bias'],'long');self.assertEqual(result['correction_direction'],'short')
        self.assertEqual(result['direction'],'long')
        self.assertEqual(result['main']['state'],'protect')
        base['span']={}
        self.assertEqual(support(row,{'status':'unknown'},None)['main']['span']['status'],'unknown')
    def test_future_missing_and_inconsistent(self):
        row=deepcopy(selected(self.o)[0]);b=row['murphy_inputs'][row['reference_timeframe']]
        for case in ('future','missing','inconsistent','bool'):
            x=deepcopy(b)
            if case=='future':x['closed_at']=CLOCK+1
            if case=='missing':x['status']='unverified'
            if case=='inconsistent':x['sb_context']['inside']=not x['sb_context']['inside']
            if case=='bool':x['close']=True
            self.assertEqual(frame_support(x,row['reference_timeframe'],row['direction'],CLOCK)['state'],'unknown')
    def test_reentry_hold_and_skip_counts(self):
        rows=self.o['strategy_assessments']
        rows[0].update(ready_to_consider=False,hold_reason='reentry_pending')
        rows[0]['price_plan']['status']='waiting'
        rows[1].update(assessment='skip',direction=None,ready_to_consider=False)
        rows[1]['price_plan']['status']='unavailable'
        rows[2].update(assessment='evaluation_pending',direction=None,ready_to_consider=False)
        rows[2]['price_plan']['status']='unavailable'
        self.o['assessment_counts']={'review':30,'skip':1,'evaluation_pending':1}
        self.sync_report()
        res=self.run_candidate()
        self.assertEqual(res['status'],'saved')
        states=[x['state'] for x in res['support_candidate_v1']]
        self.assertEqual(states.count('待機'),1);self.assertEqual(states.count('見送り'),1);self.assertEqual(states.count('評価保留'),1)
        self.assertIn('再仕掛けの条件未成立',res['report_text'])
    def test_stop_target_and_conflict_both_sides(self):
        for direction in ('long','short'):
            r=deepcopy(selected(self.o)[0]);r['direction']=direction
            p=r['price_plan'];p['stop']=p['current'];p['target']=p['current']
            d=support(r,{'status':'unknown'},None)
            self.assertEqual(d['price_stop'],'at_reference_price')
            self.assertEqual(d['objective'],'at_reference_price')
            if direction=='long': self.assertTrue(d['conflict'])
            p['price_closed_at']=CLOCK+1
            d=support(r,{'status':'unknown'},None)
            self.assertEqual(d['price_stop'],'unknown')
            self.assertEqual(d['objective'],'unknown')
    def test_prior_competing_same_bar_and_missing(self):
        row=deepcopy(selected(self.o)[0]);plan=row['price_plan']
        p={'pair':row['pair'],'strategy':row['strategy'],
           'previous':{'direction':row['direction'],'price_plan':{'stop':1,'target':2}},
           'current':{'direction':row['direction'],'price_plan':plan}}
        before=CLOCK-600
        def hit(level):return {'level':level,'bar_opened_at':before,'bar_closed_at':before+300,'is_close_based_withdrawal':False}
        p['previous_condition_followthrough']={'status':'observed_saved_candles','through':CLOCK,
            'saved_evaluated_at':before,'missing_or_unverified_m5_count':0,'is_entry_or_fill':False,
            'original_invalidation':1,'original_target':2,'invalidation_touch':hit(1),'target_touch':hit(2)}
        self.assertEqual(prior_support(p,row)['order'],'same_bar_unknown')
        p['previous_condition_followthrough']['target_touch']['bar_closed_at']=CLOCK+1
        self.assertEqual(prior_support(p,row)['status'],'unknown')
        p['previous_condition_followthrough']['missing_or_unverified_m5_count']=1
        self.assertEqual(prior_support(p,row)['status'],'unknown')
    def test_branch_shape_and_counts_fail_closed(self):
        for how in ('slot','source','blob','clock','duplicate','count','missing','summary'):
            with self.subTest(how=how):
                self.setUp()
                if how=='slot':self.slot['target_scheduled_for']=CLOCK
                if how=='source':self.slot['source']={**SOURCE,'run_id':5}
                if how=='blob':self.slot['snapshot_git_blob_sha']='b'*40
                if how=='clock':self.o['evaluated_at']=CLOCK+1
                if how=='duplicate':self.o['strategy_assessments'][1]=self.o['strategy_assessments'][0]
                if how=='count':self.o['assessment_counts']['review']-=1
                if how=='missing':self.o['strategy_assessments'].pop()
                if how=='summary':self.r['assessment_summaries'][0]['direction']='short'
                self.assertEqual(self.run_candidate()['status'],'unavailable')
    def test_time_context_is_reference_and_verified(self):
        ctx=next(iter(self.o['activate_time_context'].values()))
        self.assertEqual(time_support(ctx,CLOCK)['status'],'available')
        self.assertEqual(time_support(ctx,CLOCK+1)['status'],'unknown')
        req={'direction','grade','price_plan','assessment'}
        self.assertTrue(all(req<=r.keys() for r in self.o['strategy_assessments']))
    def test_oversize_refuses_without_dropping_warning(self):
        for r in self.o['strategy_assessments']:r['entry_condition']='検証用重要条件'*5000
        out=self.run_candidate()
        self.assertEqual(out['status'],'unavailable');self.assertIsNone(out['report_text'])
    def test_producer_to_bundle_and_slot(self):
        r=build_task_report(self.r,None,self.slot,None,outlook=self.o)
        self.assertEqual(r['status'],'saved')
        diag={'source':SOURCE,'snapshot_git_blob_sha':'a'*40,'validation':{'passed':True},'pairs':dict.fromkeys(PAIR_KEYS)}
        d=build_delivery_report(r,diag)
        self.assertEqual(d['status'],'saved')
        b=build_bundle(d,{})
        self.assertEqual(read_for_slot(encode_bundle(b),CLOCK+600)['report_text'],r['report_text'])
        with self.assertRaises(ValueError):read_for_slot(encode_bundle(b),CLOCK+1200)
        diag['source']={**SOURCE,'run_id':2}
        self.assertEqual(build_delivery_report(r,diag)['status'],'unavailable')
    def test_auto_compact_keeps_all_candidates_and_warning(self):
        r=selected(self.o)[0]
        r['economic_calendar_context']={'status':'partial','official':{
            'rates':{},'policy':{r['pair'][:3]:{'bank':'Synthetic','date':'2026-01-01','url':'https://example.invalid/'+'x'*16000}},'calendars':{}},
            'events':[{'currency':r['pair'][:3], 'impact':'high','timing':'upcoming','provider_status':'scheduled',
                       'title':'Synthetic warning','scheduled_at_utc':CLOCK+900,'freshness':'stale'}]}
        out=self.run_candidate()
        self.assertEqual(out['status'],'saved')
        self.assertIn('簡潔版',out['report_text'])
        self.assertIn('Synthetic warning',out['report_text'])
        self.assertEqual(sum(map(len,out['sections'].values())),6)
        self.assertLessEqual(len(out['report_text'].encode()),LIMIT)
    def test_isolation_guard_remains_in_existing_delivery_builder(self):
        r=build_task_report(self.r,None,self.slot,None,outlook=self.o)
        r['isolated_pairs']=['EURUSD']
        r['report_text']='**一部評価保留** EUR/USD\n'+r['report_text']
        diag={'source':SOURCE,'snapshot_git_blob_sha':'a'*40,'validation':{'passed':True,'isolated_pairs':{'EURUSD':{}}},'pairs':dict.fromkeys(PAIR_KEYS),'evaluation_evidence':{'status':'saved'}}
        d=build_delivery_report(r,diag,now=CLOCK+1)
        self.assertEqual(d['status'],'saved')
        self.assertEqual(build_bundle(d,{})['status'],'unavailable')
        e={**d,'schema':'fx_delivery_evidence_v1','events':[],'event_count':0}
        b=build_bundle(d,e)
        self.assertEqual(b['status'],'saved')
        self.assertIn('一部評価保留',read_for_slot(encode_bundle(b),CLOCK+600)['report_text'])
        self.assertEqual(b['monitoring']['event_count'],0)
    def test_important_warning_in_normal_and_compact(self):
        for row in selected(self.o):
            row['economic_calendar_context']={'status':'partial','events':[{
                'currency':row['pair'][:3],'impact':'high','timing':'upcoming','provider_status':'scheduled',
                'title':'Synthetic warning','scheduled_at_utc':CLOCK+900,'freshness':'stale'}]}
        for mode in (False,True):
            r=self.run_candidate(force_compact=mode)
            self.assertEqual(r['status'],'saved')
            self.assertIn('Synthetic warning',r['report_text'])
            self.assertIn('鮮度未確認',r['report_text'])
            self.assertEqual(r['report_text'].count('重要日程'),1)

if __name__=='__main__':unittest.main()
