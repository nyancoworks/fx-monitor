import json
import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
from fx_system import private_runtime as rt
from fx_system.delivery_bundle import SCHEMA, encode_bundle, read_for_slot


class SingleWriter(unittest.TestCase):
    def setUp(self):
        self.sha = 'a'*40
        self.env = dict(GITHUB_RUN_ATTEMPT='1', GITHUB_REF='refs/heads/main',
                        GITHUB_EVENT_NAME='workflow_dispatch')
        self.src = dict(run_id=12,evaluated_at=3140,source_commit=self.sha,
                        source_repository='nyancoworks/fx-monitor')
        self.bundle = dict(source=self.src,schema=SCHEMA,snapshot_git_blob_sha='b'*40,
                           target_scheduled_for=3600,status='saved',report_text='sample',
                           monitoring=dict(status='unavailable',text=None,event_count=None))
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name)/'bundle'

    def test_first_dispatch_and_replay(self):
        with patch.object(rt,'git',side_effect=[self.sha,self.sha+'\trefs/heads/main']):
            rt.current_writer(self.env,self.sha)
        for k,v in [('GITHUB_RUN_ATTEMPT','2'),('GITHUB_REF','refs/heads/old'),
                    ('GITHUB_EVENT_NAME','push'),('GITHUB_RUN_ATTEMPT','')]:
            self.assertRaises(ValueError,rt.current_writer,dict(self.env,**{k:v}),self.sha)

    def test_stale_checkout_or_remote(self):
        for local,remote in [('b'*40,self.sha),(self.sha,'b'*40),(self.sha,'')]:
            with patch.object(rt,'git',side_effect=[local,remote+'\trefs/heads/main']):
                self.assertRaises(ValueError,rt.current_writer,self.env,self.sha)

    def test_v1_and_duplicate_slot(self):
        rt.check_delivery(self.bundle,self.src,'b'*40,self.path)
        self.path.write_text(encode_bundle(self.bundle))
        self.assertEqual(read_for_slot(self.path.read_bytes(),3600),self.bundle)
        self.assertRaises(ValueError,rt.check_delivery,self.bundle,self.src,'b'*40,self.path)

    def test_bad_source_or_blob_or_schema(self):
        for b in [dict(self.bundle,source=dict(self.src,run_id=13)),
                  dict(self.bundle,snapshot_git_blob_sha='c'*40),dict(self.bundle,schema='other')]:
            self.assertRaises(ValueError,rt.check_delivery,b,self.src,'b'*40,self.path)
