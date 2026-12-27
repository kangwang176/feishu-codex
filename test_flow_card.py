import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from mission import graph_key, render_png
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
        upload_mock = patch("flow_card.upload",return_value="img_test")
        self.upload = upload_mock.start()
        self.addCleanup(upload_mock.stop)
        self.panel.open("msg")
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
        self.assertEqual(data["elements"][0]["img_key"],"img_test")
        self.assertEqual(data["elements"][0]["tag"],"img")
        self.assertEqual(action(self.click(data,"nodes"),"main")["target"],"main")
        self.click(data,"refresh")
        self.panel.update(self.token,"card-id")
        patch.assert_called_once()
        self.b.flow.step("review","独立复核中")
        self.b.flow.step("main","收到复核")
        self.b.flow.step("review","检查修订稿")
        self.assertIn("主会话 → 独立复核",str(self.click(data,"links")))
        self.assertIn("检查修订稿",str(self.click(self.click(data,"nodes"),"review")))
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
        self.assertRaises(KeyError,action,self.click(self.panel.snapshot(),"nodes"),"review")
        self.b.callback("demo",old)
        self.assertFalse(self.b.stopped.is_set())
        old = action(self.panel.snapshot(),"stop")
        self.panel.open("next")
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

    def test_graph_excludes_text_and_caches_uploads(self):
        self.begin()
        self.panel.update(self.token,"id")
        self.assertEqual(self.upload.call_count,2)
        key = graph_key(self.b.flow.read())
        self.b.flow.step("in","收到私聊")
        self.panel.update(self.token,"id")
        self.assertEqual(self.upload.call_count,2)
        self.assertEqual(key,graph_key(self.b.flow.read()))
        self.assertNotIn("private",repr(key))
        self.assertNotIn("收到私聊",repr(key))
        self.assertTrue(render_png(key).startswith(b"\x89PNG"))

    def test_permission_failure_recover_on_refresh(self):
        self.begin()
        self.upload.side_effect=RuntimeError(99991672)
        self.assertTrue(self.panel.update(self.token,"id"))
        data=self.panel.snapshot()
        self.assertIn("im:resource",str(data))
        self.assertNotIn("img_test",str(data))
        self.upload.side_effect=None
        self.click(data,"refresh")
        self.panel.update(self.token,"id")
        self.assertEqual(self.panel.snapshot()["elements"][0]["tag"],"img")

    def test_no_stale_image_during_upload(self):
        self.begin()
        def race(client,key):
            self.b.flow.step("main","准备")
            return "obsolete"
        self.upload.side_effect=race
        self.panel.update(self.token,"id")
        self.assertNotIn("obsolete",str(self.panel.snapshot()))
        self.upload.side_effect=None
        self.panel.update(self.token,"id")
        self.assertIn("img_test",str(self.panel.snapshot()))

    def test_submit_topology_is_not_a_model_task(self):
        with patch.object(self.panel,"open") as launch:
            self.b.submit("m","/topology")
            launch.assert_called_once_with("m",background=True)
        self.assertIsNone(self.b.flow.read())
