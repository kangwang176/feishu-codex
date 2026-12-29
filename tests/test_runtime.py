"""Offline tests. Every credential, registration and profile is synthetic."""
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch

from feishu_codex.assistant_runtime import Runtime
from feishu_codex.browser_access import Access,digest
from feishu_codex.desktop import relaunch
from lark_oapi.scene import registration


class AccessTests(TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.access=Access(self.root)

    def request(self):
        grant=self.access.public("/api/access/request","",{"name":"侧边浏览器"})
        key=digest("Bearer "+grant["token"])
        return key,self.access.pending[key]["id"]

    def test_authorize_persist_revoke(self):
        a=self.access
        key,request=self.request()
        self.assertFalse(a.authorized(key))
        a.decide(request,True)
        self.assertTrue(Access(self.root).authorized(key))
        self.assertNotIn(key.encode(),a.file.read_bytes())
        other,req=self.request()
        self.assertEqual(len(a.view(key)["requests"]),1)
        a.decide(req,True,key)
        self.assertEqual(len(a.view(other)["devices"]),2)
        a.revoke(key,req)
        self.assertFalse(Access(self.root).authorized(other))
        a.revoke(key,request)
        self.assertFalse(Access(self.root).authorized(key))
        self.assertFalse(Access(self.root).devices)

    def test_reject_expire_and_stale_windows_confirmation(self):
        a=self.access
        key,req=self.request()
        entry=a.pending[key]
        a.decide(req,False)
        a.confirm=lambda *_:True
        a.ask(entry)
        self.assertFalse(a.authorized(key))
        key,req=self.request()
        a.pending[key]["until"]=0
        with self.assertRaises(ValueError):
            a.decide(req,True)
        self.assertNotIn(key,a.pending)

    def test_windows_approval_and_failed_save(self):
        a=self.access
        key,req=self.request()
        a.confirm=lambda name,code:name=="侧边浏览器" and code==a.pending[key]["code"]
        with patch("feishu_codex.browser_access.vault.transform",side_effect=OSError()):
            a.ask(a.pending[key])
        self.assertFalse(a.authorized(key))
        a.ask(a.pending[key])
        self.assertTrue(a.authorized(key))

    def test_request_bounds(self):
        for _ in range(8):
            self.request()
        with self.assertRaises(ValueError):
            self.request()


class SetupTests(TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.rt=Runtime(SimpleNamespace(root=Path(temp.name),bridge=None))

    def test_profile_protected(self):
        self.rt.profile.touch()
        for f in [lambda:self.rt.start("cli_1","fake"),lambda:self.rt.register(False),self.rt.pin]:
            with self.assertRaises(ValueError):
                f()
        self.rt.restore()
        self.assertIn("无法读取",self.rt.status)

    def test_qr_flow_with_sdk_offline(self):
        rt=self.rt
        rt.scan=threading.Event()
        def register(display,**kw):
            self.assertTrue(kw["create_only"])
            self.assertNotIn("im:resource",kw["addons"]["scopes"]["tenant"])
            registration._encode_addons(kw["addons"])
            display({"url":"https://example.invalid"})
            self.assertTrue(rt.snapshot()["qr"].startswith("data:image/png"))
            return {"client_id":"cli_example","client_secret":"dummy"}
        with patch.object(registration,"register_app",side_effect=register),patch.object(rt,"start") as start:
            rt.enroll(rt.scan,False)
            start.assert_called_once_with("cli_example","dummy")
        self.assertFalse(rt.image)
        self.assertNotIn("dummy",str(rt.snapshot()))

    def test_cancel_ignores_late_result(self):
        rt=self.rt
        rt.scan=threading.Event()
        def late(display,**kw):
            rt.cancel()
            display({"url":"https://example.invalid"})
            return {"client_id":"cli_late","client_secret":"dummy"}
        with patch.object(registration,"register_app",side_effect=late),patch.object(rt,"start") as start:
            rt.enroll(rt.scan,True)
            start.assert_not_called()
        self.assertFalse(rt.image)

    def test_log_allowlist_and_pin(self):
        rt=self.rt
        rt.notify("unexpected private message")
        for _ in range(110):
            rt.notify("online")
        rt.bot.pin="offline-only"
        self.assertNotIn(rt.bot.pin,str(rt.snapshot()))
        self.assertEqual(rt.pin()["pin"],rt.bot.pin)
        self.assertEqual(len(rt.log),100)
        rt.notify("offline")
        self.assertFalse(rt.online)
        with self.assertRaises(ValueError):
            rt.pin()

    def test_restart_fresh_environment(self):
        with patch("feishu_codex.desktop.subprocess.Popen") as spawn:
            relaunch()
        self.assertEqual(spawn.call_args.args[0][1:], ["-m", "feishu_codex.desktop", "--background", "--restart-wait"])
        self.assertEqual(spawn.call_args.kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"],"1")

    def test_packaged_restart_uses_executable_directly(self):
        with patch("sys.frozen", True, create=True), patch("feishu_codex.desktop.subprocess.Popen") as spawn:
            relaunch()
        self.assertEqual(spawn.call_args.args[0][1:], ["--background", "--restart-wait"])

    def test_trial_restart_keeps_separate_profile(self):
        with patch("sys.argv",["FeishuCodex.exe","--trial"]),patch("sys.frozen",True,create=True), \
                patch("feishu_codex.desktop.subprocess.Popen") as spawn:
            relaunch()
            self.assertIn("--trial",spawn.call_args.args[0])

    def test_first_pair_welcome_help_and_restore_offline(self):
        from feishu_codex import bot, vault
        root=self.rt.bot.root
        jobs=Mock()
        jobs.get.side_effect=[("guest","m1","wrong"),("user","m2","test-pin"),
                              ("guest","m3","帮助"),("user","m4","帮助"),StopIteration]
        def bind(uid):
            vault.save(self.rt.profile,"cli_test","synthetic-secret",uid)
        with patch.multiple(bot,root=root,work=root,app="cli_test",pin="test-pin",jobs=jobs,
                            bridge=None,notify=Mock(),reply=Mock(),create=True):
            with self.assertRaises(StopIteration):
                bot.worker(bind=bind)
            self.assertEqual([call.args[0] for call in bot.reply.call_args_list],["m2","m4"])
            self.assertIn("配对成功",bot.reply.call_args_list[0].args[1])
            self.assertIn("当前项目",bot.reply.call_args_list[1].args[1])
        restored=Runtime(self.rt.bot)
        with patch.object(restored,"start") as start:
            restored.restore()
            start.assert_called_once_with("cli_test","synthetic-secret","user")
        self.assertFalse(restored.snapshot()["setup"])
        self.assertNotIn("synthetic-secret",str(restored.snapshot()))

    def test_trial_does_not_restore_default_binding_or_modify_login_startup(self):
        from feishu_codex import desktop
        from feishu_codex.console_web import Console
        root=self.rt.bot.root
        self.rt.profile.write_bytes(b"existing")
        with patch.object(desktop,"DEFAULT_ROOT",root),patch.object(desktop.bot,"root",root), \
                patch.object(desktop.bot,"notify"),patch.object(desktop.bot,"prepare_project"), \
                patch.object(desktop,"acquire",return_value=True),patch.object(desktop,"serve") as serve, \
                patch("sys.executable","FeishuCodex-Trial.exe"),patch("sys.argv",["FeishuCodex-Trial.exe"]):
            desktop.main()
            runtime=serve.call_args.args[0]
            self.assertEqual(runtime.profile,root/"trial"/"binding.dpapi")
            self.assertTrue(runtime.snapshot()["setup"])
            self.assertEqual(self.rt.profile.read_bytes(),b"existing")
        panel=Console(Mock(root=root,bridge=Mock()),lambda:False,trial=True)
        with patch("feishu_codex.console_web.startup") as startup:
            self.assertTrue(panel.snapshot(None)["trial"])
            with self.assertRaises(ValueError):
                panel.handle("/api/startup",dict(enable=True))
            startup.assert_not_called()
