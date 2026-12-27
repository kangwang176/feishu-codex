"""No live messages or changes to any real desktop thread."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch
import tempfile
import threading
import uuid

from bridge import Bridge
from desktop_queue import DesktopQueue, extract
from live import HandoffError
from server import WrongProject,MissingRecord


def turn(cid="c",text="p",status="completed",answer="answer"):
    return dict(status=status,items=[
        dict(type="userMessage",clientId=cid,content=[dict(type="text",text=text)]),
        dict(type="agentMessage",phase="commentary",text="partial"),
        dict(type="agentMessage",phase="final_answer",text=answer)])


class QueueTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name).resolve()
        self.b=b=Bridge(Mock(root=root,work=root,app="test"),"owner")
        self.s=s=Mock(folder=root,info={"codexHome":str(root)},active=None)
        self.bindings=[]
        for role in ("main","review"):
            sid=str(uuid.uuid4())
            b.state(role).write_text(sid)
            self.bindings.append((role,b.state(role),sid))
        self.messages=[]
        self.result=[]
        self.waiting=[]
        self.owner=self.enterContext(patch("desktop_queue.desktop_owner",return_value=123))
        self.enterContext(patch.dict("os.environ",CODEX_HOME=str(root)))
        self.enterContext(patch("bridge.ensure_project",return_value=root))
        self.enterContext(patch("bridge.Server",return_value=s))
        s.rpc.side_effect=self.rpc
        self.queue=DesktopQueue(s,b.stopped)

    def rpc(self,method,**kwargs):
        sid=kwargs.get("threadId")
        if method=="thread/read":
            return dict(thread=dict(id=sid,cwd=str(self.b.folder),projectId="p"))
        if method=="project/list":
            return dict(data=[dict(id="p",roots=[dict(path=str(self.b.folder))])])
        if method=="thread/turns/list":
            return dict(data=self.result)
        if method=="thread/queue/list":
            return dict(data=self.waiting)
        if method=="thread/queue/add":
            self.messages.append(kwargs)
            answer=["draft",'{"kind":"pass","text":"ok"}','{"kind":"ack","text":"ok"}'][len(self.messages)-1]
            self.result=[turn(kwargs["clientUserMessageId"],kwargs["input"][0]["text"],answer=answer)]
            return dict(queuedSubmission=dict(id="ours",clientUserMessageId=kwargs["clientUserMessageId"]))
        if method=="thread/queue/delete":
            return {"deleted":True}
        raise AssertionError(method)

    def submit(self,text,allow=True):
        b=self.b
        def decide(mid,card):
            self.assertFalse(self.messages)
            self.assertIn("沿用桌面模型和权限",str(card))
            b.callback(b.uid,dict(ticket=b.pending["key"],choice="yes" if allow else "no"))
        b.send_card=Mock(side_effect=decide)
        def inline(target,args,daemon):
            return Mock(start=lambda:target(*args))
        with patch("bridge.threading.Thread",side_effect=inline),patch.object(b.stopped,"wait",return_value=False):
            b.submit("mid",text)

    def test_team_waits_for_owner_and_correlates_all_turns(self):
        self.submit("/desktop team 验算")
        self.assertEqual([m["threadId"] for m in self.messages],
                         [self.b.sid(),self.b.sid("review"),self.b.sid()])
        self.assertEqual(len({m["clientUserMessageId"] for m in self.messages}),3)
        self.assertIn("复核通过",self.b.bot.reply.call_args.args[1])
        self.assertIn("JSON",self.messages[1]["input"][0]["text"])
        self.s.close.assert_called_once()
        self.s.reserve.assert_not_called()
        self.s.ask.assert_not_called()

    def test_decline(self):
        self.submit("/desktop ask 验算",False)
        self.assertFalse(self.messages)
        self.assertIn("未投递",self.b.bot.reply.call_args.args[1])

    def test_preflight_fails_for_other_writer_or_queued_work(self):
        self.owner.side_effect=[123,124]
        with self.assertRaises(HandoffError):
            self.queue.preflight(self.bindings)
        self.owner.side_effect=None
        self.waiting=[{"id":"existing"}]
        with self.assertRaises(HandoffError):
            self.queue.preflight(self.bindings)
        self.assertFalse(self.messages)

    def test_busy_or_rebound_role(self):
        self.result=[turn(status="inProgress")]
        with self.assertRaises(HandoffError):
            self.queue.preflight(self.bindings)
        self.result=[]
        self.queue.preflight(self.bindings)
        self.b.state().write_text(str(uuid.uuid4()))
        with self.assertRaises(MissingRecord):
            self.queue.ask(self.b.state(),"test",None,Mock())
        self.assertFalse(self.messages)

    def test_no_cross_project(self):
        self.s.rpc.side_effect=None
        self.s.rpc.return_value=dict(thread=dict(id=self.b.sid(),cwd=str(self.b.folder.parent),projectId="p"))
        with self.assertRaises(WrongProject):
            self.queue.preflight(self.bindings)
        self.assertFalse(self.messages)

    def test_stop_only_retracts_our_submission(self):
        self.queue.preflight(self.bindings)
        with patch.object(self.b.stopped,"wait",return_value=True),self.assertRaises(InterruptedError):
            self.queue.ask(self.b.state(),"test",None,Mock())
        self.s.rpc.assert_called_with("thread/queue/delete",threadId=self.b.sid(),queuedSubmissionId="ours")

    def test_timeout_never_requeues_or_interrupts(self):
        self.queue.preflight(self.bindings)
        with patch.object(self.queue,"recent",return_value=[]),patch.object(self.b.stopped,"wait",return_value=False), \
                patch("desktop_queue.time.monotonic",side_effect=[0,91]),self.assertRaises(HandoffError):
            self.queue.ask(self.b.state(),"test",None,Mock())
        self.assertEqual(len(self.messages),1)
        self.s.rpc.assert_called_with("thread/queue/delete",threadId=self.b.sid(),queuedSubmissionId="ours")

    def test_no_ambiguous_replies(self):
        self.assertIsNone(extract([turn("other")],"c","p"))
        self.assertIsNone(extract([turn(status="inProgress")],"c","p"))
        self.assertEqual(extract([turn("other"),turn()],"c","p"),"answer")
        mixed=turn()
        mixed["items"].append(turn("other")["items"][0])
        for record in [mixed,turn(text="changed"),turn(status="failed")]:
            with self.assertRaises(HandoffError):
                extract([record],"c","p")
