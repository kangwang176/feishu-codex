"""Offline checks. No real Feishu messages, Codex sessions or credentials."""
import tempfile
import uuid
import queue
import threading
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from feishu_codex.bridge import Bridge
from feishu_codex import live
from feishu_codex.receipts import Receipts, SCOPE


class LiveTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.b = Bridge(Mock(root=self.root, work=self.root, app="test"), "owner")
        self.sid = str(uuid.uuid4())
        self.b.state().write_text(self.sid)
        self.b.send_card = Mock()
        self.create = self.b.bot.client.im.v1.message_reaction.create
        project = patch("feishu_codex.bridge.ensure_project", return_value=self.root)
        project.start()
        self.addCleanup(project.stop)

    def submit(self, text):
        # Run each dispatched action synchronously, preserving the real command router.
        def inline(target, args, daemon):
            return Mock(start=lambda: target(*args))
        with patch("feishu_codex.bridge.threading.Thread", side_effect=inline):
            self.b.submit("mid", text)

    def test_only_loaded_ids_and_only_current_owner_bindings(self):
        call = Mock(side_effect=[{"codexHome": str(self.root)}, None,
                                {"data": ["other"], "nextCursor": "next"},
                                {"data": [self.sid]}])
        loaded = live.loaded_roles(call, self.root, {"main": self.sid, "review": "missing"})
        self.assertEqual(loaded, {"main"})
        self.assertEqual([c.args[0] for c in call.call_args_list],
                         ["initialize", "initialized", "thread/loaded/list", "thread/loaded/list"])
        self.assertEqual(call.call_args.kwargs["cursor"], "next")
        self.assertNotIn(self.sid, str(call.call_args_list))

    def test_unverified_home_cannot_list_ids(self):
        for info in ({}, {"codexHome": str(self.root/"different")}):
            call = Mock(return_value=info)
            with self.assertRaises(live.DifferentHome):
                live.loaded_roles(call, self.root, {"main": self.sid})
            call.assert_called_once()

    def test_live_during_task_never_acquires_writer_or_shows_ids(self):
        self.b.run_id = "keep"
        self.b.engine = Mock()
        self.b.state("review").write_text(str(uuid.uuid4()))
        with patch("feishu_codex.live.probe", return_value={"main"}):
            self.submit("／live")
        card = str(self.b.send_card.call_args.args[1])
        self.assertIn("主会话 · 已加载", card)
        self.assertIn("独立复核 · 未加载", card)
        self.assertNotIn(self.sid, card)
        self.assertNotIn(str(self.root), card)
        self.assertEqual(self.b.run_id, "keep")
        self.b.engine.assert_not_called()
        self.create.assert_not_called()

    def test_unavailable_falls_back_to_advisory_status(self):
        with patch("feishu_codex.live.probe", side_effect=ConnectionError("private")), \
             patch("feishu_codex.bridge.writer_status", return_value="未见占用"):
            self.submit("共享状态")
        card = str(self.b.send_card.call_args.args[1])
        self.assertIn("未能连接", card)
        self.assertIn("主会话 · 未见占用", card)
        self.assertIn("独立复核 · 尚未初始化", card)
        self.assertNotIn("private", card)
        self.assertFalse(self.b.probe_lock.locked())
        self.assertIsNone(self.b.flow.read())

    def test_failed_proxy_closed_without_stopping_daemon(self):
        with patch("feishu_codex.live.subprocess.Popen") as popen:
            proc = popen.return_value.__enter__.return_value
            proc.stdout.read1.return_value = b""
            proc.poll.return_value = None
            with self.assertRaises(ConnectionError):
                live.probe("codex", self.root, {})
            self.assertEqual(popen.call_args.args[0], ["codex", "app-server", "proxy"])
            proc.kill.assert_called_once()

    def test_receipt_only_for_accepted_model_work(self):
        self.b.execute = Mock()
        self.submit("问题")
        self.submit("第二条")
        self.submit("/help")
        self.submit("/card typo")
        self.b.execute.assert_called_once()
        self.create.assert_called_once()
        request = self.create.call_args.args[0]
        self.assertEqual(request.message_id, "mid")
        self.assertEqual(request.request_body.reaction_type.emoji_type, "THINKING")

    def test_handoff_is_one_shot_and_never_falls_back(self):
        self.b.engine = Mock()
        with patch("feishu_codex.live.LiveServer") as factory:
            server = factory.return_value
            server.handoff.side_effect = ConnectionError("private")
            self.submit("/live ask question")
            self.assertEqual(server.handoff.call_args.args[:2], (self.sid, self.b.state()))
            self.assertTrue(server.handoff.call_args.args[2].endswith("question"))
            self.assertIn("未自动重发", self.b.bot.reply.call_args.args[1])
            self.assertNotIn("private", self.b.bot.reply.call_args.args[1])
            server.close.assert_called_once()
            self.assertFalse(self.b.run_id)
            self.assertIsNone(self.b.server)
            self.submit("/live ask")
            factory.assert_called_once()
        self.b.engine.assert_not_called()

    def test_shared_rejects_unbound_without_creating_thread(self):
        self.b.state().unlink()
        with patch("feishu_codex.live.LiveServer") as factory:
            self.submit("/live ask hello")
            factory.assert_not_called()
        self.assertFalse(self.b.state().exists())

    def test_stop_before_handoff_never_writes(self):
        server = live.LiveServer.__new__(live.LiveServer)
        server.rpc = Mock()
        self.b.stopped.set()
        with self.assertRaises(InterruptedError):
            server.handoff(self.sid, self.b.state(), "test", self.b.stopped, Mock())
        server.rpc.assert_not_called()

    def test_preflight_rejects_busy_unloaded_wrong_project_and_elevated_access(self):
        server = live.LiveServer.__new__(live.LiveServer)
        server.folder = self.root
        server.info = {"codexHome": str(self.root)}
        info = dict(id=self.sid, projectId="p", cwd=str(self.root), status={"type": "idle"})
        projects = {"data": [{"id": "p", "roots": [{"path": str(self.root)}]}]}
        safe = dict(thread=info, cwd=str(self.root), runtimeWorkspaceRoots=[str(self.root)],
                    sandbox={"type": "readOnly", "networkAccess": False},
                    approvalPolicy="on-request", approvalsReviewer="user")
        read = {"thread": info}
        busy = {"thread": dict(info, status={"type": "active"})}
        with patch.dict("os.environ", CODEX_HOME=str(self.root)):
            for replies in ([busy], [{"thread": dict(info, status={"type": "notLoaded"})}],
                            [read, {"data": []}], [read, projects, dict(safe, approvalPolicy="never")],
                            [read, projects, dict(safe, sandbox={"type": "dangerFullAccess"})],
                            [read, projects, dict(safe, approvalsReviewer="auto_review")],
                            [read, projects, safe, busy]):
                server.rpc = Mock(side_effect=replies)
                with self.assertRaises((live.HandoffError, live.WrongProject)):
                    server.handoff(self.sid, self.b.state(), "q", self.b.stopped, Mock())
                self.assertTrue(all(c.args[0] in ("thread/read", "project/list", "thread/resume")
                                    for c in server.rpc.call_args_list))

    def test_shared_team_preflights_every_thread_and_never_replays(self):
        self.b.state("review").write_text(str(uuid.uuid4()))
        self.b.engine=Mock()
        with patch("feishu_codex.live.LiveServer") as factory:
            server=factory.return_value
            server.reserve_loaded.side_effect=live.HandoffError("未加载")
            self.submit("/live team example")
            self.assertEqual(len(server.reserve_loaded.call_args.args[0]),2)
            server.handoff.assert_not_called()
            server.close.assert_called_once()
            self.assertIn("未加载",self.b.bot.reply.call_args.args[1])
            self.b.engine.assert_not_called()

    def test_shared_pair_uses_original_author_and_schema(self):
        b=self.b
        b.state("review").write_text(str(uuid.uuid4()))
        sid=str(uuid.uuid4())
        b.agents.members["风控员"]=dict(file=str(uuid.uuid4()),id=sid,duty="核验")
        Path(str(b.prefix)+"-agent-"+b.agents.members["风控员"]["file"]).write_text(sid)
        with patch("feishu_codex.live.LiveServer") as factory:
            s=factory.return_value
            s.reserved={b.state("风控员"):sid,b.state("review"):b.sid("review")}
            s.handoff.side_effect=["899",'{"kind":"pass","text":"正确"}','{"kind":"ack","text":"收到"}']
            self.submit("/live pair 风控员 验算")
            self.assertEqual([c.args[0] for c in s.handoff.call_args_list],[sid,b.sid("review"),sid])
            self.assertIsNotNone(s.handoff.call_args_list[1].args[-1])
            self.assertIn("风控员 · 复核通过",b.bot.reply.call_args.args[1])
            self.assertEqual(b.flow.read()["route"],["in","server","风控员","review","out"])

    def test_shared_ignores_external_approvals_and_answers(self):
        server = live.LiveServer.__new__(live.LiveServer)
        server.active = None
        server.write = Mock()
        server.events = queue.Queue()
        def event(method, tid="our-turn", rid=None, **params):
            msg = dict(method=method, params=dict(threadId=self.sid, turnId=tid, **params))
            if rid:
                msg["id"] = rid
            server.events.put(msg)
        event("turn/started", turn={"id":"our-turn"})
        event("item/started", item={"type":"userMessage","clientId":"our-client"})
        event("item/commandExecution/requestApproval", "external", "external-request")
        event("item/completed", "external", item={"type":"agentMessage","text":"private"})
        event("item/fileChange/requestApproval", rid="our-request")
        event("item/completed", item={"type":"agentMessage","text":"answer"})
        event("turn/completed", turn={"id":"our-turn","status":"completed"})
        server.events.put(None)
        self.assertEqual(server.collect(self.sid, "our-turn", "our-client", threading.Event(), Mock()), "answer")
        server.write.assert_called_once_with({"id":"our-request","result":{"decision":"decline"}})

    def test_steered_turn_has_no_stop_or_approval_authority(self):
        server = live.LiveServer.__new__(live.LiveServer)
        server.active = None
        server.write = Mock()
        server.interrupt = Mock()
        server.events = queue.Queue()
        server.events.put(dict(method="turn/started", params=dict(threadId=self.sid,turn={"id":"t"})))
        server.events.put(dict(method="item/started", params=dict(threadId=self.sid,turnId="t",
                               item={"type":"userMessage","clientId":"other"})))
        server.events.put(None)
        with self.assertRaises(live.HandoffError):
            server.collect(self.sid, "t", "our-client", self.b.stopped, Mock())
        self.assertIsNone(server.active)
        server.interrupt.assert_not_called()
        server.write.assert_not_called()

    def test_reaction_failure_never_adds_placeholder_or_retries_task(self):
        self.b.run_model = Mock(return_value="结果")
        self.create.side_effect = TimeoutError()
        self.submit("/team! 任务")
        self.b.run_model.assert_called_once()
        self.create.assert_called_once()
        self.b.bot.reply.assert_called_once_with("mid", "结果")
        self.assertIn("请求超时",self.b.receipts.describe())

    def test_receipt_diagnostics_redact_sdk_data_and_check_tenant_scope(self):
        self.create.return_value=Mock(code=99991672,msg="private message")
        self.create.return_value.success.return_value=False
        self.b.acknowledge("private message id")
        stored=self.b.receipts.path.read_text()
        self.assertNotIn("private",stored)
        self.assertIn("99991672",Receipts(self.b.receipts.path).describe())
        query=self.b.bot.client.application.v6.scope.list
        query.return_value.success.return_value=True
        record=Mock(scope_name=SCOPE,scope_type="user",grant_status=1)
        query.return_value.data.scopes=[record]
        self.submit("/receipt")
        card=str(self.b.send_card.call_args)
        self.assertIn(SCOPE,card)
        self.assertIn("99991672",card)
        self.assertNotIn("private",card)
        record.scope_type="tenant"
        self.submit("回执诊断")
        self.assertIn("已获表情回复权限",str(self.b.send_card.call_args))
        self.create.assert_called_once()
        self.assertIsNone(self.b.flow.read())

    def test_unknown_permission_and_reaction_errors_hide_raw_values(self):
        self.create.side_effect=RuntimeError("private")
        self.b.acknowledge("mid")
        query=self.b.bot.client.application.v6.scope.list
        query.side_effect=TimeoutError("private")
        self.submit("/receipt")
        self.assertIn("暂时无法查询",str(self.b.send_card.call_args))
        self.assertNotIn("private",str(self.b.send_card.call_args))
        self.assertNotIn("private",self.b.receipts.path.read_text())
        log=Receipts(self.b.receipts.path)
        log.record(3,"rejected","private")
        log.record(2,"ok")
        self.assertIn("飞书拒绝",log.describe())
        self.assertNotIn("private",log.path.read_text())

    def test_card_enters_drill_without_model_or_receipt(self):
        self.b.run_model = Mock()
        def respond(mid, card):
            ticket = card["elements"][-1]["actions"][0]["value"]["ticket"]
            self.b.callback("stranger", {"ticket": ticket, "choice": "yes"})
            self.assertFalse(self.b.pending["event"].is_set())
            self.b.callback("owner", {"ticket": ticket, "choice": choice})
            self.b.callback("owner", {"ticket": ticket, "choice": "yes"})
        self.b.send_card.side_effect = respond
        for choice, expected in (("no", "演练结束"), ("yes", "演练通过")):
            self.submit("/card")
            self.assertIn(expected, self.b.bot.reply.call_args.args[1])
            self.assertIsNone(self.b.pending)
        self.b.bot.notify.assert_called_with("busy")
        self.assertEqual(self.b.send_card.call_count, 2)
        self.assertEqual(self.b.flow.read()["route"], ["in", "gate", "out"])
        self.b.run_model.assert_not_called()
        self.create.assert_not_called()
