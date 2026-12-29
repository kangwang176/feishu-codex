"""Loopback protocol and scheduler tests, using synthetic roles only."""
import json
from html.parser import HTMLParser
import tempfile
import threading
import uuid
from http.client import HTTPConnection
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock,patch

from feishu_codex.bridge import Bridge
from feishu_codex.console_web import Console,FILES,WebServer
from feishu_codex.server import Server


class ConsoleTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name).resolve()
        self.bot=Mock(root=root,work=root,app="test")
        self.b=self.bot.bridge=Bridge(self.bot,"fake-user")
        self.b.state().write_text(str(uuid.uuid4()))
        self.b.state("review").write_text(str(uuid.uuid4()))
        self.panel=Console(self.bot,lambda:True)
        self.panel.monitor.snapshot=Mock(return_value={})
        self.http=WebServer(self.panel,port=0)
        access=self.http.access
        self.token=access.public("/api/access/request","",{"name":"test"})["token"]
        access.decide(next(iter(access.pending.values()))["id"],True)
        self.addCleanup(self.http.close)

    def request(self,path,data=None,**headers):
        c=HTTPConnection(self.http.host,timeout=4)
        try:
            values={"Origin":"http://"+self.http.host,"Content-Type":"application/json",
                    "Authorization":"Bearer "+self.token}
            values.update(headers)
            c.request("GET" if data is None else "POST",path,
                      None if data is None else json.dumps(data),values)
            r=c.getresponse()
            self.assertEqual(r.getheader("Cache-Control"),"no-store")
            self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))
            return r.status,r.read()
        finally:
            c.close()

    def test_feishu_project_and_composer_hints_have_unique_ids(self):
        ids={}
        class Elements(HTMLParser):
            def handle_starttag(parser,tag,attrs):
                key=dict(attrs).get("id")
                if key:
                    self.assertNotIn(key,ids)
                    ids[key]=tag
        Elements().feed(self.request("/")[1].decode())
        self.assertEqual(ids["feishuScope"],"article")
        self.assertEqual(ids["scope"],"small")

    def test_only_assets_public(self):
        for path in FILES:
            code,body=self.request(path)
            self.assertEqual(code,200)
            self.assertNotIn(self.token.encode(),body)
        for path in ["/api/state","/../desktop.py","/feishu_codex/desktop.py","/web/ui.js"]:
            self.assertEqual(self.request(path)[0],404)
        code,raw=self.request("/api/state",{})
        self.assertEqual(code,200)
        self.assertEqual(len(json.loads(raw)["roles"]),2)
        for secret in [self.b.uid,self.b.sid(),self.token]:
            self.assertNotIn(secret.encode(),raw)

    def test_refuse_cross_origin_and_missing_auth(self):
        self.panel.set_icon=Mock()
        for kwargs in [{"Authorization":""},{"Origin":"null"},{"Origin":"https://external.invalid"},
                       {"Host":"example.invalid"},{"Content-Type":"text/plain"}]:
            self.assertEqual(self.request("/api/tray",{"enable":True},**kwargs)[0],403)
        self.panel.set_icon.assert_not_called()
        self.assertEqual(self.request("/api/tray",{"enable":True})[0],200)
        self.panel.set_icon.assert_called_once()

    def test_project_picker_requires_authorized_browser_current_selection_and_confirmation(self):
        state=json.loads(self.request("/api/state",{})[1])
        data=dict(projectToken=state["projectToken"],key="default",confirmed=True)
        for path in ("/api/projects","/api/select-project"):
            self.assertEqual(self.request(path,data,Authorization="")[0],403)
            self.assertEqual(self.request(path,dict(data,projectToken="stale"))[0],409)
        self.assertEqual(self.request("/api/select-project",dict(data,confirmed=False))[0],409)
        self.assertFalse(self.b.projects.file.exists())
        self.assertEqual(self.request("/api/select-project",data)[0],200)
        self.assertTrue(json.loads(self.request("/api/state",{})[1])["projectChosen"])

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

    def test_public_access_is_limited_and_revocation_immediate(self):
        headers={"Authorization":""}
        code,raw=self.request("/api/access/status",{},**headers)
        self.assertEqual((code,json.loads(raw)),(200,{"authorized":False,"code":None}))
        self.assertEqual(self.request("/api/state",{},**headers)[0],403)
        code,raw=self.request("/api/access/request",{"name":"browser"},**headers)
        self.assertEqual(code,200)
        pending=json.loads(raw)
        headers["Authorization"]="Bearer "+pending["token"]
        state=json.loads(self.request("/api/state",{})[1])
        req=state["requests"][0]
        self.assertEqual(req["code"],pending["code"])
        self.assertNotIn(pending["token"],str(state))
        data={"allow":True,"id":req["id"]}
        self.assertEqual(self.request("/api/access/decide",data,**headers)[0],403)
        self.assertEqual(self.request("/api/access/decide",data)[0],200)
        self.assertEqual(self.request("/api/state",{},**headers)[0],200)
        self.assertEqual(self.request("/api/access/revoke",data)[0],200)
        self.assertEqual(self.request("/api/state",{},**headers)[0],403)

    def test_exclusive_binding_and_no_token_in_url(self):
        with self.assertRaises(OSError):
            WebServer(self.panel,port=self.http.server_port)
        with patch("feishu_codex.console_web.os.startfile") as launch:
            self.http.open()
            launch.assert_called_once_with("http://"+self.http.host+"/")

    def test_restart_when_idle_only_and_failure_rolls_back(self):
        self.panel.request_exit=Mock(side_effect=OSError())
        self.b.run_id="running"
        self.assertEqual(self.request("/api/restart",{"confirmed":True})[0],409)
        self.panel.request_exit.assert_not_called()
        self.b.run_id=""
        self.assertEqual(self.request("/api/restart",{"confirmed":True})[0],503)
        self.assertFalse(self.b.managing)
        self.panel.request_exit.side_effect=None
        self.assertEqual(self.request("/api/restart",{"confirmed":True})[0],200)
        self.panel.request_exit.assert_called_with("restart")

    def test_robot_changes_require_current_backend_and_authorization(self):
        self.panel.runtime=Mock()
        self.panel.runtime.profile.exists.return_value=True
        self.panel.request_exit=Mock()
        data=dict(instance=self.panel.instance,confirmed=True,note="研发")
        for action in ("/api/unbind","/api/robot-note"):
            self.assertEqual(self.request(action,data,Authorization="")[0],403)
            self.assertEqual(self.request(action,dict(data,instance="previous"))[0],409)
        self.assertFalse(self.b.note_path.exists())
        self.assertEqual(self.request("/api/unbind",dict(data,confirmed=False))[0],409)
        self.b.run_id="active"
        self.assertEqual(self.request("/api/unbind",data)[0],409)
        self.panel.request_exit.assert_not_called()
        self.b.run_id=""
        self.assertEqual(self.request("/api/unbind",data)[0],200)
        self.panel.request_exit.assert_called_once_with("unbind")

    def test_split_activity_owner_and_missing_snapshot(self):
        self.panel.monitor.snapshot.return_value={self.b.sid():("idle",False)}
        with patch("feishu_codex.console_web.owner_kind",side_effect=["desktop","external"]):
            main,review=self.panel.snapshot(self.b)["roles"]
        self.assertEqual((main["ownerLabel"],main["status"]),("桌面已加载","空闲"))
        self.assertEqual((review["ownerLabel"],review["status"]),("其他程序占用","检查中"))

    def test_handoff_after_original_run_only(self):
        b=self.b
        with patch("feishu_codex.console_web.os.startfile") as open_thread:
            for changed in (True,False):
                request=self.panel.handoff=("main",b.sid(),"old")
                b.run_id="new" if changed else ""
                self.panel.deliver(b,request)
                self.assertIsNone(self.panel.handoff)
                if changed:
                    open_thread.assert_not_called()
            open_thread.assert_called_once_with("codex://threads/"+b.sid())

    def test_refuse_unconfirmed_or_changed_desktop_targets(self):
        for confirmed,targets in ((False,["main"]),(True,["review"]),("yes",["main"])):
            code,_=self.request("/api/submit",dict(mode="single",role="main",text="hi",projectToken=self.b.project_token,
                    transport="desktop",confirmed=confirmed,targets=targets))
            self.assertEqual(code,409)
        self.assertFalse(self.b.run_id)

    def test_web_prompt_cannot_switch_or_trigger_feishu(self):
        b=self.b
        s=Mock()
        b.engine=lambda:s
        b.server=s
        s.ask.return_value="result"
        with patch("feishu_codex.bridge.threading.Thread",side_effect=lambda target,args,daemon:Mock(start=lambda:target(*args))):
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
        self.assertEqual(self.request("/api/submit",dict(mode="team",role="",text="test",projectToken=self.b.project_token))[0],409)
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
            self.assertEqual(self.request("/api/submit",dict(mode=mode,role=key,text=text,projectToken=self.b.project_token))[0],409)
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
