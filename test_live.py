"""Offline checks. No real Feishu messages, Codex sessions or credentials."""
import tempfile
import uuid
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from bridge import Bridge
import live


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
        project = patch("bridge.ensure_project", return_value=self.root)
        project.start()
        self.addCleanup(project.stop)

    def submit(self, text):
        # Run each dispatched action synchronously, preserving the real command router.
        def inline(target, args, daemon):
            return Mock(start=lambda: target(*args))
        with patch("bridge.threading.Thread", side_effect=inline):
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
        with patch("live.probe", return_value={"main"}):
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
        with patch("live.probe", side_effect=ConnectionError("private")), \
             patch("bridge.writer_status", return_value="未见占用"):
            self.submit("共享状态")
        card = str(self.b.send_card.call_args.args[1])
        self.assertIn("未能连接", card)
        self.assertIn("主会话 · 未见占用", card)
        self.assertIn("独立复核 · 尚未初始化", card)
        self.assertNotIn("private", card)
        self.assertFalse(self.b.probe_lock.locked())
        self.assertIsNone(self.b.flow.read())

    def test_failed_proxy_closed_without_stopping_daemon(self):
        with patch("live.subprocess.Popen") as popen:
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

    def test_reaction_failure_never_adds_placeholder_or_retries_task(self):
        self.b.run_model = Mock(return_value="结果")
        self.create.side_effect = TimeoutError()
        self.submit("/team! 任务")
        self.b.run_model.assert_called_once()
        self.create.assert_called_once()
        self.b.bot.reply.assert_called_once_with("mid", "结果")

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
