"""Loopback web console for the single, owner-bound Windows assistant."""
import json
import errno
import os
import re
import secrets
import socket
import subprocess
from feishu_codex import RESOURCE_ROOT
from feishu_codex.browser_access import Access,digest
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from feishu_codex.pipeline import STATES, node_info
from feishu_codex.desktop_queue import activity, local_projects, owner_kind
from feishu_codex.server import MissingRecord, WrongProject
from feishu_codex.project import validate_name

PORT=19510
FILES={"/":("web/index.html","text/html; charset=utf-8"),
       "/ui.js":("web/ui.js","text/javascript; charset=utf-8"),
       "/ui.css":("web/ui.css","text/css; charset=utf-8"),
       "/logo.png":("assets/feishu-codex.png","image/png")}


def startup(enable=None):
    """Opt in only. Do not touch unrelated Windows startup entries."""
    if os.name!="nt" or not getattr(sys,"frozen",False):
        return None
    import winreg
    command=f'"{sys.executable}" --background'
    access=winreg.KEY_READ | (winreg.KEY_SET_VALUE if enable is not None else 0)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\Microsoft\Windows\CurrentVersion\Run",0,access) as key:
        try:
            old=winreg.QueryValueEx(key,"FeishuCodex")[0]
        except FileNotFoundError:
            old=""
        if enable is True:
            winreg.SetValueEx(key,"FeishuCodex",0,winreg.REG_SZ,command)
            return True
        if enable is False and old==command:
            winreg.DeleteValue(key,"FeishuCodex")
            return False
        return old==command


class ActivityMonitor:
    """Coalesce polling tabs. Keep a single read-only client while the page is active."""
    def __init__(self):
        self.lock=threading.Lock()
        self.wake=threading.Event()
        self.running=self.closed=False
        self.request=None
        self.cache={}
        self.updated=0

    def snapshot(self,b,ids):
        now=time.monotonic()
        with self.lock:
            if ids and not self.closed:
                self.request=(b,tuple(ids.values()))
                if now-self.updated>=2 or any(sid not in self.cache for sid in ids.values()):
                    self.wake.set()
                    if not self.running:
                        self.running=True
                        threading.Thread(target=self.run,daemon=True).start()
            return self.cache if now-self.updated<10 else {}

    def run(self):
        try:
            with self.lock:
                bridge=self.request[0]
            with bridge.lookup() as reader:
                while self.wake.wait(12):
                    with self.lock:
                        self.wake.clear()
                        b,ids=self.request
                        if self.closed or b is not bridge or reader.folder!=bridge.folder:
                            return
                    projects=local_projects(reader)
                    result={}
                    for sid in ids:
                        try:
                            result[sid]=activity(reader,sid,projects)
                        except MissingRecord:
                            result[sid]=("invalid",False)
                        except Exception:
                            result[sid]=("unknown",False)
                    with self.lock:
                        self.cache=result
                        self.updated=time.monotonic()
                        if self.closed or reader.proc.poll() is not None:
                            return
        except Exception:
            with self.lock:
                self.cache={sid:("unknown",False) for sid in self.request[1]}
                self.updated=time.monotonic()
        finally:
            with self.lock:
                self.running=False

    def close(self):
        with self.lock:
            self.closed=True
            self.wake.set()


OWNER={"desktop":"桌面已加载","free":"未加载","assistant":"助手已加载",
       "external":"其他程序占用","unknown":"归属未知","missing":"未绑定"}
ACTIVITY={"idle":"空闲","queued":"等待执行","running":"正在处理","unknown":"状态未知",
          "checking":"检查中","invalid":"会话异常"}


