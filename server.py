"""Local stdio App Server. One active turn per bridge, independent durable threads."""
import json
import queue
import subprocess
import threading
import uuid
import time
from pathlib import Path


class WriterBusy(RuntimeError):
    pass


class Server:
    def __init__(self, executable, folder):
        self.lock = threading.RLock()
        self.pending = {}
        self.seq = 0
        self.events = queue.Queue()
        self.active = None
        self.folder = Path(folder).resolve()
        self.proc = subprocess.Popen([executable, "app-server"], cwd=self.folder,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=self.read, daemon=True).start()
        try:
            self.rpc("initialize", clientInfo={"name":"feishu_codex","version":"2.0.0"})
            self.write({"method":"initialized","params":{}})
        except Exception:
            self.close()
            raise

    def write(self, msg):
        with self.lock:
            self.proc.stdin.write((json.dumps(msg,ensure_ascii=False)+"\n").encode())
            self.proc.stdin.flush()

    def rpc(self, method, **params):
        waiter = queue.Queue()
        with self.lock:
            self.seq += 1
            rid = self.seq
            self.pending[rid] = waiter
        try:
            self.write(dict(method=method,id=rid,params=params))
            msg = waiter.get(timeout=60)
            if "error" in msg:
                if method=="thread/resume" and "already has an active writer" in msg["error"].get("message",""):
                    raise WriterBusy()
                raise RuntimeError(method, msg["error"].get("code"))
            return msg["result"]
        finally:
            with self.lock:
                self.pending.pop(rid,None)

    def read(self):
        try:
            for raw in self.proc.stdout:
                msg = json.loads(raw)
                method = msg.get("method")
                if not method:
                    with self.lock:
                        q = self.pending.get(msg.get("id"))
                    if q is not None:
                        q.put(msg)
                elif "id" in msg or method in ("item/completed","item/started","turn/completed","serverRequest/resolved"):
                    self.events.put(msg)
        finally:
            with self.lock:
                for q in self.pending.values():
                    q.put({"error":{"code":"disconnected"}})
            self.events.put(None)

    def close(self):
        if self.proc.poll() is None:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=2)
            except (OSError,subprocess.TimeoutExpired):
                self.proc.kill()
                self.proc.wait(timeout=5)

    def interrupt(self):
        if self.active:
            sid,tid = self.active
            self.rpc("turn/interrupt",threadId=sid,turnId=tid)

    def history(self,sid):
        cursor = None
        rows = []
        while True:
            page = self.rpc("thread/turns/list",threadId=sid,limit=30,
                            sortDirection="asc",itemsView="full",cursor=cursor)
            for turn in page["data"]:
                for item in turn["items"]:
                    if item["type"]=="userMessage":
                        content = "\n".join(x.get("text","") for x in item["content"] if x["type"]=="text")
                        rows.append(("你",content.removeprefix("仅做文字问答，不调用工具，不读取文件。\n")))
                    elif item["type"]=="agentMessage":
                        rows.append(("Codex",item["text"]))
            cursor=page.get("nextCursor")
            if not cursor:
                return rows

    def acquire(self,state,progress):
        opts=dict(cwd=str(self.folder),sandbox="read-only",approvalPolicy="on-request",
                  approvalsReviewer="user")
        if state.exists():
            sid=str(uuid.UUID(state.read_text().strip()))
            try:
                res=self.rpc("thread/resume",threadId=sid,excludeTurns=True,**opts)
                if res["thread"]["id"]!=sid:
                    raise RuntimeError("Wrong thread")
                return sid
            except WriterBusy:
                progress("原会话被占用，正在创建保留历史的分支")
                try:
                    res=self.rpc("thread/fork",threadId=sid,excludeTurns=True,**opts)
                except RuntimeError as err:
                    raise WriterBusy() from err
                new=str(uuid.UUID(res["thread"]["id"]))
                if new==sid:
                    raise WriterBusy()
                progress("已切换到独立分支，原会话保留")
        else:
            new=str(uuid.UUID(self.rpc("thread/start",**opts)["thread"]["id"]))
        tmp=state.with_name(state.name+".tmp")
        tmp.write_text(new,encoding="ascii")
        tmp.replace(state)
        return new

    def ask(self,prompt,state,review=lambda p:False,progress=lambda s:None,stopped=None):
        sid=self.acquire(state,progress)
        try:
            if stopped and stopped.is_set():
                return "已停止"
            return self.turn(sid,prompt,review,progress,stopped)
        finally:
            try:
                self.rpc("thread/unsubscribe",threadId=sid)
            except (OSError,RuntimeError,queue.Empty):
                self.close()

    def turn(self,sid,prompt,review,progress,stopped):
        turn=self.rpc("turn/start",threadId=sid,input=[{"type":"text","text":prompt}])
        tid=turn["turn"]["id"]
        self.active=(sid,tid)
        answer=[]
        deadline=time.monotonic()+1200
        previews={}
        try:
            if stopped and stopped.is_set():
                self.interrupt()
            while True:
                if time.monotonic()>deadline:
                    self.interrupt()
                    raise TimeoutError()
                try:
                    msg=self.events.get(timeout=2)
                except queue.Empty:
                    continue
                if msg is None:
                    raise ConnectionError()
                p=msg.get("params") or {}
                method=msg["method"]
                if "id" in msg:
                    if method in ("item/commandExecution/requestApproval","item/fileChange/requestApproval"):
                        allow=False
                        if (p.get("threadId"),p.get("turnId"))==self.active and not (stopped and stopped.is_set()):
                            allow=review(dict(p,method=method,preview=previews.get(p.get("itemId"))))
                        self.write(dict(id=msg["id"],result={"decision":"accept" if allow else "decline"}))
                    elif method=="item/permissions/requestApproval":
                        self.write(dict(id=msg["id"],result={"permissions":{},"scope":"turn"}))
                    else:
                        self.write(dict(id=msg["id"],error={"code":-32601,"message":"Unsupported request"}))
                    continue
                if p.get("threadId")!=sid:
                    continue
                if method=="turn/completed" and p["turn"]["id"]==tid:
                    status=p["turn"]["status"]
                    if status=="interrupted":
                        return "已停止"
                    if status!="completed" or not answer:
                        raise RuntimeError("No final answer")
                    return "\n".join(answer)
                if p.get("turnId")!=tid:
                    continue
                item=p.get("item",{})
                if method=="item/started":
                    if item.get("type")=="fileChange":
                        previews[item["id"]]=item.get("changes")
                    progress({"commandExecution":"执行命令","fileChange":"准备修改文件",
                              "webSearch":"搜索中","agentMessage":"生成回复"}.get(item.get("type"),"处理中"))
                if method=="item/completed" and item["type"]=="agentMessage" and item.get("phase")!="commentary":
                    answer.append(item["text"])
        finally:
            self.active=None
