"""Lifecycle tests use local fixtures only. Never start Codex or send messages."""
import tempfile
import threading
import time
import uuid
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from feishu_codex.bridge import Bridge
from feishu_codex.server import MissingRecord, Server, WriterBusy, WrongProject


class SessionTests(TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root=Path(folder.name).resolve()
        self.bridge=b=Bridge(Mock(root=root,work=root,app="test"),"user")
        self.server=s=Server.__new__(Server)
        s.folder=root
        s.project_id="project"
        s.reserved={}
        s.active=None
        s.proc=Mock(pid=123)
        s.proc.poll.return_value=None
        s.close=Mock()
        s.turn=Mock(return_value="answer")
        b.server=s
        b.engine=lambda:s
        b.send_card=Mock()
        b.run_id="task1"
        self.main,self.review=b.state(),b.state("review")
        for state in (self.main,self.review):
            state.write_text(str(uuid.uuid4()))
        s.rpc=Mock(side_effect=self.resume)

    def resume(self,method,**params):
        self.assertEqual(method,"thread/resume")
        self.assertTrue(params["excludeTurns"])
        return {"thread":{"id":params["threadId"],"cwd":str(self.server.folder),"projectId":"project"}}

    def execute(self,text):
        self.bridge.flow.begin(text,self.bridge.agents.members,self.bridge.agents.current)
        self.bridge.execute("mid",text)
        self.server.close.assert_called_once()
        self.assertIsNone(self.bridge.server)
        self.assertFalse(self.bridge.run_id)
        return self.bridge.flow.read()

    def test_pair_reserves_only_named_author_and_reviewer(self):
        b=self.bridge
        sid=str(uuid.uuid4())
        b.agents.members["风控员"]=dict(file=str(uuid.uuid4()),id=sid,duty="核验")
        Path(str(b.prefix)+"-agent-"+b.agents.members["风控员"]["file"]).write_text(sid)
        self.server.turn.side_effect=["1591",'{"kind":"pass","text":"正确"}','{"kind":"ack","text":"收到"}']
        row=self.execute("/pair 风控员 验算")
        self.assertEqual(row["route"],["in","server","风控员","review","out"])
        self.assertEqual([c.args[0] for c in self.server.turn.call_args_list],
                         [sid,self.review.read_text(),sid])
        self.assertFalse(self.server.turn.call_args_list[0].args[2]({}))
        self.assertIn("风控员 · 复核通过",b.bot.reply.call_args.args[1])
        self.assertEqual(b.agents.current,"main")

    def test_pair_rejects_unknown_or_self_review(self):
        for text in ("/pair", "/pair 独立复核 判断", "/pair 未登记 判断"):
            self.bridge.submit("mid",text)
            self.assertIn("用法",self.bridge.bot.reply.call_args.args[1])
        self.server.turn.assert_not_called()

    def test_partial_reservation_releases_before_wait_and_retries_blocker_first(self):
        s=self.server
        main,review=self.main.read_text(),self.review.read_text()
        def ok(sid):
            return self.resume("thread/resume",threadId=sid,excludeTurns=True)
        s.rpc.side_effect=[ok(main),WriterBusy(),{"status":"unsubscribed"},ok(review),ok(main)]
        def wait(delay):
            self.assertFalse(s.reserved)
            self.assertEqual(s.rpc.call_args.args[0],"thread/unsubscribe")
            self.assertEqual(s.rpc.call_args.kwargs["threadId"],main)
            s.turn.assert_not_called()
            return False
        with patch.object(self.bridge.stopped,"wait",side_effect=wait):
            s.reserve([("主会话",self.main),("独立复核",self.review)],Mock(),self.bridge.stopped)
        self.assertEqual([c.kwargs["threadId"] for c in s.rpc.call_args_list],
                         [main,review,main,review,main])
        self.assertEqual(s.reserved,{self.main:main,self.review:review})

    def test_partial_unsubscribe_failure_aborts_before_generation(self):
        s=self.server
        s.rpc.side_effect=[self.resume("thread/resume",threadId=self.main.read_text(),excludeTurns=True),
                           WriterBusy(),{"status":"notSubscribed"}]
        self.assertEqual(self.execute("/team demo")["states"]["server"],"fail")
        s.turn.assert_not_called()

    def test_late_role_busy_no_early_turns(self):
        s=self.server
        s.rpc.side_effect=[self.resume("thread/resume",threadId=self.main.read_text(),excludeTurns=True),WriterBusy()]
        with patch("feishu_codex.server.WRITER_WAIT",0):
            row=self.execute("/team demo")
        self.assertEqual(row["states"]["server"],"fail")
        self.assertEqual(row["states"]["main"],"skip")
        self.assertIn("独立复核仍被占用",row["events"][-1][2])
        s.turn.assert_not_called()
        self.assertEqual(s.rpc.call_count,2)

    def wait_buttons(self,team=False):
        b=self.bridge
        sent=threading.Event()
        b.send_card.side_effect=lambda *_:sent.set()
        with patch("feishu_codex.bridge.writer_status",return_value="未见占用"):
            b.offer_switch("m","主会话","等待中",team,time.monotonic()+120)
        self.assertTrue(sent.wait(2))
        data=b.send_card.call_args.args[1]
        self.assertNotIn(self.review.read_text(),str(data))
        return [button["value"] for row in data["elements"][1:] for button in row["actions"]]

    def test_writer_conflict_notifies_once_switch_cancels_without_forwarding(self):
        b=self.bridge
        self.server.rpc.side_effect=WriterBusy()
        sent=threading.Event()
        b.send_card.side_effect=lambda *_:sent.set()
        attempts=[]
        def wait(delay):
            attempts.append(delay)
            self.assertTrue(sent.wait(2))
            if len(attempts)==1:
                return False
            self.assertEqual(len(attempts),2)
            data=b.send_card.call_args.args[1]
            action=data["elements"][1]["actions"][0]["value"]
            b.callback("stranger",action)
            self.assertFalse(b.stopped.is_set())
            b.callback(b.uid,action)
            self.assertTrue(b.stopped.is_set())
            return True
        with patch("feishu_codex.bridge.writer_status",return_value="未见占用"),patch.object(b.stopped,"wait",side_effect=wait):
            row=self.execute("private question")
        b.send_card.assert_called_once()
        self.assertNotIn("private question",str(b.send_card.call_args))
        self.assertEqual(row["states"]["server"],"stop")
        self.server.turn.assert_not_called()
        self.assertEqual(Bridge(b.bot,b.uid).agents.current,"review")
        self.assertIn("重新发送",b.bot.reply.call_args.args[1])
        self.assertIsNone(b.wait_choice)

    def test_switch_rechecks_target_binding_lock_and_task(self):
        b=self.bridge
        switch,cancel=self.wait_buttons()
        with patch("feishu_codex.bridge.writer_status",return_value="其他进程占用"):
            b.callback(b.uid,switch)
        self.assertFalse(b.stopped.is_set())
        self.review.write_text(str(uuid.uuid4()))
        with patch("feishu_codex.bridge.writer_status",return_value="未见占用"):
            b.callback(b.uid,switch)
        self.assertEqual(b.agents.current,"main")
        self.assertFalse(b.stopped.is_set())
        b.run_id="another-task"
        b.callback(b.uid,cancel)
        self.assertFalse(b.stopped.is_set())
        b.run_id="task1"
        with patch("feishu_codex.bridge.time.monotonic",return_value=b.wait_choice[2]+1):
            b.callback(b.uid,cancel)
        self.assertFalse(b.stopped.is_set())

    def test_team_wait_cannot_switch_or_authorize(self):
        b=self.bridge
        cancel,=self.wait_buttons(team=True)
        self.assertEqual(cancel["choice"],"cancel_wait")
        for choice in ("yes","switch.0"):
            b.callback(b.uid,dict(cancel,choice=choice))
        self.assertEqual(b.agents.current,"main")
        self.assertFalse(b.stopped.is_set())
        b.callback(b.uid,cancel)
        self.assertTrue(b.stopped.is_set())
        self.assertIsNone(b.pending)

    def test_late_wait_click_after_recovery_cannot_stop_task(self):
        b=self.bridge
        sent=threading.Event()
        b.send_card.side_effect=lambda *_:sent.set()
        self.server.rpc.side_effect=[WriterBusy(),self.resume("thread/resume",threadId=b.sid(),excludeTurns=True)]
        def respond(*args):
            self.assertTrue(sent.wait(2))
            action=b.send_card.call_args.args[1]["elements"][1]["actions"][0]["value"]
            b.callback(b.uid,action)
            self.assertFalse(b.stopped.is_set())
            self.assertEqual(b.agents.current,"main")
            return "ok"
        self.server.turn.side_effect=respond
        with patch("feishu_codex.bridge.writer_status",return_value="未见占用"),patch.object(b.stopped,"wait",return_value=False):
            self.assertEqual(self.execute("demo")["states"]["out"],"done")

    def test_stop_during_reservation(self):
        b=self.bridge
        self.server.rpc.side_effect=WriterBusy()
        def stop(delay):
            snapshot=b.topology.snapshot()
            self.assertIn("主会话 · 会话被占用",str(snapshot))
            self.assertEqual(snapshot["header"]["template"],"orange")
            return b.stop()
        with patch.object(b.stopped,"wait",side_effect=stop):
            row=self.execute("/team! demo")
        self.assertEqual(row["states"]["server"],"stop")
        self.server.turn.assert_not_called()

    def test_single_role_recovers_and_reuses_same_binding(self):
        self.bridge.agents.current="review"
        sid=self.review.read_text()
        s=self.server
        s.rpc.side_effect=[WriterBusy(),self.resume("thread/resume",threadId=sid,excludeTurns=True)]
        with patch.object(self.bridge.stopped,"wait",return_value=False):
            row=self.execute("demo")
        self.assertEqual(row["states"]["out"],"done")
        self.assertEqual([c.kwargs["threadId"] for c in s.rpc.call_args_list],[sid,sid])
        self.assertEqual(s.turn.call_args.args[0],sid)
        self.assertEqual(self.review.read_text(),sid)

    def test_team_reuses_reserved_roles_across_handoffs(self):
        self.server.turn.side_effect=["draft",'{"kind":"pass","text":"ok"}','{"kind":"ack","text":"ok"}']
        row=self.execute("/team question")
        self.assertEqual(row["states"]["out"],"done")
        self.assertEqual(self.server.rpc.call_count,2)
        self.assertEqual([c.args[0] for c in self.server.turn.call_args_list],
                         [self.main.read_text(),self.review.read_text(),self.main.read_text()])

    def test_missing_record_does_not_recreate(self):
        self.review.unlink()
        self.review.with_name(self.review.name+".bound").touch()
        row=self.execute("/team demo")
        self.assertIn("找不到固定会话",row["events"][-1][2])
        self.server.turn.assert_not_called()
        self.assertFalse(self.review.exists())

    def test_reservation_rejects_other_project(self):
        self.server.rpc.side_effect=None
        self.server.rpc.return_value={"thread":{"id":self.main.read_text(),"projectId":"other"}}
        with self.assertRaises(WrongProject):
            self.server.reserve([("主会话",self.main)],Mock(),threading.Event())
        self.server.rpc.assert_called_once()

    def test_changed_binding_fails_closed(self):
        self.server.reserve([("主会话",self.main)],Mock(),threading.Event())
        self.main.write_text(str(uuid.uuid4()))
        with self.assertRaises(MissingRecord):
            self.server.ask("demo",self.main)
        self.server.turn.assert_not_called()

    def test_session_report_never_resumes(self):
        b=self.bridge
        b.send_card=Mock()
        with patch("feishu_codex.bridge.writer_status",side_effect=["其他进程占用","未见占用"]):
            b.submit("msg","会话状态")
        data=str(b.send_card.call_args.args[1])
        self.assertIn("主会话 · 其他进程占用",data)
        self.assertNotIn(self.main.read_text(),data)
        self.server.rpc.assert_not_called()
        self.assertIsNone(b.flow.read())

    def test_reader_is_independent_of_active_writer(self):
        b=self.bridge
        with patch("feishu_codex.bridge.ensure_project",return_value=b.folder),patch("feishu_codex.bridge.Server") as reader:
            with b.lookup() as instance:
                self.assertIsNot(instance,self.server)
            reader.return_value.close.assert_called_once()
        self.server.close.assert_not_called()
