import json
import tempfile
import threading
import uuid
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock
from feishu_codex.agents import Agents
from feishu_codex.server import Server, MissingRecord, WrongProject
from feishu_codex.exchange import collaborate
from feishu_codex.pipeline import Pipeline
from feishu_codex.mission import render_png,graph_key
from feishu_codex.flow_card import render
from feishu_codex.model_menu import ModelMenu


class AgentTests(TestCase):
    def test_malformed_command_never_enters_main(self):
        from feishu_codex.bridge import Bridge
        b=Mock()
        for command in ("/new研究员负责提出方案","/switch研究员","/team!任务","／new风控员"):
            Bridge.submit(b,"test",command)
        self.assertEqual(b.bot.reply.call_count,4)
        b.flow.begin.assert_not_called()
        b.manage.assert_not_called()

    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.prefix=Path(folder.name)/".session-test"
        self.a=Agents(self.prefix)
        self.server=Mock(folder=self.prefix.parent.resolve(),project_id="p")
        def start(path,progress,stop,manual=False):
            self.assertTrue(manual)
            sid=str(uuid.uuid4())
            path.write_text(sid)
            return sid
        self.server.acquire.side_effect=start

    def cmd(self,line):
        return self.a.manage(line,lambda:self.server,threading.Event())

    def test_create_switch_reload_archive(self):
        self.cmd("/new 因子研究员 设计交易信号")
        sid=self.a.state("因子研究员").read_text()
        self.cmd("/switch 主会话")
        self.assertEqual(Agents(self.prefix).current,"main")
        self.cmd("/switch 因子研究员")
        self.a=Agents(self.prefix)
        self.assertEqual(self.a.current,"因子研究员")
        self.assertEqual(self.a.state(self.a.current).read_text(),sid)
        self.server.rpc.return_value={"thread":dict(id=sid,cwd=str(self.server.folder),projectId="q")}
        self.assertRaises(WrongProject,self.cmd,"/archive 因子研究员")
        self.server.rpc.return_value["thread"]["projectId"]="p"
        self.cmd("/archive 因子研究员")
        self.server.rpc.assert_called_with("thread/archive",threadId=sid)
        self.assertEqual(Agents(self.prefix).current,"main")
        self.assertFalse(self.a.members)
        self.server.acquire.assert_called_once()

    def test_protect_fixed_and_missing(self):
        self.cmd("/new 分析")
        for bad in ("/new 分析","/new main","/new 结果回传","/new ../test","/archive main","/archive 独立复核"):
            self.assertRaises(ValueError,self.cmd,bad)
        path=self.a.state("分析")
        path.unlink()
        self.assertRaises(MissingRecord,self.a.state,"分析")
        server=Server.__new__(Server)
        server.project_id="p"
        server.folder=self.prefix.parent
        server.rpc=Mock()
        self.assertRaises(MissingRecord,server.acquire,path,lambda s:None)
        server.rpc.assert_not_called()

    def test_model_settings(self):
        self.cmd("/new 审查员")
        path=self.prefix.with_suffix(".models.json")
        menu=ModelMenu(path,self.a.roles)
        menu.catalog={"sample":["high"]}
        menu._save("审查员","sample","high")
        self.assertIn("审查员",ModelMenu(path,self.a.roles).snapshot())
        menu.update_roles({"main":"主会话","review":"独立复核"})
        self.assertNotIn("审查员",ModelMenu(path,self.a.roles).snapshot())

    def test_team_routing(self):
        self.cmd("/new 研究")
        self.cmd("/new 风控")
        p=Pipeline()
        p.begin("/team! test",self.a.members)
        p.step("server","ok")
        calls=[]
        def ask(role,text,schema=None):
            calls.append(role)
            p.step(role,"正在处理")
            if role=="风控":
                self.assertIn("研究意见",text)
            if not schema:
                self.assertIn("风控意见",text)
                return "初稿内容"
            return json.dumps(dict(kind=schema["properties"]["kind"]["enum"][0],text=role+"意见"))
        approve=Mock(return_value=True)
        result=collaborate("test",ask,p,threading.Event(),approve,True,self.a.members)
        self.assertIn("初稿内容",result)
        approve.assert_called_once()
        self.assertEqual(calls,["main","研究","风控","main","review","main"])
        self.assertIn("研究 → 风控",p.card_summary())
        self.assertNotIn("风控意见",str(p.read()))
        self.assertIn("风控",str(render(p.read(),"token","nodes")))
        self.assertTrue(render_png(graph_key(p.read())).startswith(b"\x89PNG"))
        for role in ("风控","review"):
            p.begin("hello",self.a.members,role)
            p.step(role,"ok")
            self.assertTrue(render_png(graph_key(p.read())).startswith(b"\x89PNG"))
