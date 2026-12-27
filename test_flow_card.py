import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from bridge import Bridge


def action(data, target):
    for row in data["elements"]:
        for btn in row.get("actions", []):
            value = btn["value"]
            if target in (value.get("target"),value.get("choice")):
                return value
    raise KeyError(target)


class DashboardTest(TestCase):
    def setUp(self):
        bot = SimpleNamespace(root=Path("build"),work=Path("demo"),app="demo",client=Mock())
        self.b = Bridge(bot, "demo")
        self.panel = self.b.topology
        self.sent = []
        self.b.send_card = lambda mid,data:self.sent.append(data)
        self.b.submit("msg","/topology")
        self.token = self.panel.token

    def begin(self, text="/team private"):
        self.b.flow.begin(text)
        self.b.run_id = str(self.b.flow.seq)

    def click(self, data, target):
        return self.b.callback("demo", action(data,target)).card.data

    def test_updates_only_on_change(self):
        patch = self.b.bot.client.im.v1.message.patch
        self.assertTrue(self.panel.update(self.token,"card-id"))
        patch.assert_not_called()
        self.begin()
        self.b.flow.step("server","测试准备")
        self.b.flow.step("main","生成回复")
        self.assertTrue(self.panel.update(self.token,"card-id"))
        req = patch.call_args.args[0]
        self.assertEqual(req.message_id,"card-id")
        data = json.loads(req.body.content)
        self.assertNotIn("private",req.body.content)
        self.assertTrue(data["config"]["update_multi"])
        self.assertEqual(action(data,"main")["target"],"main")
        self.panel.update(self.token,"card-id")
        patch.assert_called_once()
        self.b.flow.step("review","独立复核中")
        self.b.flow.step("main","收到复核")
        self.b.flow.step("review","检查修订稿")
        self.assertIn("主会话 → 独立复核",str(self.click(data,"links")))
        self.assertIn("检查修订稿",str(self.click(data,"review")))
        self.b.flow.finish("done","结束")
        self.panel.update(self.token,"card-id")
        self.assertEqual(patch.call_count,2)
        self.assertRaises(KeyError,action,self.panel.snapshot(),"stop")

    def test_owner_and_stale_buttons(self):
        self.begin()
        data = self.panel.snapshot()
        old = action(data,"stop")
        self.b.callback("other",old)
        self.assertFalse(self.b.stopped.is_set())
        self.b.flow.finish("done","ok")
        self.begin("普通问题")
        self.assertRaises(KeyError,action,self.panel.snapshot(),"review")
        self.b.callback("demo",old)
        self.assertFalse(self.b.stopped.is_set())
        old = action(self.panel.snapshot(),"stop")
        self.b.submit("next","/topology")
        self.assertFalse(self.panel.update(self.token,"card-id"))
        self.b.callback("demo",old)
        self.assertFalse(self.b.stopped.is_set())
        self.click(self.panel.snapshot(),"stop")
        self.assertTrue(self.b.stopped.is_set())

    def test_approval_needs_original_preview(self):
        self.begin("/card")
        previews=[]
        def send(mid, original):
            board=self.panel.snapshot()
            self.assertRaises(KeyError,action,board,"yes")
            if previews:
                self.assertIsInstance(self.panel.click(previews[0]),str)
            previews.append(action(board,"preview"))
            preview=self.click(board,"preview")
            self.assertEqual(preview["elements"][0],original["elements"][0])
            self.assertEqual(action(preview,"yes"),action(original,"yes"))
            self.b.callback("demo",action(preview,"no"))
            self.b.callback("demo",action(original,"yes"))
        self.b.send_card=send
        self.assertFalse(self.b.approval("msg"))
        self.assertFalse(self.b.approval("msg",proposal="示例方案"))
        self.assertRaises(KeyError,action,self.panel.snapshot(),"preview")
        self.assertNotIn("示例方案",str(self.b.flow.read()))

    def test_expiry_and_patch_failure(self):
        self.begin()
        self.b.bot.client.im.v1.message.patch.return_value.success.return_value=False
        self.assertFalse(self.panel.update(self.token,"card-id"))
        self.assertIn("双会话",str(self.click(self.sent[0],"refresh")))
        self.panel.until=0
        self.assertFalse(self.panel.update(self.token,"card-id"))
        self.assertIsInstance(self.panel.click(action(self.sent[0],"refresh")),str)
