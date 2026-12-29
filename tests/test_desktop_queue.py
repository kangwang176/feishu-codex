"""No live messages or changes to any real desktop thread."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch
import tempfile
import threading
import uuid

from feishu_codex.bridge import Bridge
from feishu_codex.desktop_queue import DesktopQueue, extract, activity, owner_kind
from feishu_codex.live import HandoffError
from feishu_codex.server import Server,WriterBusy,WrongProject,MissingRecord
from feishu_codex.projects import code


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
        self.owner=self.enterContext(patch("feishu_codex.desktop_queue.desktop_owner",return_value=123))
        self.enterContext(patch.dict("os.environ",CODEX_HOME=str(root)))
        self.enterContext(patch("feishu_codex.bridge.ensure_project",return_value=root))
        self.enterContext(patch("feishu_codex.bridge.Server",return_value=s))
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

    def submit(self,text,allow=True,confirm=None):
        b=self.b
        def decide(mid,card):
            self.assertFalse(self.messages)
            self.assertIn("沿用桌面模型和权限",str(card))
            b.callback(b.uid,dict(ticket=b.pending["key"],choice="yes" if allow else "no"))
        b.send_card=Mock(side_effect=confirm or decide)
        def inline(target,args,daemon):
            return Mock(start=lambda:target(*args))
        with patch("feishu_codex.bridge.threading.Thread",side_effect=inline),patch.object(b.stopped,"wait",return_value=False):
            b.submit("mid",text)

    def test_plain_idle_confirms_once_and_keeps_selected_thread(self):
        b=self.b
        b.agents.current="review"
        question="how do you do?"
        self.submit(question)
        b.send_card.assert_called_once()
        card=str(b.send_card.call_args)
        for item in (b.projects.title,"独立复核",code("S",b.sid("review")),question,"允许一次"):
            self.assertIn(item,card)
        self.assertEqual([m["threadId"] for m in self.messages],[b.sid("review")])
        self.assertTrue(self.messages[0]["input"][0]["text"].endswith("\n"+question))
        self.assertTrue(b.flow.read()["desktop"])
        self.assertNotIn(question,str(b.flow.read()))
        self.s.ask.assert_not_called()
        self.s.reserve.assert_not_called()
        self.s.close.assert_called_once()
        calls=self.s.rpc.call_args_list
        before=calls[:next(i for i,c in enumerate(calls) if c.args[0]=="thread/queue/add")]
        self.assertEqual([c.kwargs["itemsView"] for c in before if c.args[0]=="thread/turns/list"],
                         ["notLoaded","notLoaded"])
        b.bot.reply.assert_called_once_with("mid","draft")

    def test_writer_acquired_by_desktop_during_direct_reservation(self):
        # Exercise the real retry loop. Switch before the first sleep or model turn.
        s=self.s
        s.reserved={}
        s.reserve.side_effect=Server.reserve.__get__(s)
        s.acquire.side_effect=Server.acquire.__get__(s)
        def race(method,**params):
            if method=="thread/resume":
                self.owner.return_value=123
                raise WriterBusy()
            return self.rpc(method,**params)
        s.rpc.side_effect=race
        self.owner.return_value=None
        self.b.offer_switch=Mock()
        self.submit("late writer")
        self.assertEqual([c.args[0] for c in s.rpc.call_args_list].count("thread/resume"),1)
        self.b.offer_switch.assert_not_called()
        self.b.send_card.assert_called_once()
        self.assertEqual([m["threadId"] for m in self.messages],[self.b.sid()])
        s.ask.assert_not_called()

    def test_free_or_unidentified_uses_direct_path(self):
        self.owner.return_value=None
        self.s.ask.return_value="direct"
        self.submit("plain")
        self.s.reserve.assert_called_once()
        self.s.ask.assert_called_once()
        self.b.send_card.assert_not_called()
        self.assertFalse(self.b.flow.read()["desktop"])
        self.assertFalse(self.messages)

    def test_unidentified_conflict_keeps_wait_and_cancel(self):
        self.owner.return_value=None
        self.b.offer_switch=Mock()
        def blocked(roles,progress,stop):
            progress("主会话","busy")
            progress("主会话","busy")
            raise WriterBusy("主会话")
        self.s.reserve.side_effect=blocked
        self.submit("hello")
        self.b.offer_switch.assert_called_once()
        self.b.send_card.assert_not_called()
        self.s.ask.assert_not_called()
        self.assertFalse(self.b.flow.read()["desktop"])
        self.assertFalse(self.messages)

    def test_plain_custom_member_keeps_original_duty_and_sid(self):
        b=self.b
        sid=str(uuid.uuid4())
        name="费用专员"
        key=str(uuid.uuid4())
        b.agents.current=name
        b.agents.members[name]=dict(file=key,id=sid,duty="计算报销")
        Path(str(b.prefix)+"-agent-"+key).write_text(sid)
        self.submit("核算这笔费用")
        self.assertEqual([m["threadId"] for m in self.messages],[sid])
        self.assertIn(name,str(b.send_card.call_args))
        self.assertIn("计算报销",self.messages[0]["input"][0]["text"])
        self.s.ask.assert_not_called()

    def test_first_use_does_not_probe_an_unbound_thread(self):
        self.b.state().unlink()
        self.s.ask.return_value="direct"
        self.submit("first")
        self.owner.assert_not_called()
        self.s.ask.assert_called_once()
        self.assertFalse(self.messages)

    def test_direct_team_and_web_do_not_auto_switch(self):
        self.s.reserve.side_effect=WriterBusy("主会话")
        self.submit("复核：检查")
        with self.assertRaises(WriterBusy):
            self.b.run_model("mid","web",{},web_role="main")
        self.owner.assert_not_called()
        self.b.send_card.assert_not_called()
        self.assertFalse(self.messages)

    def test_plain_declined_stopped_expired_or_failed_card_never_submits(self):
        b=self.b
        self.submit("declined",False)
        self.assertIn("未投递",b.bot.reply.call_args.args[1])
        def stop(mid,card):
            b.callback(b.uid,dict(ticket=b.pending["key"],choice="stop"))
        self.submit("cancel",confirm=stop)
        self.assertIn("未投递",b.bot.reply.call_args.args[1])
        def expire(mid,card):
            b.callback("other",dict(ticket=b.pending["key"],choice="yes"))
            b.pending["until"]=0
        self.submit("expired",confirm=expire)
        self.submit("failed",confirm=RuntimeError("send"))
        self.assertIsNone(b.pending)
        self.assertFalse(self.messages)
        self.s.ask.assert_not_called()
        self.s.reserve.assert_not_called()

    def test_busy_or_queued_no_card_no_reservation(self):
        for turns,queue in [([turn(status="inProgress")],[]),([],[{}])]:
            self.result,self.waiting=turns,queue
            self.submit("hello")
            self.b.send_card.assert_not_called()
            self.assertIn("未追加",self.b.bot.reply.call_args.args[1])
        self.s.reserve.assert_not_called()
        self.assertFalse(self.messages)

    def test_active_status_even_without_visible_turn(self):
        def active(method,**params):
            data=self.rpc(method,**params)
            if method=="thread/read":
                data["thread"]["status"]={"type":"active"}
            return data
        self.s.rpc.side_effect=active
        self.submit("hello")
        self.b.send_card.assert_not_called()
        self.assertIn("未追加",self.b.bot.reply.call_args.args[1])
        self.assertFalse(self.messages)

    def test_plain_owner_changed_before_card_or_on_approval(self):
        for sequence,count in [([123,456],0),([123,123,456],1)]:
            self.owner.side_effect=sequence
            self.submit("hello")
            self.assertEqual(self.b.send_card.call_count,count)
        self.assertFalse(self.messages)
        self.s.ask.assert_not_called()

    def test_recheck_after_approval(self):
        for change in ("queue","project","binding"):
            def approve(mid,card):
                if change=="queue":
                    self.waiting.append({})
                elif change=="project":
                    self.s.rpc.side_effect=lambda method,**params: dict(data=[]) if method=="project/list" else self.rpc(method,**params)
                else:
                    self.b.state().write_text(str(uuid.uuid4()))
                self.b.callback(self.b.uid,dict(ticket=self.b.pending["key"],choice="yes"))
            self.submit("hello",confirm=approve)
            self.b.send_card.assert_called_once()
            self.waiting.clear()
            self.s.rpc.side_effect=self.rpc
        self.assertFalse(self.messages)
        self.s.ask.assert_not_called()

    def test_plain_unsafe_card_text_rejected(self):
        for question in ("a"*1201,"a\u202eb","a\u202bb"):
            self.submit(question)
            self.b.send_card.assert_not_called()
        self.assertFalse(self.messages)
        self.s.ask.assert_not_called()

    def test_plain_lost_ack_no_retry_or_direct_fallback(self):
        def lost(method,**params):
            reply=self.rpc(method,**params)
            if method=="thread/queue/add":
                raise TimeoutError()
            return reply
        self.s.rpc.side_effect=lost
        self.submit("hello")
        self.assertEqual(len(self.messages),1)
        self.assertIn("未自动重发",self.b.bot.reply.call_args.args[1])
        self.s.ask.assert_not_called()

    def test_activity_no_writes_or_message_bodies(self):
        for turns,queue,expected in [([turn()],[],"idle"),([turn()],[{}],"queued"),
                                     ([turn(status="inProgress")],[{}],"running")]:
            self.result,self.waiting=turns,queue
            self.assertEqual(activity(self.s,self.b.sid(),{"p"}),(expected,bool(queue)))
        for call in self.s.rpc.call_args_list:
            self.assertIn(call.args[0],("thread/read","thread/queue/list","thread/turns/list"))
            if call.args[0]=="thread/turns/list":
                self.assertEqual(call.kwargs["itemsView"],"notLoaded")
        self.assertEqual(activity(self.s,self.b.sid(),{"other"}),("invalid",False))

    def test_owner_classification(self):
        for pids,expected in [(None,"unknown"),(set(),"free"),({5},"assistant"),({8,9},"external")]:
            with patch("feishu_codex.desktop_queue.writer_processes",return_value=pids):
                self.assertEqual(owner_kind(self.b.sid(),5),expected)

    def web(self,mode,role,targets):
        def inline(target,args,daemon):
            return Mock(start=lambda:target(*args))
        self.b.approval=Mock(side_effect=AssertionError("web cannot use Feishu approvals"))
        with patch("feishu_codex.bridge.threading.Thread",side_effect=inline),patch.object(self.b.stopped,"wait",return_value=False):
            self.b.submit_web(mode,role,"验算",transport="desktop",confirmed=True,targets=targets)
        self.b.approval.assert_not_called()
        self.b.bot.reply.assert_not_called()
        self.b.bot.check_reply_auth.assert_not_called()
        self.s.reserve.assert_not_called()
        self.assertTrue(self.b.flow.read()["desktop"])
        self.assertEqual(self.b.flow.read()["source"],"网页")
        self.assertEqual(self.b.agents.current,"main")

    def test_web_desktop_ask_preserves_selection(self):
        self.web("single","review",["review"])
        self.assertEqual([m["threadId"] for m in self.messages],[self.b.sid("review")])
        self.assertEqual(self.b.web_answer["text"],"draft")

    def test_web_desktop_pair(self):
        b=self.b
        sid=str(uuid.uuid4())
        b.agents.members["风控员"]=dict(file=str(uuid.uuid4()),id=sid,duty="核验")
        Path(str(b.prefix)+"-agent-"+b.agents.members["风控员"]["file"]).write_text(sid)
        self.web("pair","风控员",["风控员","review"])
        self.assertEqual([m["threadId"] for m in self.messages],[sid,b.sid("review"),sid])
        self.assertIn("复核通过",b.web_answer["text"])

    def test_web_desktop_team_busy_never_falls_back(self):
        self.waiting=[{}]
        self.web("team","",["main","review"])
        self.assertFalse(self.messages)
        self.assertIsNone(self.b.web_answer)
        self.assertEqual(self.b.flow.read()["states"]["server"],"fail")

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

    def test_desktop_review_shortcut_ignores_unloaded_custom_member(self):
        self.b.agents.members["专员"]=dict(duty="未加载")
        self.submit("桌面复核：验算",False)
        self.assertFalse(self.messages)
        self.submit("桌面复核：验算")
        self.assertEqual([m["threadId"] for m in self.messages],
                         [self.b.sid(),self.b.sid("review"),self.b.sid()])
        self.assertEqual(self.b.flow.read()["mode"],"双人复核")
        self.assertTrue(self.b.flow.read()["desktop"])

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
                patch("feishu_codex.desktop_queue.time.monotonic",side_effect=[0,91]),self.assertRaises(HandoffError):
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

    def test_persisted_input_precedes_desktop_final(self):
        self.queue.preflight(self.bindings)
        def snapshots(sid):
            if not self.messages:
                return []
            record=self.result[0]
            if reader.call_count<3:
                # A different app server only has the input, then commentary.
                return [dict(record,items=record["items"][:reader.call_count]),turn("unrelated")]
            return [record]
        with patch.object(self.queue,"recent",side_effect=snapshots) as reader, \
             patch.object(self.b.stopped,"wait",side_effect=[False,False,False,True]):
            result=self.queue.ask(self.b.state(),"test",None,Mock())
        self.assertEqual(result,"draft")
        self.assertEqual(len(self.messages),1)

    def test_completed_without_final_still_times_out(self):
        self.queue.preflight(self.bindings)
        original=self.rpc
        def rpc(method,**params):
            response=original(method,**params)
            if method=="thread/queue/add":
                self.result[0]["items"].pop()
            return response
        self.s.rpc.side_effect=rpc
        with patch.object(self.b.stopped,"wait",return_value=False), \
             patch("feishu_codex.desktop_queue.time.monotonic",side_effect=[0,91,1201]), \
             self.assertRaisesRegex(HandoffError,"超时"):
            self.queue.ask(self.b.state(),"test",None,Mock())
        self.assertEqual(len(self.messages),1)

    def test_duplicate_terminal_and_explicit_error_fail_closed(self):
        duplicate=turn()
        duplicate["items"].append(duplicate["items"][-1])
        for record in (duplicate,turn(answer=" "),dict(turn(),error={"message":"failed"}),
                       dict(turn(),status="interrupted",items=turn()["items"][:1])):
            with self.assertRaises(HandoffError):
                extract([record],"c","p")

    def test_cross_process_normalized_interrupted_is_not_a_final(self):
        pending=dict(turn(status="interrupted"),startedAt=2000,completedAt=None,
                     durationMs=None,error=None)
        self.assertIsNone(extract([pending],"c","p"))
        self.result=[pending]
        with patch("feishu_codex.desktop_queue.time.time",return_value=2010):
            self.assertEqual(activity(self.s,self.b.sid(),{"p"}),("running",False))
            with self.assertRaises(HandoffError):
                self.queue.preflight(self.bindings)
        with patch("feishu_codex.desktop_queue.time.time",return_value=4000):
            self.assertEqual(activity(self.s,self.b.sid(),{"p"}),("idle",False))
        for change in [dict(completedAt=2005),dict(durationMs=500),dict(error={"message":"abort"}),
                       dict(status="completed",completedAt=2005,items=pending["items"][:1])]:
            with self.assertRaises(HandoffError):
                extract([{**pending,**change}],"c","p")
        final=dict(pending,status="completed",completedAt=2016)
        self.assertEqual(extract([final],"c","p"),"answer")
