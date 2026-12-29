"""Ripresa diagnostica offline."""
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from dataclasses import replace, asdict
from worldbench.gt_segment_probe import *
from worldbench.gt_segments import local
from worldbench.gt_protocol import digest, publish, Invalid
from worldbench.gt_sources import Evidence


class ResumeTests(unittest.TestCase):
    def test_resume(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = replace(Settings().gemini,max_tokens=8192)
            block = Evidence(0,"line",1,1,"1: prova")
            scenario = dict(message="test")
            proposal = dict(units=[],gaps=[])
            original = dict(segments=[dict(proposal=proposal)])
            write_json(root/"probe_config.json",asdict(cfg))
            write_json(root/"reference.json",dict(source=block.metadata(),expected={},scenario=scenario))
            write_json(root/"metrics.json",dict(output_limit=8192,calls=[dict(model=cfg.model)]))
            write_json(root/"initial.json",sheet(original,block,False,{}))

            class Capture:
                cycles = 2
                def ask(self,task,prompt,schema,pdf,check):
                    key = dict(task=task,prompt=prompt,schema=schema,pdf=None)
                    path = root/"calls"/digest(key)[:20]
                    (path/"attempt").mkdir(parents=True)
                    write_json(path/"attempt"/"request.json",key)
                    if task=="units":
                        publish(path,key,proposal)
                    return proposal if task=="units" else dict(issues=[],scores=[],conflicts=[])

            local(Capture(),block)
            local(Capture(),block,scenario,proposal)
            initial,origin,reservation = resume(root,block,{},scenario,cfg)
            self.assertEqual(initial,original)

            class Fake:
                def structured(self,prompt,schema,pdf):
                    from types import SimpleNamespace
                    return SimpleNamespace(text='{"issues":[],"scores":[],"conflicts":[]}',
                                           tokens={"total_token_count":123},model_version="fake")
            run = new_directory(root/"runs")
            session = Probe(run/"calls",Fake(),cfg,2)
            session.monitor = Meter(root,run,Limits())
            session.monitor.session = session
            local(session,block,scenario,initial["segments"][0]["proposal"])
            self.assertEqual([task for task,_ in session.monitor.rows],["review_units"])
            self.assertEqual(budget(root,Limits())["tokens_left"],199877)
            for source,request,config in [(replace(block,text="altro"),scenario,cfg),
                                          (block,{},cfg),(block,scenario,replace(cfg,max_tokens=4096))]:
                with self.assertRaises(Invalid):
                    resume(root,source,{},request,config)
            (root/"calls"/origin["checkpoint"]/"sha256").write_text("corrupt")
            with self.assertRaises(Invalid):
                resume(root,block,{},scenario,cfg)
