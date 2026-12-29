"""Budget GT in registri isolati, senza provider remoto."""
import random
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from worldbench.gt_budget import allowance, usage
from worldbench.gt_batches import Monitor, Limits, Pause
from worldbench.gt_sources import script_blocks
from worldbench.gt_segments import adaptive, forecast
from worldbench.artifacts import new_directory


class AdaptiveTests(unittest.TestCase):
    def test_rounding(self):
        self.assertEqual(allowance(0,0,50000),dict(requests=0,tokens=0,reserve=0))
        self.assertEqual(allowance(38,265042,25000),dict(requests=48,tokens=358000,reserve=26000))
        self.assertEqual(allowance(4,800,32130)["tokens"],33130)
        self.assertEqual(allowance(4,801,32130)["tokens"],34130)
        self.assertEqual(allowance(5,800,0,"1.50")["requests"],8)
        with self.assertRaises(ValueError):
            allowance(2,200,0,"0.95")

    def test_lengths(self):
        for minutes,normal,dense in [(30,18,26),(60,37,51),(90,56,77)]:
            rng = random.Random(minutes)
            scripts = [[],[]]
            for i in range(1,minutes*6+1):
                mass,speed = rng.randint(2,98),rng.randint(3,80)
                scripts[0].append(f"Nella prova {i} il carrello di massa {mass} kg percorre {speed*5} metri in cinque secondi. La velocità media è {speed} metri al secondo.")
                scripts[1].append(f"Nel circuito Z{i} la resistenza vale {i} ohm, la corrente {i+1} mA, "
                                  f"la massa {i+2} g, la durata {i+3} s, la temperatura {i+4} K e la capacità {i+5} nF.")
            for lines,count in zip(scripts,(normal,dense)):
                blocks=list(adaptive(script_blocks(0,"\n".join(lines),6000)))
                self.assertEqual(len(blocks),count)
                self.assertGreater(forecast(blocks)["projected_total_tokens"],200000)

    def test_pdf_warning_and_reserve(self):
        from worldbench.gt_sources import Evidence
        from worldbench.gt_budget import remaining
        from worldbench.config import Settings
        none = (None,None,None)
        work = remaining([Evidence(0,"page",1,1,pdf=b"x"*40000)],
                         Settings().gemini,2,none,none,none,{}, {})
        self.assertTrue(work["visual_uncalibrated"])
        self.assertGreater(work["largest"],40000)
        self.assertEqual(work["requests"],4)

    def test_scenario_actual_and_unknown(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            meter = Monitor(root,new_directory(root/"runs"),Limits())
            meter.scenario = "test"
            meter.reserve_tokens = 30000
            with self.assertRaises(Pause):
                meter.reserve("units",1)
            meter.grant = dict(tokens=31000,requests=3)
            for tokens in (dict(total_token_count=1000),None):
                path = meter.reserve("units",1)
                meter.record("units",path,dict(tokens=tokens,error="failed"))
            self.assertEqual(usage(root,"test")["tokens"],31000)
            self.assertEqual(usage(root)["unknown"],1)
            with self.assertRaises(Pause):
                meter.reserve("repair_units",1)
            meter.grant=dict(tokens=100000,requests=2)
            with self.assertRaises(Pause):
                meter.reserve("review_units",1)
            self.assertEqual(usage(root)["requests"],2)

    def test_explicit_cumulative(self):
        from worldbench.gt_budget import plan
        from worldbench.artifacts import write_json
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            limits=Limits(requests=90,tokens=1000000)
            work=dict(requests=5,input_tokens=24706,output_tokens=4580,largest=27778,visual_uncalibrated=False)
            def quote(cap=None,code=None):
                return plan(root,"scenario",work,limits,"1.25",code,cap)
            auto=quote()
            self.assertEqual(auto["additional"]["tokens"],64778)
            cap=dict(requests=60,tokens=753190)
            code=quote(cap)["approval_code"]
            self.assertFalse((root/"permissions").exists())
            for bad in [dict(cap,tokens=1000001),dict(cap,requests=91),dict(tokens=3),dict(cap,tokens=True)]:
                with self.assertRaises(ValueError):
                    quote(bad,code)
            with self.assertRaises(ValueError):
                quote(dict(cap,tokens=700000),code)
            path=new_directory(root/"ledger")
            write_json(path/"start.json",dict(reserve=11000,start=1,scenario="scenario"))
            with self.assertRaises(ValueError):
                quote(cap,code)
            grant=quote(cap,quote(cap)["approval_code"])["grant"]
            self.assertEqual(quote()["grant"],grant)
            self.assertEqual(quote()["grant_left"],dict(requests=59,tokens=742190))
            self.assertEqual(quote()["baseline"]["held"],11000)
