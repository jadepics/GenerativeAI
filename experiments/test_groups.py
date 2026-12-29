import unittest
from .groups import analyze, build, validate, Simulation, digest


class Checks(unittest.TestCase):
    def setUp(self):
        self.facts = {k:dict(statement="Valore = 1",reference=dict(source=i)) for i,k in enumerate("abc")}

    def test_identity(self):
        for a,b in (("x","a"),("b","b")):
            with self.assertRaises(ValueError):
                validate(dict(links=[dict(a=a,b=b,kind="conflict")]),self.facts)
        with self.assertRaises(ValueError):
            validate(dict(links=[dict(a="a",b="b",kind="uncertain")]*2),self.facts)

    def test_conflict(self):
        for third in (None,"conflict","uncertain"):
            decisions={("a","b"):"equivalent",("b","c"):"equivalent"}
            if third:
                decisions["a","c"]=third
            group=build(self.facts,decisions)
            self.assertEqual(len(group["singletons"]),1)
            self.assertEqual(len(group["groups"][0]["members"]),2)

    def test_recover_omission(self):
        class Miss(Simulation):
            def ask(self,phase,*args):
                if phase=="group":
                    return dict(links=[])
                return super().ask(phase,*args)
        before=digest(self.facts)
        gold={("a","b"):"equivalent",("b","c"):"conflict"}
        result=analyze(Miss(gold),self.facts)
        self.assertEqual(len(result["relations"]),2)
        self.assertEqual(digest(self.facts),before)
        self.assertEqual(analyze(Simulation({}),self.facts)["partition"]["singletons"],list("abc"))
