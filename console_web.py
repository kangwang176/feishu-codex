"""Loopback web console for the single, owner-bound Windows assistant."""
import json
import os
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pipeline import STATES, node_info
from server import writer_status

ROOT=Path(__file__).resolve().parent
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


class Console:
    def __init__(self,bot,connection,show_native):
        self.bot=bot
        self.connection=connection
        self.show_native=show_native
        self.slow=threading.BoundedSemaphore(1)

    def snapshot(self,b):
        try:
            boot=startup()
        except OSError:
            boot=None
        result=dict(online=self.connection(),paired=bool(b),startup=boot,roles=[],task=None,
                    project=self.bot.work.name,folder=str(self.bot.work),running=False)
        if not b:
            return result
        with b.lock:
            roles,ids,states=b.binding_status()
            server=b.server
            pid=server.proc.pid if server and server.proc.poll() is None else None
            models=b.models.snapshot()
            for k,label in roles.items():
                model=models.get(k,{})
                duty=b.agents.members[k]["duty"] if k in b.agents.members else ("调度与汇总" if k=="main" else "独立检查")
                result["roles"].append(dict(key=k,name=label,duty=duty,custom=k in b.agents.members,
                    selected=k==b.agents.current,model=model.get("model","沿用会话设置"),effort=model.get("effort",""),
                    bound=k in ids,status=writer_status(ids[k],pid) if k in ids else states[k]))
            result.update(phase=b.phase,running=bool(b.run_id),managing=b.managing,
                          pending=bool(b.pending),receipt=b.receipts.describe(),answer=b.web_answer)
            row=b.flow.read()
            if row:
                labels={k:node_info(k)[0] for k in row["states"]}
                if row["source"]=="网页":
                    labels.update({"in":"本机网页","out":"网页回传"})
                route=list(row["route"])
                if row["states"]["gate"]!="idle" and "gate" not in route:
                    route.insert(-1,"gate")
                result["task"]=dict(number=row["number"],mode=row["mode"],source=row["source"],
                    clock=row["clock"],nodes=[dict(name=labels[k],state=row["states"][k],
                    label=STATES[row["states"][k]]) for k in route],
                    events=[[t,labels[k],m] for t,k,m in row["events"][-30:]],cards=row["cards"])
        return result

    def handle(self,path,data):
        b=self.bot.bridge
        if path=="/api/state":
            return self.snapshot(b)
        if path=="/api/native":
            self.show_native()
            return {}
        if not b:
            raise ValueError("请先在助手窗口完成配对。")
        if path=="/api/startup" and type(data.get("enable")) is bool:
            return {"startup":startup(data["enable"])}
        if path=="/api/stop":
            with b.lock:
                if type(data.get("number")) is not int or b.flow.seq!=data["number"] or not b.stop():
                    raise ValueError("任务已变更或结束。")
            return {}
        role=data.get("role")
        if path=="/api/submit" and isinstance(role,str):
            return {"number":b.submit_web(data.get("mode"),role,data.get("text"))}
        if path in ("/api/history","/api/probe"):
            if not self.slow.acquire(blocking=False):
                raise ValueError("已有查询正在进行，请稍后再试。")
            try:
                if path=="/api/probe":
                    return {"text":b.live_status()}
                with b.lock:
                    if not isinstance(role,str) or role not in b.agents.roles or not (sid:=b.sid(role)):
                        raise ValueError("请先选择已绑定的角色。")
                with b.lookup() as reader:
                    info=reader.rpc("thread/read",threadId=sid,includeTurns=False)["thread"]
                    if info["id"]!=sid or Path(info["cwd"]).resolve()!=b.folder:
                        raise ValueError("固定会话目录核对失败。")
                    rows=reader.history(sid,limit=40)
                with b.lock:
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
                    ("Content-Security-Policy","default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")):
            self.send_header(k,v)
        self.end_headers()
        self.wfile.write(raw)

    def valid_host(self):
        return self.headers.get_all("Host")==[self.server.host]

    def do_GET(self):
        if not self.valid_host() or self.path not in FILES:
            return self.respond(404,{})
        name,mime=FILES[self.path]
        self.respond(200,(ROOT/name).read_bytes(),mime)

    def do_POST(self):
        if (not self.valid_host() or self.headers.get_all("Origin")!=["http://"+self.server.host]
            or not secrets.compare_digest(self.headers.get("Authorization","").encode(),self.server.auth)
            or self.headers.get_content_type()!="application/json" or "Transfer-Encoding" in self.headers):
            # An unread POST body can reset the Windows socket before the 403 arrives.
            length=self.headers.get("Content-Length","")
            if "Transfer-Encoding" not in self.headers and length.isascii() and length.isdigit() and len(length)<=5 and int(length)<=32768:
                self.rfile.read(int(length))
            return self.respond(403,{"error":"请从托盘重新打开控制台。"})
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
            result=self.server.console.handle(self.path,data)
        except ValueError as err:
            msg=str(err) if type(err) is ValueError and str(err).endswith("。") else "请求无效。"
            return self.respond(409,{"error":msg})
        except Exception:
            return self.respond(503,{"error":"操作未完成，请检查绑定或服务状态。"})
        self.respond(200,result)


class WebServer(ThreadingHTTPServer):
    allow_reuse_address=False
    def __init__(self,console):
        super().__init__(("127.0.0.1",0),Handler)
        self.console=console
        self.host="127.0.0.1:"+str(self.server_port)
        self.token=secrets.token_urlsafe(32)
        self.auth=("Bearer "+self.token).encode()
        threading.Thread(target=self.serve_forever,args=(0.15,),daemon=True).start()

    def open(self):
        # Fragments never reach HTTP handlers or access logs.
        os.startfile("http://"+self.host+"/#"+self.token)

    def close(self):
        self.shutdown()
        self.server_close()
