"""Offline regression suite for the two-agent exchange."""
import json
import threading
import unittest

from feishu_codex.exchange import collaborate, InvalidCard
from feishu_codex.pipeline import Pipeline


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.flow=Pipeline()
        self.flow.begin("/team question")
        self.flow.step("server","start")
        self.stop=threading.Event()
        self.inbox=[]
        self.decisions=[]

    def simulate(self,kinds,allow=True,force=False):
        replies=iter(kinds)
        def ask(role,prompt,schema=None):
            if schema is None:
                self.flow.step(role,"start")
                return "private draft"
            card=json.loads(prompt.split("\n",1)[1])["card"]
            self.assertEqual(role,card["recipient"])
            self.assertEqual(card["replyTo"],self.inbox[-1]["id"] if self.inbox else None)
            self.inbox.append(card)
            kind=next(replies)
            if kind=="interrupt":
                self.stop.set()
            return json.dumps(dict(kind=kind,text="private "+kind))

        def decide(proposal):
            self.decisions.append(proposal)
            return allow

        return collaborate("question",ask,self.flow,self.stop,decide,force)

    def test_rework(self):
        out=self.simulate(["revise","revision","pass","ack"])
        self.assertIn("private revision",out)
        self.assertNotIn("private draft",out)
        self.assertEqual(len({x["task"] for x in self.inbox}),1)
        self.assertEqual(len({x["id"] for x in self.inbox}),4)
        self.assertEqual([x["recipient"] for x in self.inbox],["review","main"]*2)
        self.assertFalse(self.decisions)
        self.assertNotIn("private",str(self.flow.read()))

    def test_limit(self):
        self.assertIn("暂不定稿",self.simulate(["revise","revision","revise","ack"]))

    def test_owner(self):
        self.assertIn("private final",self.simulate(["decision","final"]))
        self.assertEqual(self.decisions,["private decision"])
        self.assertIn("ownerDecision",self.inbox[-1])

    def test_reject(self):
        self.assertIn("未获确认",self.simulate(["decision"],False))
        self.assertEqual(len(self.inbox),1)

    def test_manual(self):
        self.simulate(["pass","ack"],force=True)
        self.assertEqual(self.decisions,["private draft"])

    def test_invalid(self):
        with self.assertRaises(InvalidCard):
            self.simulate(["execute"])
        self.assertFalse(self.decisions)

    def test_stop(self):
        with self.assertRaises(InterruptedError):
            self.simulate(["interrupt"])
        self.assertEqual(len(self.inbox),1)


if __name__=="__main__":
    unittest.main()
