import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from feishu_codex.mission import graph_key, render_png
from feishu_codex.bridge import Bridge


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
        upload_mock = patch("feishu_codex.flow_card.upload",return_value="img_test")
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

    def test_idle_roster_refreshes_without_creating_tasks(self):
        self.b.agents.members={"研究员":{"duty":"私有职责"},"风控员":{}}
        self.panel.update(self.token,"id")
        key=self.upload.call_args.args[1]
        self.assertEqual(list(dict(key[1])),["main","研究员","风控员","review"])
        self.assertNotIn("私有职责",repr(key))
        nodes=self.click(self.panel.snapshot(),"nodes")
        self.assertIn("研究员  ·  待命",str(self.click(nodes,"研究员")))
        self.assertIsNone(self.b.flow.read())
        del self.b.agents.members["研究员"]
        self.panel.update(self.token,"id")
        self.assertNotIn("研究员",repr(self.upload.call_args.args[1]))
        self.assertNotIn("研究员",str(self.panel.snapshot()))

    def test_reopen_after_single_task_shows_full_roster(self):
        self.b.agents.members={"研究员":{}}
        self.begin("普通问题")
        self.panel.open("during")
        self.assertEqual(self.upload.call_args.args[1][0],"单会话")
        self.b.flow.finish("done","ok")
        self.assertIn("已完成",str(self.panel.snapshot()))
        self.panel.open("after")
        self.assertEqual(self.upload.call_args.args[1],graph_key(None,["研究员"]))
        self.assertIn("等待任务",str(self.panel.snapshot()))
        self.assertIsNotNone(self.b.flow.read()["end"])

    def test_mobile_overview(self):
        from io import BytesIO
        from PIL import Image
        from feishu_codex.flow_card import render
        for members in ([],["研究员","风控员"],["甲","乙","丙","八个汉字测试名称"]):
            self.b.flow.begin("/team demo",members)
            self.b.flow.step("main","主会话工作")
            row=self.b.flow.read()
            row["cards"]=[("10:00","主会话 → 研究员","测试交接")]
            with Image.open(BytesIO(render_png(graph_key(row)))) as img:
                self.assertGreater(img.width/img.height,4)
            data=render(row,"token",image_key="image")
            self.assertEqual(len(data["elements"]),3)
            self.assertEqual(data["elements"][-1]["layout"],"trisection")
            self.assertNotIn("测试交接",str(data))
            self.assertIn("测试交接",str(render(row,"token","links")))
            self.b.flow.finish("fail","保留错误提示")
            self.assertIn("保留错误提示",str(self.panel.snapshot()))

    def test_guide_and_pin(self):
        self.b.bot.reply=Mock()
        self.b.run_id="busy"
        for command in ("帮助","使用说明","/help"):
            self.b.submit("mid",command)
            self.assertIn("/team ",self.b.bot.reply.call_args.args[1])
        im=self.b.bot.client.im.v1
        im.pin.create.assert_not_called()
        im.message.reply.return_value.data.message_id="guide"
        im.pin.create.return_value.success.return_value=True
        for _ in range(2):
            self.b.submit("mid","置顶说明")
            self.assertEqual(im.pin.create.call_args.args[0].request_body.message_id,"guide")
        im.message.reply.assert_called_once()
        self.assertEqual(im.message.reply.call_args.args[0].request_body.msg_type,"text")
        im.pin.create.side_effect=TimeoutError()
        self.b.submit("mid","置顶说明")
        self.assertIn("手动",self.b.bot.reply.call_args.args[1])
        self.assertEqual(self.b.run_id,"busy")