class Console:
    def __init__(self,bot,connection,*,runtime=None,request_exit=None,set_icon=None,trial=False):
        self.trial=trial
        self.bot=bot
        self.connection=connection
        self.runtime=runtime
        self.request_exit=request_exit
        self.set_icon=set_icon
        self.icon_pref=bot.root/"tray.enabled"
        self.slow=threading.BoundedSemaphore(1)
        self.monitor=ActivityMonitor()
        self.handoff=None
        self.instance=secrets.token_urlsafe(16)

    def snapshot(self,b):
        try:
            boot=None if self.trial else startup()
        except OSError:
            boot=None
        result=dict(online=self.connection(),paired=bool(b),startup=boot,trial=self.trial,roles=[],task=None,
                    instance=self.instance,
                    tray=self.icon_pref.exists() if self.set_icon else None,
                    project=self.bot.work.name,folder=str(self.bot.work),running=False)
        if self.runtime:
            result.update(self.runtime.snapshot())
        if not b:
            return result
        with b.lock:
            app=self.bot.app
            result.update(robotName=b.robot_name,organization=b.organization,robotNote=b.robot_note,
                          appSuffix=app[-4:] if re.fullmatch(r"cli_[a-zA-Z0-9]{8,}",app) else "")
            result.update(project=b.folder.name,folder=str(b.folder),projectToken=b.project_token,
                          projectSuggestion=b.suggestion,projectChosen=bool(b.projects.active or "dedicated" in b.projects.data))
            if b.projects.active:
                result["feishuProject"]=b.projects.title
                result["feishuRoles"]=list(b.projects.roles.values())
            roles,ids,states=b.binding_status()
            server=b.server
            pid=server.proc.pid if server and server.proc.poll() is None else None
            models=b.models.snapshot()
            observed=self.monitor.snapshot(b,ids)
            for k,label in roles.items():
                sid=ids.get(k)
                owner=owner_kind(sid,pid) if sid else "missing"
                phase,queued=observed.get(sid,("checking",False)) if sid else ("invalid",False)
                status=ACTIVITY[phase] if sid else states[k]
                if phase=="running" and queued:
                    status+=" · 有排队"
                model=models.get(k,{})
                duty=b.agents.members[k]["duty"] if k in b.agents.members else ("调度与汇总" if k=="main" else "独立检查")
                result["roles"].append(dict(key=k,name=label,duty=duty,custom=k in b.agents.members,
                    selected=not b.projects.active and k==b.agents.current,model=model.get("model","沿用会话设置"),effort=model.get("effort",""),
                    bound=bool(sid),owner=owner,ownerLabel=OWNER[owner],activity=phase,status=status))
            result.update(phase=b.phase,running=bool(b.run_id),managing=b.managing,
                          handoff=self.handoff[0] if self.handoff else "",
                          pending=bool(b.pending),receipt=b.receipts.describe(),answer=b.web_answer)
            row=b.flow.read()
            if row:
                labels={k:node_info(k)[0] for k in row["states"]}
                if row["source"]=="网页":
                    labels.update({"in":"本机网页","out":"网页回传"})
                route=list(row["route"])
                if row["states"]["gate"]!="idle" and "gate" not in route:
                    route.insert(-1,"gate")
                result["task"]=dict(number=row["number"],mode=row["mode"],source=row["source"],project=row.get("project",""),desktop=row.get("desktop",False),
                    clock=row["clock"],nodes=[dict(name=labels[k],state=row["states"][k],
                    label=STATES[row["states"][k]]) for k in route],
                    events=[[t,labels[k],m] for t,k,m in row["events"][-30:]],cards=row["cards"])
        return result

    def deliver(self,b,request):
        while True:
            with b.lock:
                if self.handoff is not request:
                    return
                role,sid,run=request
                if b.run_id!=run:
                    self.handoff=None
                    try:
                        if (self.bot.bridge is b and not b.run_id and not b.managing and not b.server
                            and role in b.agents.roles and b.sid(role)==sid):
                            os.startfile("codex://threads/"+sid)
                            return
                    except (OSError,ValueError,KeyError,RuntimeError):
                        pass
                    if self.runtime:
                        self.runtime.record("交接未完成，请核对会话并在空闲时重试")
                    return
            time.sleep(.4)

    @staticmethod
    def check_selection(b,data):
        if b.project_token!=data.get("projectToken"):
            raise ValueError("项目已变化，请刷新后核对目标项目。")

    def picker(self,b,path,data):
        with b.lock:
            self.check_selection(b,data)
            if b.managing or b.run_id or self.handoff:
                raise ValueError("请等当前任务或交接结束再选择项目。")
            b.managing=True
        try:
            if path=="/api/projects":
                with b.lookup(picker=True) as reader:
                    return {"items":[dict(name=p["name"],token=p["token"],folder=p["folder"],
                                          dedicated=p["dedicated"]) for p in b.projects.choices(reader)]}
            if data.get("confirmed") is not True:
                raise ValueError("请确认项目选择。")
            key=data.get("key")
            if key=="create":
                text="/newproject "+validate_name(data.get("name"))
            elif isinstance(key,str) and re.fullmatch("default|P[0-9a-f]{10}",key):
                text="/use "+key
            else:
                raise ValueError("请选择列表中的项目。")
            return {"text":b.change_project(text)}
        except (WrongProject,MissingRecord,OSError):
            raise ValueError("项目或目录无法核实，未切换。请刷新列表或选择默认项目。") from None
        finally:
            with b.lock:
                b.managing=False

    def handle(self,path,data):
        b=self.bot.bridge
        if path=="/api/state":
            return self.snapshot(b)
        if self.runtime:
            if path=="/api/connect":
                return self.runtime.start(data.get("app"),data.get("secret"))
            if path=="/api/register" and data.get("confirmed") is True:
                return self.runtime.register(data.get("images") is True)
            if path=="/api/cancel":
                return self.runtime.cancel()
            if path=="/api/pin":
                return self.runtime.pin()
        if path in ("/api/unbind","/api/robot-note"):
            if data.get("instance")!=self.instance:
                raise ValueError("后台已切换，请刷新后核对机器人。")
            if path=="/api/robot-note":
                if not b:
                    raise ValueError("请先配对机器人。")
                b.save_robot_note(data.get("note"))
                return {"note":b.robot_note}
            if not self.runtime or not self.runtime.profile.exists():
                raise ValueError("当前配置没有已保存的绑定。")
        if path in ("/api/exit","/api/restart","/api/unbind") and self.request_exit and data.get("confirmed") is True:
            if b:
                with b.lock:
                    if b.run_id or b.managing:
                        raise ValueError("仍有任务在处理，请等任务结束后再退出。")
                    b.managing=True
            try:
                self.request_exit(path.split("/")[-1])
            except Exception:
                if b:
                    with b.lock:
                        b.managing=False
                raise
            return {"exiting":True}
        if path=="/api/tray" and self.set_icon and type(data.get("enable")) is bool:
            if data["enable"]:
                self.icon_pref.touch()
            else:
                self.icon_pref.unlink(missing_ok=True)
            self.set_icon(data["enable"])
            return {}
        if not b:
            raise ValueError("请先在连接与设置中完成配对。")
        if path=="/api/startup" and type(data.get("enable")) is bool:
            if self.trial:
                raise ValueError("试用配置不修改 Windows 登录启动项。")
            return {"startup":startup(data["enable"])}
        if path in ("/api/projects","/api/select-project"):
            return self.picker(b,path,data)
        if path=="/api/project":
            with b.lock:
                self.check_selection(b,data)
                folder=b.check_workspace()
            subprocess.Popen([self.bot.codex_path(),"app",str(folder)],cwd=folder,
                             creationflags=subprocess.CREATE_NO_WINDOW)
            return {}
        if path=="/api/thread":
            role=data.get("role")
            with b.lock:
                self.check_selection(b,data)
                if data.get("cancel") is True:
                    self.handoff=None
                    return {}
                if (b.managing or self.handoff or not isinstance(role,str)
                    or role not in b.agents.roles or not (sid:=b.sid(role))):
                    raise ValueError("请检查会话绑定或等待已有交接完成。")
                if b.run_id:
                    if data.get("wait") is not True or data.get("number")!=b.flow.seq:
                        raise ValueError("任务状态已变更，请刷新后重试。")
                    self.handoff=(role,sid,b.run_id)
                    threading.Thread(target=self.deliver,args=(b,self.handoff),daemon=True).start()
                    return {}
                if b.server or data.get("wait"):
                    raise ValueError("任务状态已变更，请刷新后重试。")
                os.startfile("codex://threads/"+sid)
            return {}
        if path=="/api/stop":
            with b.lock:
                if type(data.get("number")) is not int or b.flow.seq!=data["number"] or not b.stop():
                    raise ValueError("任务已变更或结束。")
            return {}
        role=data.get("role")
        if path=="/api/submit" and isinstance(role,str):
            with b.lock:
                self.check_selection(b,data)
                return {"number":b.submit_web(data.get("mode"),role,data.get("text"),
                    transport=data.get("transport","direct"),confirmed=data.get("confirmed"),targets=data.get("targets"))}
        if path in ("/api/history","/api/probe"):
            if not self.slow.acquire(blocking=False):
                raise ValueError("已有查询正在进行，请稍后再试。")
            try:
                if path=="/api/probe":
                    return {"text":b.live_status()}
                with b.lock:
                    self.check_selection(b,data)
                    if not isinstance(role,str) or role not in b.agents.roles or not (sid:=b.sid(role)):
                        raise ValueError("请先选择已绑定的角色。")
                with b.lookup() as reader:
                    info=reader.rpc("thread/read",threadId=sid,includeTurns=False)["thread"]
                    if (info["id"]!=sid or Path(info["cwd"]).resolve()!=reader.folder
                            or b.projects.dedicated and info.get("projectId")!=b.projects.dedicated):
                        raise ValueError("固定会话目录核对失败。")
                    rows=reader.history(sid,limit=40)
                with b.lock:
                    self.check_selection(b,data)
                    if role not in b.agents.roles or b.sid(role)!=sid:
                        raise ValueError("角色绑定已变更。")
                return {"rows":rows}
            finally:
                self.slow.release()
        raise ValueError("请求无效。")


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(6)

    def respond(self,status,value,mime="application/json; charset=utf-8"):
        raw=value if isinstance(value,bytes) else json.dumps(value,ensure_ascii=False).encode()
        self.send_response(status)
        for k,v in (("Content-Type",mime),("Content-Length",str(len(raw))),("Cache-Control","no-store"),
                    ("Referrer-Policy","no-referrer"),("X-Content-Type-Options","nosniff"),
                    ("Cross-Origin-Resource-Policy","same-origin"),
                    ("Content-Security-Policy","default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")):
            self.send_header(k,v)
        self.end_headers()
        self.wfile.write(raw)

    def valid_host(self):
        return self.headers.get_all("Host")==[self.server.host]

    def do_GET(self):
        if not self.valid_host() or self.path not in FILES:
            return self.respond(404,{})
        name,mime=FILES[self.path]
        self.respond(200,(RESOURCE_ROOT/name).read_bytes(),mime)

    def do_POST(self):
        if (not self.valid_host() or self.headers.get_all("Origin")!=[self.server.origin]
            or len(self.headers.get_all("Content-Length",[]))!=1
            or self.headers.get_content_type()!="application/json" or "Transfer-Encoding" in self.headers):
            # An unread POST body can reset the Windows socket before the 403 arrives.
            length=self.headers.get("Content-Length","")
            if "Transfer-Encoding" not in self.headers and length.isascii() and length.isdigit() and len(length)<=5 and int(length)<=32768:
                self.rfile.read(int(length))
            return self.respond(403,{"error":"请双击 FeishuCodex.exe 重新打开控制台。"})
        try:
            size=int(self.headers.get("Content-Length","0"))
            if not 0<size<=32768:
                return self.respond(413,{})
            data=json.loads(self.rfile.read(size))
            if not isinstance(data,dict):
                raise ValueError()
        except (ValueError,RecursionError):
            return self.respond(400,{"error":"请求格式错误。"})
        try:
            access=self.server.access
            key=digest(self.headers.get("Authorization",""))
            if self.path in ("/api/access/status","/api/access/request","/api/access/windows"):
                result=access.public(self.path,key,data)
            elif not access.authorized(key):
                return self.respond(403,{"error":"后台在线，请先授权此浏览器。"})
            elif self.path=="/api/access/revoke":
                result=access.revoke(key,data.get("id"))
            elif self.path=="/api/access/decide" and type(data.get("allow")) is bool:
                result=access.decide(data.get("id"),data["allow"],key)
            else:
                result=self.server.console.handle(self.path,data)
                if self.path=="/api/state":
                    result.update(access.view(key))
        except ValueError as err:
            msg=str(err) if type(err) is ValueError and str(err).endswith("。") else "请求无效。"
            return self.respond(409,{"error":msg})
        except Exception:
            return self.respond(503,{"error":"操作未完成，请检查绑定或服务状态。"})
        self.respond(200,result)


