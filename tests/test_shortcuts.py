"""Exercise Feishu onboarding through the real scheduler with a synthetic model."""
import re
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from feishu_codex.bridge import Bridge
from feishu_codex.shortcuts import EXAMPLE, TEMPLATES, WELCOME, expand


class ShortcutTests(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bot = Mock(root=folder, work=folder, app="test")
        self.b = Bridge(self.bot, "owner")
        self.b.acknowledge = Mock()
        self.b.send_card = Mock()
        self.b.engine = Mock()
        self.server = self.b.engine.return_value
        self.enterContext(patch("feishu_codex.bridge.threading.Thread",
                                side_effect=lambda target,args,daemon: Mock(start=lambda: target(*args))))

    def send(self, text):
        self.bot.reply.reset_mock()
        self.b.submit("m", text)
        return self.bot.reply.call_args.args[1] if self.bot.reply.called else ""

    def test_guidance_is_free_even_when_busy(self):
        self.b.run_id = "busy"
        for query in ("帮助","菜单","模板","工作流","复核","协作：","方案对比: ","桌面复核","全部指令"):
            self.assertTrue(self.send(query), query)
        for query in ("团队","进度","交接"):
            self.send(query)
            self.assertTrue(self.b.send_card.called)
            self.b.send_card.reset_mock()
        self.assertIn("未排队", self.send(EXAMPLE))
        self.b.engine.assert_not_called()
        self.b.acknowledge.assert_not_called()
        self.assertIsNone(self.b.flow.read())
        self.assertEqual(self.b.run_id, "busy")

    def test_explicit_shortcuts_only(self):
        for text in ("复核这张表","协作 有几种模式？","通知：明天开会","他说复核：123","不要停止任务"):
            self.assertEqual(expand(text), (text, None))
        self.assertEqual(expand("协作 :  第一行\n第二行"), ("/team 第一行\n第二行",None))
        self.assertEqual(expand("复核：/stop"), ("/duo /stop",None))
        self.assertEqual(expand("桌面协作：验算"), ("/desktop team 验算",None))
        self.assertEqual(expand("停止任务"), ("/stop",None))

    def test_template_uses_only_supplied_material(self):
        menu = self.send("模板")
        for name, (rule, example) in TEMPLATES.items():
            self.assertIn(name+"："+example, menu)
            command, reply = expand(name+"：实际数据\n第二行")
            self.assertIsNone(reply)
            self.assertTrue(command.startswith("/duo "+rule))
            self.assertTrue(command.endswith("实际数据\n第二行"))
            self.assertNotIn(example, command)

    def test_quickstart_messages_match_bot_and_console(self):
        root = Path(__file__).resolve().parents[1]
        readme = (root / "README.md").read_text(encoding="utf8")
        self.assertIn(EXAMPLE, (root / "web/index.html").read_text(encoding="utf8"))
        lines = re.findall(r"```text\n([^\n]+)\n```", readme)
        for message in [EXAMPLE]+[k+"："+v[1] for k,v in TEMPLATES.items()]:
            self.assertIn(message, lines)
            self.assertTrue(expand(message)[0].startswith("/duo "))
        self.assertTrue(any(expand(m)[0].startswith("/team ") for m in lines))

    def test_first_review_and_revision(self):
        self.assertIn(EXAMPLE, WELCOME)
        self.assertIn(EXAMPLE, self.send("帮助"))
        self.server.ask.side_effect = ["9盒", '{"kind":"revise","text":"少1份"}',
                                       '{"kind":"revision","text":"10盒，560元"}',
                                       '{"kind":"pass","text":"核对无误"}','{"kind":"ack","text":"收到"}']
        result = self.send(EXAMPLE)
        self.assertIn("修订后复核通过",result)
        self.assertIn("10盒，560元",result)
        self.assertEqual(self.server.ask.call_count,5)
        self.assertEqual(len(self.b.flow.read()["cards"]),4)
        self.b.acknowledge.assert_called_once()

    def test_duo_never_loads_extra_members_or_changes_private_chat(self):
        self.b.agents.members["专员"] = {"duty":"额外成员，没有可用会话"}
        self.b.agents.current = "专员"
        self.assertIn("3 人",self.send("帮助"))
        self.server.ask.side_effect = ["830", '{"kind":"pass","text":"逐晚检查"}',
                                       '{"kind":"ack","text":"收到"}']
        result = self.send("报销核算：两晚520和380，每晚限450元")
        self.assertIn("复核通过", result)
        self.assertEqual(self.b.agents.current,"专员")
        self.assertEqual(self.b.flow.read()["route"], ["in","server","main","review","out"])
        self.assertEqual(self.b.flow.read()["mode"],"双人复核")
        calls = self.server.ask.call_args_list
        self.assertEqual([c.args[1] for c in calls],[self.b.state(),self.b.state("review"),self.b.state()])
        for c in calls:
            self.assertFalse(c.args[2]({"command":"should be rejected"}))
        self.b.send_card.assert_not_called()

    def test_team_keeps_extra_members(self):
        self.b.agents.members["专员"] = {"duty":"整理材料"}
        self.b.execute = Mock()
        self.send("协作：比较两套方案")
        self.assertEqual(self.b.execute.call_args.args[1],"/team 比较两套方案")
        self.assertEqual(self.b.flow.read()["route"],["in","server","main","专员","review","out"])
