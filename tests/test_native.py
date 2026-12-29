"""Protocol fixtures only. No Feishu requests, existing conversations, or model turns."""
import queue
import tempfile
import threading
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from feishu_codex.bridge import Bridge
from feishu_codex.mission import graph_key, render_png
from feishu_codex.native import NativeServer, NativeUnavailable
from feishu_codex.server import WrongProject


class NativeTests(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.s=NativeServer.__new__(NativeServer)
        self.s.folder=self.root
        self.s.events=queue.Queue()
        self.s.rpc=Mock(side_effect=self.rpc)
        self.s.write=Mock()
        self.s.close=Mock()
        self.s.active=None
        self.projects=[dict(id="p",roots=[dict(path=str(self.root))])]
        self.result=dict(thread=dict(id="parent",ephemeral=True,projectId="p",cwd=str(self.root),turns=[]),
                         sandbox=dict(type="readOnly"),approvalPolicy="on-request")
        self.flag=True
        self.bot=Mock(root=self.root,work=self.root,app="test")
        self.b=Bridge(self.bot,"owner")
        self.b.acknowledge=Mock()
        self.b.engine=Mock(side_effect=AssertionError("fixed roles must stay idle"))
        self.enterContext(patch("feishu_codex.bridge.NativeServer",return_value=self.s))
        self.enterContext(patch("feishu_codex.bridge.ensure_project",return_value=self.root))
        self.enterContext(patch("feishu_codex.bridge.threading.Thread",
            side_effect=lambda target,args,daemon:Mock(start=lambda:target(*args))))

    def rpc(self,method,**kw):
        if method=="project/list":
            return dict(data=self.projects)
        if method=="thread/list":
            return dict(data=[dict(id="bound",projectId="p")])
        if method=="thread/start":
            self.assertTrue(kw["ephemeral"])
            self.assertEqual(kw["projectId"],"p")
            self.assertEqual(kw["sandbox"],"read-only")
            return self.result
        if method=="experimentalFeature/list":
            return dict(data=[dict(name="multi_agent_v2",enabled=self.flag)])
        if method=="turn/start":
            self.assertEqual(kw["threadId"],"parent")
            return dict(turn=dict(id="turn"))
        raise AssertionError(method)

    def item(self,item,sid="parent",tid="turn"):
        self.s.events.put(dict(method="item/completed",params=dict(threadId=sid,turnId=tid,item=item)))

    def send(self):
        self.item(dict(type="agentMessage",text="虚构结果"))
        self.s.events.put(dict(method="turn/completed",params=dict(threadId="parent",
                               turn=dict(id="turn",status="completed"))))
        self.b.submit("message","原生协作：虚构问题")
        self.b.engine.assert_not_called()
        self.s.close.assert_called_once()
        self.assertIsNone(self.b.server)
        self.assertFalse(self.b.run_id)
        return self.bot.reply.call_args.args[1]

    def test_only_parent_turn_and_no_payloads_in_trace(self):
        self.item(dict(type="subAgentActivity",agentThreadId="old",kind="completed"),tid="past")
        self.item(dict(type="agentMessage",text="SECRET"),sid="child")
        self.item(dict(type="collabAgentToolCall",senderThreadId="parent",tool="spawnAgent",
                       receiverThreadIds=["a"],status="completed",prompt="SECRET",agentsStates={}))
        for sid in ("a","b","a"):
            self.item(dict(type="subAgentActivity",agentThreadId=sid,kind="completed",agentPath="SECRET"))
        self.item(dict(type="collabAgentToolCall",senderThreadId="parent",tool="wait",
                       status="completed",agentsStates={"a":{"status":"completed","message":"SECRET"}}))
        answer=self.send()
        self.assertIn("完成 2",answer)
        self.assertIn("虚构结果",answer)
        self.assertNotIn("SECRET",answer+str(self.b.flow.read()))
        self.assertIn("完成 2",self.b.flow.card_summary())
        self.assertEqual(self.b.flow.read()["route"],["in","server","原生调度","out"])
        self.assertTrue(render_png(graph_key(self.b.flow.read())).startswith(b"\x89PNG"))
        self.assertFalse(self.b.state().exists())

    def test_no_evidence_and_all_approvals_denied(self):
        for sid in ("parent","child"):
            self.s.events.put(dict(id=sid,method="item/commandExecution/requestApproval",
                                   params=dict(threadId=sid,turnId="turn")))
        self.assertIn("无法确认分工",self.send())
        self.assertEqual([c.args[0]["result"]["decision"] for c in self.s.write.call_args_list],
                         ["decline","decline"])

    def test_refuses_ambiguous_projects_and_uses_bound_id(self):
        self.projects.append(dict(id="q",roots=self.projects[0]["roots"]))
        with self.assertRaises(WrongProject):
            self.s.open_temporary()
        with self.assertRaises(WrongProject):
            self.s.open_temporary("other")
        self.assertEqual(self.s.open_temporary("bound"),"parent")

    def test_unsupported_feature_fails_without_fallback(self):
        self.flag=False
        self.assertIn("未通过",self.send())
        self.assertNotIn("turn/start",[c.args[0] for c in self.s.rpc.call_args_list])

    def test_policy_mismatch_and_preflight_cancellation(self):
        self.result["sandbox"]["networkAccess"]=True
        with self.assertRaises(NativeUnavailable):
            self.s.open_temporary()
        stop=threading.Event()
        stop.set()
        with self.assertRaises(InterruptedError):
            self.s.run_native("question",None,Mock(),stop)
        self.assertNotIn("turn/start",[c.args[0] for c in self.s.rpc.call_args_list])

    def test_no_app_server_for_empty_or_external_requests(self):
        self.b.submit("m","原生协作")
        self.b.projects.data["active"]="other"
        self.b.submit("m","原生协作：检查")
        self.assertIn("未投递",self.bot.reply.call_args.args[1])
        self.s.rpc.assert_not_called()
