"""Offline checks with disposable credentials. Never touch the user's profile."""
from pathlib import Path
import secrets
import tempfile
from feishu_codex import bot
from feishu_codex import vault


def verify():
    from feishu_codex import RESOURCE_ROOT
    from feishu_codex.console_web import FILES
    from feishu_codex.tray import ICON
    assert all((RESOURCE_ROOT/path).is_file() for path,_ in FILES.values()), "Missing console assets"
    assert ICON.is_file(), "Missing tray icon"
    app, secret, uid = "cli_test", secrets.token_hex(20), "first"
    assert bot.auth_status(bot.ObtainAccessTokenException("",21001,"")) == "policy"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "test.dpapi"
        original = vars(bot).copy()
        calls = []
        try:
            from unittest.mock import patch
            from feishu_codex.project import ensure_project
            from feishu_codex.server import Server, WrongProject, MissingRecord, WriterBusy
            import uuid
            fixed=Path(folder)/"Codex"/"feishu-codex"
            with patch("feishu_codex.project.project_folder",return_value=fixed):
                assert ensure_project()==fixed.resolve() and fixed.is_dir()
                assert ensure_project()==fixed.resolve()
            server=Server.__new__(Server)
            server.folder=fixed.resolve()
            server.project_id=None
            project=dict(id="fixed",name="feishu-codex",roots=[dict(path=str(fixed))])
            new_id=str(uuid.uuid4())
            state=Path(folder)/"old"
            old_id=str(uuid.uuid4())
            state.write_text(old_id)
            def rpc(method,**params):
                if method=="project/list":
                    return dict(data=[project])
                if method=="thread/resume":
                    raise MissingRecord()
                assert method=="thread/start" and params["projectId"]=="fixed"
                assert Path(params["cwd"])==fixed.resolve()
                return dict(thread=dict(id=new_id,cwd=params["cwd"],projectId="fixed"))
            server.rpc=rpc
            try:
                server.acquire(state,lambda _:None)
            except MissingRecord:
                pass
            else:
                raise AssertionError("Missing thread was replaced")
            assert state.read_text()==old_id
            assert server.acquire(Path(folder)/"fresh",lambda _:None)==new_id
            from unittest.mock import Mock
            import threading
            stop=threading.Event()
            resumed=dict(thread=dict(id=old_id,cwd=str(fixed),projectId="fixed"))
            server.rpc=Mock(side_effect=[WriterBusy(),resumed])
            with patch.object(stop,"wait",return_value=False):
                assert server.acquire(state,lambda _:None,stop)==old_id
            assert server.rpc.call_count==2
            for call in server.rpc.call_args_list:
                assert call.args==("thread/resume",) and call.kwargs["threadId"]==old_id
            server.rpc=Mock(side_effect=WriterBusy())
            with patch("feishu_codex.server.time.monotonic",side_effect=[0,121]):
                try:
                    server.acquire(state,lambda _:None)
                except WriterBusy:
                    pass
                else:
                    raise AssertionError("Timeout did not stop the task")
            try:
                server.acquire(state,lambda _:stop.set(),stop)
            except InterruptedError:
                pass
            else:
                raise AssertionError("Stop did not interrupt the wait")
            assert state.read_text()==old_id
            assert all(c.args==("thread/resume",) for c in server.rpc.call_args_list)
            server.close=lambda:None
            try:
                server.check_folder(dict(thread=dict(cwd=folder)))
            except WrongProject:
                pass
            else:
                raise AssertionError("Wrong working directory was allowed")
            bot.root=Path(folder)
            bot.work=fixed
            bot.app, bot.pin = app, secrets.token_hex(8)
            bot.client = None
            bot.check_reply_auth = lambda client: None
            import threading
            from feishu_codex.bridge import Bridge
            old_submit=Bridge.submit
            Bridge.submit=lambda self, mid, text:calls.extend([text,mid])
            bot.reply = lambda mid, answer: calls.append(mid)
            bot.notify = lambda event: None
            class Messages:
                def __init__(self, *items):
                    self.items = iter(items)
                def get(self):
                    return next(self.items)

            def simulate(messages, *args):
                bot.jobs = Messages(*messages)
                try:
                    bot.worker(*args)
                except StopIteration:
                    pass

            simulate([("other","bad","wrong"),(uid,"ok",bot.pin)], None,
                     lambda owner: vault.save(path, app, secret, owner))
            assert calls == ["ok"]
            assert secret.encode() not in path.read_bytes()
            settings = vault.load(path)
            assert settings == (app, secret, uid)
            old_pin, bot.pin = bot.pin, ""
            simulate([("other","bad",old_pin),("other","bad","hello"),
                      (uid,"good","hello")],settings[2])
            assert calls == ["ok","hello","good"]
            bridge=bot.bridge
            from feishu_codex.model_menu import ModelMenu
            from feishu_codex.bridge import card
            class Catalog:
                def rpc(self,method,**params):
                    assert method=="model/list"
                    return {"data":[dict(model="sample",supportedReasoningEfforts=[
                        dict(reasoningEffort=e) for e in ("low","high")])]}
            def pick(body,n):
                return body["elements"][1]["actions"][n]["value"]
            menu=bridge.models
            intro=menu.command(Catalog(),"/model",card)
            first=pick(intro,1)
            bridge.callback("other",first)
            model=bridge.callback(uid,first).card.data
            levels=bridge.callback(uid,pick(model,0)).card.data
            choose=pick(levels,1)
            bridge.callback(uid,choose)
            assert menu.snapshot()=={"review":{"model":"sample","effort":"high"}}
            menu.command(Catalog(),"/model main sample low",card)
            frozen=menu.snapshot()
            menu.command(Catalog(),"/effort review low",card)
            bridge.callback(uid,choose)
            assert frozen["review"]["effort"]=="high"
            assert ModelMenu(menu.path).snapshot()["review"]["effort"]=="low"
            try:
                menu.command(Catalog(),"/effort review invalid",card)
            except ValueError:
                pass
            else:
                raise AssertionError("Unknown effort accepted")
            menu.command(Catalog(),"/effort review high",card)
            def approve(mid,data):
                ticket=data["elements"][1]["actions"][0]["value"]
                bridge.callback("wrong",ticket)
                assert not bridge.pending["event"].is_set()
                bridge.callback(uid,ticket)
                assert bridge.pending["allow"]
                bridge.callback(uid,dict(ticket,choice="no"))
                assert bridge.pending["allow"]
            bridge.send_card=approve
            assert bridge.approval("mock")
            assert bridge.pending is None
            def reject(mid,data):
                ticket=data["elements"][1]["actions"][1]["value"]
                bridge.callback(uid,ticket)
                assert bridge.pending["event"].is_set() and not bridge.pending["allow"]
            bridge.send_card=reject
            assert not bridge.approval("mock")
            assert not bridge.approval("mock",{"method":"item/fileChange/requestApproval"})
            from types import SimpleNamespace
            class FakeServer:
                def reserve(self,*args): pass
                def ask(self,msg,state,review,progress,stopped,schema,settings):
                    progress("思考中")
                    assert settings["effort"]==("high" if state.name.endswith("-review") else "low")
                    if schema is None:
                        assert review({"command":"echo test"})
                        return "initial"
                    if not state.name.endswith("-review"):
                        assert "checked" in msg and not review({"command":"echo test"})
                        return '{"kind":"ack","text":"received"}'
                    assert "initial" in msg
                    return '{"kind":"pass","text":"checked"}'
            bridge.send_card=approve
            bridge.engine=FakeServer
            bridge.prefix=Path(folder)/"sample"
            bridge.flow.begin("/team test")
            bridge.execute("mock","/team test")
            row=bridge.flow.read()
            assert row["edges"]==[("in","server"),("server","main"),("main","gate"),
                                  ("gate","main"),("main","review"),("review","main"),("main","out")]
            assert [item[2] for item in row["cards"]]==["初稿","通过"]
            assert set(row["states"].values())=={"done"}
            assert "echo test" not in str(row) and "initial" not in str(row)
            bridge.flow.begin("test")
            bridge.engine=lambda:SimpleNamespace(reserve=lambda *args:None,ask=lambda *args: "ok")
            bot.reply=lambda *args:False
            bridge.execute("mock","test")
            assert bridge.flow.read()["states"]["out"]=="fail"
            assert bridge.flow.read()["states"]["review"]=="idle"
            bridge.flow.begin("/team test")
            bridge.engine=lambda:SimpleNamespace(reserve=lambda *args:None,ask=lambda *args: 1/0)
            bridge.execute("mock","/team test")
            assert bridge.flow.read()["states"]["main"]=="fail"
            assert bridge.flow.read()["states"]["review"]=="skip"
            assert bridge.flow.read(1)["states"]["review"]=="done"
            bridge.flow.begin("/card")
            bridge.stopped.set()
            bridge.execute("mock","/card")
            assert bridge.flow.read()["states"]["in"]=="stop"
            path.write_bytes(path.read_bytes()[:12])
            try:
                vault.load(path)
            except OSError:
                pass
            else:
                raise AssertionError("Damaged profile accepted")
        finally:
            Bridge.submit=old_submit
            for name in ("root","work","app","pin","bridge","reply","notify","jobs","client","check_reply_auth"):
                if name in original:
                    setattr(bot,name,original[name])
                else:
                    vars(bot).pop(name,None)
