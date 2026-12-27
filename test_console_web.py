"""Loopback protocol and scheduler tests, using synthetic roles only."""
import json
import tempfile
import threading
import uuid
from http.client import HTTPConnection
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock,patch

from bridge import Bridge
from console_web import Console,FILES,WebServer
from server import Server


class ConsoleTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name).resolve()
        self.bot=Mock(root=root,work=root,app="test")
        self.b=self.bot.bridge=Bridge(self.bot,"fake-user")
        self.b.state().write_text(str(uuid.uuid4()))
        self.b.state("review").write_text(str(uuid.uuid4()))
        self.panel=Console(self.bot,lambda:True,Mock())
        self.panel.monitor.snapshot=Mock(return_value={})
        self.http=WebServer(self.panel)
        self.addCleanup(self.http.close)

    def request(self,path,data=None,**headers):
        c=HTTPConnection(self.http.host,timeout=4)
        try:
            values={"Origin":"http://"+self.http.host,"Content-Type":"application/json",
                    "Authorization":self.http.auth.decode()}
            values.update(headers)
            c.request("GET" if data is None else "POST",path,
                      None if data is None else json.dumps(data),values)
            r=c.getresponse()
            self.assertEqual(r.getheader("Cache-Control"),"no-store")
            self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))
            return r.status,r.read()
        finally:
            c.close()

    def test_only_assets_public(self):
        for path in FILES:
            code,body=self.request(path)
            self.assertEqual(code,200)
            self.assertNotIn(self.http.token.encode(),body)
        for path in ["/api/state","/../desktop.py","/web/ui.js"]:
            self.assertEqual(self.request(path)[0],404)
        code,raw=self.request("/api/state",{})
        self.assertEqual(code,200)
        self.assertEqual(len(json.loads(raw)["roles"]),2)
        for secret in [self.b.uid,self.b.sid(),self.http.token]:
            self.assertNotIn(secret.encode(),raw)

    def test_refuse_cross_origin_and_missing_auth(self):
        for kwargs in [{"Authorization":""},{"Origin":"null"},{"Origin":"https://external.invalid"},
                       {"Host":"example.invalid"},{"Content-Type":"text/plain"}]:
            self.assertEqual(self.request("/api/native",{},**kwargs)[0],403)
        self.panel.show_native.assert_not_called()
        self.assertEqual(self.request("/api/native",{})[0],200)
        self.panel.show_native.assert_called_once()

    def test_tray_opt_in_and_idle_exit(self):
        self.panel.set_icon=Mock()
        self.panel.request_exit=Mock()
        self.assertFalse(self.panel.snapshot(self.b)["tray"])
        for enabled in (True,False):
            self.assertEqual(self.request("/api/tray",{"enable":enabled})[0],200)
            self.panel.set_icon.assert_called_with(enabled)
            self.assertEqual(self.panel.snapshot(self.b)["tray"],enabled)
        self.b.run_id="active"
        self.assertEqual(self.request("/api/exit",{"confirmed":True})[0],409)
        self.b.run_id=""
        self.assertEqual(self.request("/api/exit",{})[0],409)
        self.panel.request_exit.assert_not_called()
        self.assertEqual(self.request("/api/exit",{"confirmed":True})[0],200)
        self.panel.request_exit.assert_called_once()
        self.assertTrue(self.b.managing)

    def test_split_activity_owner_and_missing_snapshot(self):
        self.panel.monitor.snapshot.return_value={self.b.sid():("idle",False)}
        with patch("console_web.owner_kind",side_effect=["desktop","external"]):
            main,review=self.panel.snapshot(self.b)["roles"]
        self.assertEqual((main["ownerLabel"],main["status"]),("桌面已加载","空闲"))
        self.assertEqual((review["ownerLabel"],review["status"]),("其他程序占用","检查中"))

    def test_refuse_unconfirmed_or_changed_desktop_targets(self):
        for confirmed,targets in ((False,["main"]),(True,["review"]),("yes",["main"])):
            code,_=self.request("/api/submit",dict(mode="single",role="main",text="hi",
                    transport="desktop",confirmed=confirmed,targets=targets))
            self.assertEqual(code,409)
        self.assertFalse(self.b.run_id)

    def test_web_prompt_cannot_switch_or_trigger_feishu(self):
        b=self.b
        s=Mock()
        b.engine=lambda:s
        b.server=s
        s.ask.return_value="result"
        with patch("bridge.threading.Thread",side_effect=lambda target,args,daemon:Mock(start=lambda:target(*args))):
            n=b.submit_web("single","review","/team! do something")
        self.assertEqual(s.ask.call_args.args[1],b.state("review"))
        self.assertFalse(s.ask.call_args.args[2]({}))
        self.assertEqual(b.agents.current,"main")
        self.assertEqual(b.web_answer,dict(number=n,text="result"))
        self.assertEqual(b.flow.read()["source"],"网页")
        self.bot.reply.assert_not_called()
        self.bot.check_reply_auth.assert_not_called()
        s.close.assert_called_once()

    def test_feishu_busy_and_stale_stop(self):
        self.b.run_id="not-public"
        self.b.flow.begin("x")
        self.assertEqual(self.request("/api/submit",dict(mode="team",role="",text="test"))[0],409)
        self.assertEqual(self.request("/api/stop",dict(number=0))[0],409)
        self.assertFalse(self.b.stopped.is_set())
        self.assertEqual(self.request("/api/stop",dict(number=1))[0],200)
        self.assertTrue(self.b.stopped.is_set())

    def test_web_inflight_blocks_feishu(self):
        b=self.b
        started,release=threading.Event(),threading.Event()
        def worker(*args):
            started.set()
            release.wait(3)
            return "OK"
        b.run_model=worker
        try:
            b.submit_web("team","","test")
            self.assertTrue(started.wait(2))
            b.submit("mid","new task")
            self.assertIn("未排队",self.bot.reply.call_args.args[1])
        finally:
            release.set()

    def test_unknown_role_missing_binding_and_empty_prompt(self):
        self.b.state("review").unlink()
        for mode,key,text in [("single","../","hi"),("team","","hi"),("single","main"," "),
                              ("pair","review","hi"),("run","main","hi")]:
            self.assertEqual(self.request("/api/submit",dict(mode=mode,role=key,text=text))[0],409)
        self.assertFalse(self.b.run_id)

    def test_recent_turns_stay_in_order(self):
        s=Server.__new__(Server)
        def turn(t):
            return dict(items=[dict(type="agentMessage",text=t)])
        s.rpc=Mock(return_value=dict(data=[turn("B"),turn("A")]))
        self.assertEqual(s.history("x",limit=40),[("Codex","A"),("Codex","B")])
        self.assertEqual(s.rpc.call_args.kwargs["sortDirection"],"desc")
        s.rpc.side_effect=[dict(data=[turn("A")],nextCursor="2"),dict(data=[turn("B")])]
        self.assertEqual(s.history("x"),[("Codex","A"),("Codex","B")])