class WebServer(ThreadingHTTPServer):
    allow_reuse_address=False
    def server_bind(self):
        if os.name=="nt":
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()

    def __init__(self,console,*,port=PORT,confirm=None,tls=None,fallback=False):
        self.tls=tls
        self.access=Access(console.bot.root,confirm,secure=tls is not None)
        try:
            super().__init__(("127.0.0.1",port),Handler)
        except OSError as error:
            if not fallback or (error.errno not in (errno.EADDRINUSE,errno.EACCES)
                                and getattr(error,"winerror",None) not in (10013,10048)):
                raise
            super().__init__(("127.0.0.1",0),Handler)
        self.console=console
        self.host="127.0.0.1:"+str(self.server_port)
        self.origin=("https://" if tls else "http://")+self.host
        threading.Thread(target=self.serve_forever,args=(0.15,),daemon=True).start()

    def finish_request(self,request,client_address):
        if not self.tls:
            return super().finish_request(request,client_address)
        # The handshake belongs to a bounded worker, never the accept loop.
        request.settimeout(6)
        try:
            with self.tls.wrap_socket(request,server_side=True) as secure:
                super().finish_request(secure,client_address)
        except OSError:
            return

    def open(self):
        os.startfile(self.origin+"/")

    def close(self):
        self.console.monitor.close()
        self.shutdown()
        self.server_close()
