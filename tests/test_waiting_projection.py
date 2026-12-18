"""Synthetic coverage for current waiting explanations and compact cards."""
from copy import deepcopy
import unittest

from fx_system.monitor_pairs import PAIR_KEYS
from fx_system.murphy_profile import HOLD_CONDITIONS, TIMEFRAMES, refresh, selected
from fx_system.murphy_support_candidate import (
    _current_wait_text, support, candidate_task_report, LIMIT)
from fx_system.task_report import build_delivery_report, build_task_report
from fx_system.delivery_bundle import build_bundle, read_for_slot, encode_bundle
import test_murphy_profile as fixtures
CLOCK, SOURCE = fixtures.CLOCK, fixtures.SOURCE


class WaitingProjection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.MurphyProfileTest.setUpClass()
        cls.outlook = fixtures.MurphyProfileTest.outlook

    def row(self, strategy='swing'):
        return deepcopy(next(x for x in self.outlook['strategy_assessments']
                             if x['strategy']==strategy))

    def wait(self, row, *, opposite=False):
        setup, timing = TIMEFRAMES[row['strategy']][-2:]
        direction = row['direction']
        f = row['murphy_inputs']
        f[setup].update(direction=None, sb_phase='correction')
        f[timing].update(direction='short' if opposite and direction=='long' else
                         'long' if opposite else None,
                         sb_phase='trend' if opposite else 'compression')
        return refresh(row)

    def text(self,row):
        self.assertEqual(row['price_plan']['status'],'waiting')
        self.assertFalse(row['ready_to_consider'])
        return _current_wait_text(row, support(row,{'status':'unknown'},None))

    def test_lower_frame_reasons_symmetry_and_timeframes(self):
        for strategy in ('swing','daytrade'):
            for side in ('long','short'):
                row=self.row(strategy)
                base=row['murphy_inputs'][row['reference_timeframe']]
                base['sb_context']['bias']=side
                row['direction']=side
                result=self.wait(row,opposite=True)
                self.assertEqual(result['direction'],side)
                text=self.text(result)
                setup,timing=TIMEFRAMES[strategy][-2:]
                primary,reverse=('買い','売り') if side=='long' else ('売り','買い')
                self.assertIn(setup.upper()+' '+primary+'方向未成立（調整）',text)
                self.assertIn(timing.upper()+' '+reverse+'方向（逆行）',text)
                self.assertIn('確認条件：下位SB順行1σ外・再開',text)

    def test_both_lower_frames_no_direction(self):
        r=self.wait(self.row())
        self.assertIn('H1 買い方向未成立（調整）／M15 買い方向未成立（収縮）',self.text(r))

    def test_unverified_lower_frame_not_claimed_as_opposition(self):
        r=self.wait(self.row())
        r['murphy_inputs']['h1']={'status':'unverified'}
        r=refresh(r)
        self.assertIn('H1 確定足/SB未確認',self.text(r))

    def test_correction_resume_and_blue_recovery_separate(self):
        r=self.row()
        base=r['murphy_inputs']['h4']
        base['sb_phase']='correction'
        base['sb_context']['phase']='correction'
        first,second=(r['murphy_inputs'][tf] for tf in ('h1','m15'))
        first['sb_phase']='trend'
        second['sb_phase']='resume'
        second['span']['previous']['blue_position']='above'
        second['span']['last']['blue_position']='above'
        r=refresh(r)
        text=self.text(r)
        self.assertIn('H1 再開局面未成立',text)
        self.assertIn('M15 青Span回復未成立',text)
        self.assertIn('確認条件：調整中：下位SB再拡大・青Span回復',text)

    def test_zero_stop_width_and_unknown_reason(self):
        r=self.row()
        for tf in ('h1','m15'):
            f=r['murphy_inputs'][tf]
            f['reaction_low']=f['close']
        r=refresh(r)
        self.assertIn('H1 初期価格停止幅未成立／M15 初期価格停止幅未成立',self.text(r))
        r['murphy_inputs']['h1']['reaction_low'] -= .0001
        # Deliberately contradictory metadata: do not invent a cause.
        self.assertIn('現行待機理由未確認',self.text(r))

    def test_current_hold_has_priority_and_keeps_guard_reason(self):
        for key,value in HOLD_CONDITIONS.items():
            r=self.row()
            r.update(expiry_v2='hold',hold_reason=key)
            r=refresh(r)
            self.assertEqual(self.text(r),'現行待機：'+value)
            self.assertIsNotNone(r['price_plan']['stop'])

    def report_fixture(self):
        o=deepcopy(self.outlook)
        for r in o['strategy_assessments']:
            # Only synthetic rows, with two formed cards retained; waiting
            # selection remains the canonical selected() sequence.
            if r['pair'] not in PAIR_KEYS[:1]:
                self.wait(r)
        summary=dict(schema='saved_strategy_report_v1',status='saved',source=SOURCE.copy(),
            snapshot_git_blob_sha='a'*40,assessment_counts=o['assessment_counts'],
            assessment_summaries=[{k:r.get(k) for k in ('pair','strategy','assessment','grade','direction')}
                                  for r in o['strategy_assessments']])
        slot=dict(source=SOURCE.copy(),snapshot_git_blob_sha='a'*40,status='assigned',
                  target_scheduled_for=CLOCK+600)
        return o,summary,slot

    def test_all32_rank_prices_and_grouped_waiting_body(self):
        o,s,slot=self.report_fixture()
        original=deepcopy(o)
        for compact in (False,True):
            result=candidate_task_report(s,None,slot,None,o,force_compact=compact)
            self.assertEqual(result['status'],'saved')
            self.assertEqual(o,original)
            self.assertEqual(len(result['support_candidate_v1']),32)
            self.assertEqual(result['assessment_counts'],o['assessment_counts'])
            self.assertEqual([d['price_plan'] for d in result['support_candidate_v1']],
                             [r['price_plan'] for r in o['strategy_assessments']])
            cards=[c for cs in result['sections'].values() for c in cs]
            self.assertEqual([(c['pair'],c['strategy']) for c in cards],
                             [(r['pair'],r['strategy']) for r in selected(o)])
            self.assertLessEqual(len(result['report_text'].encode()),LIMIT)
            for c in cards:
                body=c['text']
                self.assertIn('主軸終値参考',body)
                self.assertIn('局所終値参考',body)
                self.assertEqual(body.count('- **価格**'),1)
                if c['heading'].endswith('待機'):
                    self.assertIn('現行待機：',body)
                    self.assertEqual(body.count('価格計画未確定'),1)
                    self.assertIn('価格停止・第1利益観測未確認',body)
                    self.assertNotIn('価格停止/第1利益観測：未確認',body)
                    self.assertIn('保存 ',body)
                else:
                    self.assertIn('初期価格停止',body)
                    self.assertNotIn('現行待機：',body)
                    self.assertNotIn('価格計画未確定',body)
            for token in ('共通注意','重要日程','報告時の有効性','赤Span独立窓','日内完結'):
                self.assertIn(token,result['report_text'])
            diag={'source':SOURCE,'snapshot_git_blob_sha':'a'*40,
                  'validation':{'passed':True},'pairs':dict.fromkeys(PAIR_KEYS)}
            delivery=build_delivery_report(result,diag)
            b=build_bundle(delivery,{})
            self.assertEqual(read_for_slot(encode_bundle(b),CLOCK+600)['report_text'],
                             result['report_text'])

    def test_partial_plan_and_prior_reason_preserved_separately(self):
        o,s,slot=self.report_fixture()
        r=next(x for x in selected(o) if x['price_plan']['status']=='waiting')
        # A new synthetic guard-hold row preserves a real stop; no entry/target.
        fresh=self.row(r['strategy'])
        fresh['pair']=r['pair']
        fresh.update(expiry_v2='hold',hold_reason='m5_path')
        fresh=refresh(fresh)
        r.update(fresh)
        self.assertEqual(r['price_plan']['status'],'waiting')
        s['assessment_summaries']=[{k:x.get(k) for k in ('pair','strategy','assessment','grade','direction')}
                                  for x in o['strategy_assessments']]
        stop=r['price_plan']['stop']
        previous={'source':SOURCE,'snapshot_git_blob_sha':'a'*40,'status':'saved',
                  'previous_source':dict(SOURCE,evaluated_at=CLOCK-600,run_id=2),
                  'rows':[{'pair':r['pair'],'strategy':r['strategy'],'status':'same_direction',
                    'previous':{'entry_condition':HOLD_CONDITIONS['reentry_pending'],'direction':r['direction'],
                                'price_plan':{'status':'waiting','stop':stop,'entry':None,'target':None}},
                    'current':{'entry_condition':r['entry_condition'],'direction':r['direction'],
                               'price_plan':r['price_plan']},
                    'changed_fields':['entry_condition'],'previous_rank':2,'current_rank':1}]}
        result=candidate_task_report(s,None,slot,previous,o)
        card=next(c['text'] for cs in result['sections'].values() for c in cs
                  if c['pair']==r['pair'] and c['strategy']==r['strategy'])
        condition=next(x for x in card.splitlines() if x.startswith('- **根拠／待機**'))
        price=next(x for x in card.splitlines() if x.startswith('- **価格**'))
        self.assertIn('現行待機：'+HOLD_CONDITIONS['m5_path'],condition)
        self.assertNotIn(HOLD_CONDITIONS['reentry_pending'],condition)
        self.assertIn('前回条件 '+HOLD_CONDITIONS['reentry_pending'],card)
        self.assertIn('条件参考 停止 ',price)
        self.assertIn('価格計画未確定（入口・利益目安）',price)
        self.assertIn('価格停止：',card)
        self.assertEqual(result['support_candidate_v1'][o['strategy_assessments'].index(r)]['price_plan'],
                         r['price_plan'])


    def test_new_generation_waiting_projection_keeps_macd_and_bundle(self):
        # Reuse the approved all-synthetic local Git save fixture, not a
        # historical generation. Missing indicator readiness is not replaced
        # by a prior value.
        import test_mt4_macd_integration as integration
        from fx_system.scheduled_outlook import build_murphy_outlook
        from fx_system.mt4_macd_reference_candidate import SCHEMA
        snapshot=integration.fixture()
        for i,pair in enumerate(PAIR_KEYS):
            if i<2:
                continue
            frames=snapshot['quality'][pair]['timeframes']
            for tf in (('h1','m15') if i%2==0 else ('m15','m5')):
                frames[tf]['ok']=False
        snapshot['scheduled_outlook']=build_murphy_outlook(
            snapshot['pairs'],snapshot['quality'],evaluated_at=integration.NOW)
        result=integration.Mt4SaveIntegration().save(snapshot)
        task=result['task-report']; bundle=result['delivery-bundle']
        self.assertEqual(task['status'],'saved')
        self.assertEqual(bundle['status'],'saved')
        self.assertEqual(task[SCHEMA]['execution_authority'],'none')
        self.assertEqual(len(task[SCHEMA]['observations']),32)
        self.assertEqual(task['source'],bundle['source'])
        self.assertEqual(task['snapshot_git_blob_sha'],bundle['snapshot_git_blob_sha'])
        self.assertEqual(task['report_text'],bundle['report_text'])
        cards=[c for section in task['sections'].values() for c in section]
        waiting=[c for c in cards if c['heading'].endswith('待機')]
        self.assertTrue(waiting)
        for card in waiting:
            self.assertIn('現行待機：',card['text'])
            self.assertIn('価格計画未確定',card['text'])
            self.assertIn('MACD標準参考',card['text'])
        self.assertIn('非ゲート',task['report_text'])
        self.assertLessEqual(len(task['report_text'].encode()),16_000)
