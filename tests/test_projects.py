"""Offline two-project rehearsal. No desktop writes or network."""
import tempfile
import uuid
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock,patch

from feishu_codex.bridge import Bridge
from feishu_codex.projects import Projects,code
from feishu_codex.server import WrongProject
from tests.test_desktop_queue import turn


class MultiProjectTests(TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root=Path(d.name).resolve()
        self.other=root/"external"
        self.other.mkdir()
        self.bot=Mock(work=root,root=root,app="test")
        self.b=Bridge(self.bot,"owner")
        self.root=root
        self.s=Mock(folder=root,info=dict(codexHome=str(root)),active=None)
        self.s.rpc.side_effect=self.rpc
        self.projects=[dict(id="p",name="ssh tz09",roots=[dict(path=str(self.other))])]
        self.threads=[dict(id=str(uuid.uuid4()),name="demo",projectId=pid,cwd=str(self.other),
                           source="vscode",preview="PRIVATE",ephemeral=False) for pid in (None,"p","q","p")]
        self.ids=[t["id"] for t in self.threads]
        self.sends=[]
        self.pending={}
        self.approve=True
        self.enterContext(patch("feishu_codex.bridge.ensure_project",return_value=root))
        self.enterContext(patch("feishu_codex.bridge.Server",return_value=self.s))
        self.enterContext(patch.dict("os.environ",CODEX_HOME=str(root)))
        self.enterContext(patch("feishu_codex.desktop_queue.desktop_owner",return_value=571))
        self.enterContext(patch.object(self.b.stopped,"wait",return_value=False))
        self.enterContext(patch("feishu_codex.bridge.threading.Thread",side_effect=lambda target,args,daemon:Mock(start=lambda:target(*args))))
        self.b.acknowledge=Mock()
        self.b.send_card=self.confirm
        self.assertIn("已切换",self.send("/use ssh tz09"))

    def rpc(self,method,**kw):
        sid=kw.get("threadId")
        if method=="project/list":
            return dict(data=self.projects)
        if method=="thread/list":
            self.assertTrue(kw["currentAccountOnly"] and kw["useStateDbOnly"])
            self.assertFalse(kw["archived"])
            return dict(data=[t for t in self.threads if t["id"] in kw.get("includedThreadIds",self.ids)])
        if method=="thread/read":
            self.assertFalse(kw["includeTurns"])
            return dict(thread=next(t for t in self.threads if t["id"]==sid))
        if method=="thread/queue/list":
            return dict(data=[])
        if method=="thread/turns/list":
            return dict(data=self.pending.get(sid,[]))
        if method=="thread/queue/add":
            self.sends.append(sid)
            cid=kw["clientUserMessageId"]
            ans=['42','{"kind":"pass","text":"正确"}','{"kind":"ack","text":"42"}'][len(self.sends)-1]
            self.pending[sid]=[turn(cid,kw["input"][0]["text"],answer=ans)]
            return dict(queuedSubmission=dict(id="one",clientUserMessageId=cid))
        raise AssertionError(method)

    def confirm(self,mid,card):
        self.assertIn("ssh tz09",str(card))
        self.assertFalse(self.sends)
        self.b.callback("owner",dict(ticket=self.b.pending["key"],choice="yes" if self.approve else "no"))

    def send(self,text):
        self.bot.reply.reset_mock()
        self.b.submit("mid",text)
        return self.bot.reply.call_args.args[1]

    def bind(self,i=0,name="主会话"):
        return self.send("/bind "+name+" "+code("S",self.ids[i]))

    def test_real_router_dual_review(self):
        self.bind()
        self.bind(1,"独立复核")
        self.assertIn("42",self.send("/team 6*7"))
        self.assertEqual(self.sends,[self.ids[0],self.ids[1],self.ids[0]])
        self.assertEqual(len(self.b.flow.read()["cards"]),2)
        self.assertFalse(self.b.state().exists())
        self.send("/use default")
        self.assertIsNone(self.b.flow.read())

    def test_chinese_review_requires_every_binding_and_owner_confirmation(self):
        self.assertIn("缺少",self.send("帮助"))
        self.assertIn("报销核算",self.send("模板"))
        self.bind()
        self.assertIn("请先",self.send("复核：6*7"))
        self.bind(1,"独立复核")
        self.bind(3,"专员")
        self.assertIn("桌面队列",self.send("帮助"))
        self.approve=False
        self.assertIn("未投递",self.send("复核：6*7"))
        self.assertFalse(self.sends)
        self.approve=True
        self.assertIn("42",self.send("复核：6*7"))
        self.assertEqual(self.sends,[self.ids[0],self.ids[1],self.ids[0]])
        self.assertNotIn("专员",self.b.flow.read()["route"])

    def test_private_title_search_and_foreign_id(self):
        result=self.send("/sessions demo")
        self.assertNotIn("PRIVATE",result)
        self.assertNotIn(code("S",self.ids[2]),result)
        self.assertNotIn(self.ids[0],result)
        self.assertIn("未找到",self.bind(2))
        self.assertFalse(self.b.projects.roles)

    def test_restore_and_isolation(self):
        self.bind()
        self.assertEqual(Projects(self.b.prefix).current,"main")
        self.assertFalse(Bridge(self.bot,"another").projects.active)
        self.send("/use default")
        self.assertFalse(Projects(self.b.prefix).active)
        self.send("/use ssh tz09")
        self.assertIn(code("S",self.ids[0]),self.send("/agents"))
        self.send("/unlink 主会话")
        self.assertFalse(self.b.projects.roles)
        self.assertIn("请先",self.send("题目"))
        self.assertEqual(len(self.threads),4)

    def test_no_overwrite_or_self_review(self):
        self.bind()
        self.assertIn("已绑定",self.bind(1))
        self.assertIn("已绑定",self.bind(0,"独立复核"))
        self.assertIn("请先",self.send("/team test"))
        self.assertFalse(self.sends)

    def test_refusal_and_mixed_modes(self):
        self.bind()
        self.approve=False
        self.assertIn("未确认",self.send("test"))
        for c in ["/live ask test","/new test","/archive test","/team! test","/model"]:
            self.assertIn("只接续",self.send(c))
        self.assertFalse(self.sends)

    def test_changed_during_approval(self):
        self.bind()
        def moved(mid,card):
            self.confirm(mid,card)
            self.threads[0]["projectId"]="q"
        self.b.send_card=moved
        self.assertIn("不符",self.send("test"))
        self.assertFalse(self.sends)

    def test_duplicate_root_no_guess(self):
        self.projects.append(dict(self.projects[0],id="q"))
        self.assertIn("未找到",self.send("/use ssh tz09"))
        self.assertIn("未找到",self.bind())
        self.assertIn("已绑定",self.bind(1))
        self.assertIn("未找到",self.bind(2,"独立复核"))

    def test_no_cross_project_dispatch_while_busy(self):
        self.b.run_id="another"
        self.assertIn("请等",self.send("/use default"))
        self.assertEqual(self.b.projects.active,"p")
        self.assertIn("请等",self.bind())
        self.assertFalse(self.sends)

    def test_scope_rejects_folder_relocation(self):
        self.bind()
        self.threads[0]["cwd"]=str(self.root)
        self.assertIn("不符",self.send("test"))
        self.assertFalse(self.sends)

    def test_pin_custom_and_switch(self):
        self.bind()
        self.bind(3,"费用员")
        self.send("/switch 费用员")
        self.assertIn("42",self.send("test"))
        self.assertEqual(self.sends,[self.ids[3]])
