"""Exercise the picker across the Feishu router and the local console without a real account."""
import json
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, patch

from feishu_codex import bot
from feishu_codex.bridge import Bridge
from feishu_codex.console_web import Console
from feishu_codex.projects import code
from feishu_codex.server import Server, WrongProject
from feishu_codex.shortcuts import WELCOME


class WorkspaceTests(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.default=self.root/"Codex"/"feishu-codex"
        self.default.mkdir(parents=True)
        self.external=self.root/"external"
        self.external.mkdir()
        self.rows=[dict(id="other",name="ssh tz09",roots=[dict(path=str(self.external))])]
        self.bot=Mock(root=self.root,work=self.default,app="app")
        self.b=self.bot.bridge=Bridge(self.bot,"owner")
        self.panel=Console(self.bot,lambda:False)
        self.panel.monitor.snapshot=Mock(return_value={})
        self.enterContext(patch("feishu_codex.bridge.ensure_project",return_value=self.default))
        self.enterContext(patch("feishu_codex.bridge.Server",side_effect=self.server))
        self.enterContext(patch("feishu_codex.bridge.threading.Thread",
                          side_effect=lambda target,args,daemon:Mock(start=lambda:target(*args))))
        self.b.acknowledge=Mock()

    def server(self,exe,folder):
        s=Server.__new__(Server)
        s.folder=folder
        s.close=Mock()
        s.project_id=None
        s.rpc=self.rpc
        return s

    def rpc(self,method,**kw):
        if method=="project/list":
            return dict(data=self.rows)
        self.assertEqual(method,"project/create")
        row=dict(id=str(uuid.uuid4()),name=kw["name"],roots=kw["roots"])
        self.rows.append(row)
        return dict(project=row)

    def send(self,text):
        self.bot.reply.reset_mock()
        self.b.submit("mid",text)
        self.b.acknowledge.assert_not_called()
        return self.bot.reply.call_args.args[1]

    def web(self,key,**kwargs):
        return self.panel.handle("/api/select-project",dict(projectToken=self.b.project_token,
                                 confirmed=True,key=key,**kwargs))["text"]

    def test_first_and_existing_pairing(self):
        self.assertIn("选择项目",WELCOME)
        self.assertIn("选择项目",self.send("帮助"))
        self.b.suggestion="办公助手"
        self.assertIn("新建项目：办公助手",self.send("选择项目"))
        self.assertIn("新建项目",self.send("新建项目："))
        self.assertFalse(self.b.projects.file.exists())
        self.assertIn("ssh tz09",self.send("项目列表"))
        self.assertIn("尚未绑定",self.send("使用项目：ssh tz09"))
        self.assertEqual(self.b.folder,self.default)
        self.assertIn("feishu-codex",self.send("默认项目"))
        self.assertTrue(self.panel.snapshot(self.b)["projectChosen"])

    def test_role_model_and_file_isolation_after_restart(self):
        b=self.b
        base=b.state()
        old=str(uuid.uuid4())
        base.write_text(old)
        b.agents.save({},"review")
        b.models.path.write_text('{"main":{"model":"old","effort":"high"}}')
        (self.default/"keep").write_text("untouched")
        self.assertIn("已选择",self.send("新建项目：feishu-trial"))
        self.assertEqual(b.folder,self.default.parent/"feishu-trial")
        self.assertEqual(list(b.folder.iterdir()),[])
        self.assertEqual(b.agents.current,"main")
        self.assertFalse(b.models.snapshot())
        self.assertFalse(b.sid())
        new=str(uuid.uuid4())
        b.state().write_text(new)
        self.assertEqual(b.engine().project_id,b.projects.dedicated)
        b.release_engine()
        b.web_answer=dict(number=1,text="previous")
        b.flow.begin("previous")
        self.web("default")
        self.assertEqual((b.state(),b.sid(),b.agents.current),(base,old,"review"))
        self.assertEqual(b.models.snapshot()["main"]["model"],"old")
        self.assertIsNone(b.web_answer)
        self.assertIsNone(b.flow.read())
        self.assertIn("feishu-trial（专用）",self.send("项目列表"))
        self.web(code("P",self.rows[-1]["id"]))
        other=Bridge(self.bot,"owner")
        self.assertEqual((other.folder,other.sid()),(b.folder,new))
        self.assertEqual((self.default/"keep").read_text(),"untouched")
        self.assertEqual(Bridge(self.bot,"guest").folder,self.default)
        self.assertFalse(Bridge(self.bot,"guest").sid())

    def test_web_chooser_keeps_desktop_explicit(self):
        self.web("create",name="办公 助手")
        state=self.panel.snapshot(self.b)
        self.assertEqual(state["project"],"办公 助手")
        items=self.panel.handle("/api/projects",state)["items"]
        self.assertEqual([p["dedicated"] for p in items],[False,True])
        self.assertIn("/sessions",self.web(items[0]["token"]))
        self.assertFalse(self.b.projects.roles)
        self.assertIn("ssh tz09",self.panel.snapshot(self.b)["feishuProject"])
        self.assertEqual(self.b.folder.name,"办公 助手")
        self.assertIn("绑定",self.send("一条问题"))
        self.assertIn("已选择",self.send("使用项目：办公 助手"))
        self.assertFalse(self.b.projects.active)

    def test_refuse_old_tab_unconfirmed_request_and_in_flight_task(self):
        stale=self.b.project_token
        self.b.run_id="busy"
        self.assertIn("请等",self.send("新建项目：busy"))
        with self.assertRaises(ValueError):
            self.web("create",name="busy")
        self.b.run_id=""
        with self.assertRaises(ValueError):
            self.panel.handle("/api/select-project",dict(key="create",name="busy",projectToken=stale))
        self.assertFalse((self.default.parent/"busy").exists())
        self.web("create",name="new")
        for path in ("history","submit","thread","select-project","project"):
            with self.assertRaisesRegex(ValueError,"项目已变化"):
                self.panel.handle("/api/"+path,dict(projectToken=stale,role="main",mode="single",
                                                     text="no",key="default",confirmed=True))

    def test_no_existing_directory_takeover_or_unsafe_names(self):
        (self.default.parent/"Existing").mkdir()
        for name in ["Existing","ssh tz09","..","../x","a\\b",r"C:\abc",r"\\server\dir",
                     "Lpt1","COM²","NUL","a:b","CON","default","Feishu-Codex","a\nb","x"*49]:
            with self.subTest(name=name),self.assertRaises(ValueError):
                self.web("create",name=name)
        self.assertEqual(len(self.rows),1)
        self.assertFalse(self.b.projects.file.exists())

    def test_moved_or_missing_project_stops_and_allows_recovery(self):
        self.web("create",name="trial")
        self.rows[-1]["id"]="replacement"
        with self.assertRaises(WrongProject):
            with self.b.lookup():
                self.fail("incorrect project")
        self.b.folder.rename(self.default.parent/"moved")
        with self.assertRaises(OSError):
            self.b.check_workspace()
        self.assertFalse(self.b.folder.exists())
        self.web("default")
        self.assertEqual(self.b.check_workspace(),self.default)

    def test_save_failure_retains_old_selection(self):
        self.web("create",name="trial")
        previous=self.b.projects.file.read_bytes()
        with patch.object(Path,"replace",side_effect=OSError()),self.assertRaises(ValueError):
            self.web("default")
        self.assertEqual(self.b.projects.file.read_bytes(),previous)
        self.assertEqual(self.b.folder.name,"trial")
        self.assertFalse(self.b.managing)

    def test_old_external_record_is_read_without_migration(self):
        original=dict(active="other",teams={"other":dict(links={},name="ssh tz09",
                      current="",folder=str(self.external))})
        self.b.projects.file.write_text(json.dumps(original))
        restored=Bridge(self.bot,"owner")
        self.assertEqual(restored.folder,self.default)
        self.assertEqual(restored.projects.active,"other")
        self.assertEqual(restored.projects.data,original)

    def test_sdk_name_is_only_a_suggestion(self):
        with patch.multiple(bot,client=Mock(),app="app",create=True), \
                patch("lark_oapi.channel.bot_identity.fetch_bot_identity",new_callable=AsyncMock) as fetch:
            for name,expected in [("../escape",""),("feishu-trial","feishu-trial")]:
                fetch.return_value=SimpleNamespace(app_id="app",name=name)
                bot.suggest_project(self.b)
                self.assertEqual(self.b.suggestion,expected)
        self.assertFalse(self.b.projects.file.exists())
        self.assertFalse((self.default.parent/"feishu-trial").exists())

    def test_display_identity_is_not_a_folder_or_secret(self):
        client=Mock()
        self.bot.app="cli_0123456789abcdef"
        tenant=client.tenant.v2.tenant.query.return_value
        tenant.success.return_value=True
        tenant.data.tenant.name="测试组织\n\u202e"
        with patch.multiple(bot,client=client,app=self.bot.app,create=True), \
                patch("lark_oapi.channel.bot_identity.fetch_bot_identity",new_callable=AsyncMock) as fetch:
            fetch.return_value=SimpleNamespace(app_id=self.bot.app,name="运营 / 客服 🤖")
            bot.suggest_project(self.b)
        state=self.panel.snapshot(self.b)
        self.assertEqual(state["organization"],"测试组织")
        self.assertEqual(state["appSuffix"],"cdef")
        self.assertEqual(state["robotName"],"运营 / 客服 🤖")
        self.assertEqual(state["projectSuggestion"],"")
        self.assertNotIn(self.bot.app,str(state))
        self.assertFalse(self.b.projects.file.exists())

    def test_no_extra_permissions_required(self):
        client=Mock()
        client.tenant.v2.tenant.query.side_effect=TimeoutError()
        with patch.multiple(bot,client=client,app=self.bot.app,create=True), \
                patch("lark_oapi.channel.bot_identity.fetch_bot_identity",new_callable=AsyncMock) as fetch:
            fetch.return_value=SimpleNamespace(app_id="wrong",name="foreign")
            bot.suggest_project(self.b)
        self.assertEqual((self.b.robot_name,self.b.organization,self.b.suggestion),("","",""))
        self.assertIn("当前项目",self.send("帮助"))

    def test_note_is_per_robot_and_owner_not_per_project(self):
        def save(text):
            self.panel.handle("/api/robot-note",dict(note=text,instance=self.panel.instance))
        save(" 财务助手 ")
        self.web("create",name="billing")
        self.assertEqual(self.panel.snapshot(self.b)["robotNote"],"财务助手")
        self.assertEqual(Bridge(self.bot,"owner").robot_note,"财务助手")
        self.assertEqual(Bridge(self.bot,"guest").robot_note,"")
        with patch.object(self.bot,"app","different"):
            self.assertEqual(Bridge(self.bot,"owner").robot_note,"")
        for note in ["x\nb","x"*33,"\u202e",None]:
            with self.assertRaises(ValueError):
                save(note)
        save("")
        self.assertFalse(self.b.note_path.exists())
