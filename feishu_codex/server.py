"""Local stdio App Server. One active turn per bridge, independent durable threads."""
import json
import os
import queue
import subprocess
import threading
import uuid
import time
from math import ceil
from pathlib import Path

WRITER_WAIT = 120

def writer_processes(sid):
    """Advisory snapshot of the processes with the writer file open."""
    if os.name!="nt":
        return None
    import ctypes
    import msvcrt
    home=Path(os.environ.get("CODEX_HOME") or Path.home()/".codex")
    locks=home/"thread-writer-locks"
    if not locks.is_dir():
        return None
    path=locks/(str(uuid.UUID(sid))+".lock")
    try:
        with path.open("rb") as handle:
            # FileProcessIdsUsingFileInformation. Never create, lock or delete
            # the file, and never send process identifiers to Feishu.
            word=ctypes.c_size_t
            ios=(word*2)()
            data=(word*64)()
            status=ctypes.windll.ntdll.NtQueryInformationFile(
                ctypes.c_void_p(msvcrt.get_osfhandle(handle.fileno())),
                ctypes.byref(ios),ctypes.byref(data),ctypes.sizeof(data),47)
            if status!=0:
                return None
            holders=set(data[1:1+data[0]])-{os.getpid()}
    except FileNotFoundError:
        return set()
    except (OSError,AttributeError):
        return None
    return holders


def writer_status(sid, own_pid=None):
    holders=writer_processes(sid)
    if holders is None:
        return "无法检测"
    if own_pid in holders:
        return "本助手使用中"
    return "其他进程占用" if holders else "未见占用"


class WriterBusy(RuntimeError):
    pass

class MissingRecord(RuntimeError):
    pass

class WrongProject(RuntimeError):
    pass


class Server:
    expected_project = None
    def __init__(self, executable, folder):
        self.lock = threading.RLock()
        self.pending = {}
        self.seq = 0
        self.events = queue.Queue()
        self.active = None
        self.reserved = {}
        self.folder = Path(folder).resolve()
        self.proc = subprocess.Popen([executable, "app-server",*self.arguments], cwd=self.folder,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            self.prepare_transport()
            self.reader=threading.Thread(target=self.read,daemon=True)
            self.reader.start()
            self.info=self.rpc("initialize", clientInfo={"name":"feishu_codex","version":"3.1.0"},
                     capabilities={"experimentalApi":True})
            self.write({"method":"initialized","params":{}})
            self.project_id=None
        except Exception:
            self.close()
            raise

    arguments = ("-c","features.multi_agent=false","-c","thread_unload_delay_secs=0")

    def prepare_transport(self):
        pass

    def messages(self):
        return map(json.loads,self.proc.stdout)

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
                if method=="thread/resume" and "no rollout found for thread id" in msg["error"].get("message",""):
                    raise MissingRecord()
                raise RuntimeError(method, msg["error"].get("code"))
            return msg["result"]
        finally:
            with self.lock:
                self.pending.pop(rid,None)

    def read(self):
        try:
            for msg in self.messages():
                method = msg.get("method")
                if not method:
                    with self.lock:
                        q = self.pending.get(msg.get("id"))
                    if q is not None:
                        q.put(msg)
                elif "id" in msg or method in ("item/completed","item/started","turn/completed","turn/started","serverRequest/resolved"):
                    self.events.put(msg)
        except (OSError,ValueError):
            # Malformed or closed transport. Do not print raw conversation data.
            pass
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

    def history(self,sid,limit=None):
        cursor = None
        rows = []
        while True:
            page = self.rpc("thread/turns/list",threadId=sid,limit=limit or 30,
                            sortDirection="desc" if limit else "asc",itemsView="full",cursor=cursor)
            turns=page["data"]
            for turn in reversed(turns) if limit else turns:
                for item in turn["items"]:
                    if item["type"]=="userMessage":
                        content = "\n".join(x.get("text","") for x in item["content"] if x["type"]=="text")
                        rows.append(("你",content.removeprefix("仅做文字问答，不调用工具，不读取文件。\n")))
                    elif item["type"]=="agentMessage":
                        rows.append(("Codex",item["text"]))
            if limit:
                return rows[-limit:]
            cursor=page.get("nextCursor")
            if not cursor:
                return rows

    def register_project(self,member=None):
        cursor=None
        matches=[]
        while True:
            page=self.rpc("project/list",limit=100,cursor=cursor)
            for entry in page["data"]:
                roots=entry["roots"]
                if len(roots)==1 and Path(roots[0]["path"]).resolve()==self.folder:
                    matches.append(entry)
            cursor=page.get("nextCursor")
            if not cursor:
                break
        if matches:
            entry=matches[0]
            if member and len(matches)>1:
                for candidate in matches:
                    rows=self.rpc("thread/list",projectId=candidate["id"],limit=100,sourceKinds=[])["data"]
                    if any(t["id"]==member for t in rows):
                        entry=candidate
                        break
            self.project_id=entry["id"]
            return entry
        return self.create_project()

    def create_project(self,folder=None):
        folder=folder or self.folder
        entry=self.rpc("project/create",name=folder.name,roots=[{"path":str(folder)}],
                       idempotencyKey=str(uuid.uuid5(uuid.NAMESPACE_URL,"feishu-codex:"+str(folder).casefold())))["project"]
        if (not entry.get("id") or entry.get("name")!=folder.name
                or len(entry["roots"])!=1 or Path(entry["roots"][0]["path"]).resolve()!=folder):
            raise WrongProject()
        if folder==self.folder:
            self.project_id=entry["id"]
        return entry

    def check_folder(self,res):
        paths=[p for p in (res.get("cwd"),res["thread"].get("cwd")) if p]
        if not paths or any(Path(p).resolve()!=self.folder for p in paths):
            self.close()
            raise WrongProject()
        info=res["thread"]
        if self.expected_project and info.get("projectId")!=self.expected_project:
            self.close()
            raise WrongProject()
        if self.project_id and info.get("projectId")!=self.project_id:
            updated=self.rpc("thread/metadata/update",threadId=info["id"],projectId=self.project_id)
            if updated["thread"].get("projectId")!=self.project_id:
                self.close()
                raise WrongProject()

    def reserve(self, roles, progress, stopped):
        """Resume existing participants before spending a turn. The caller owns
        this private stdio server until the task ends, including partial failures.
        Only first-use base roles may be initialized lazily by ask().
        """
        self.reserve_deadline=time.monotonic()+WRITER_WAIT
        pending=list(roles)
        original={state:state.read_text().strip() if state.exists() else None
                  for _,state in pending}
        while pending:
            for i,(label,state) in enumerate(pending):
                if stopped.is_set():
                    raise InterruptedError()
                if original[state] is None:
                    if state.exists() or "-agent-" in state.name or state.with_name(state.name+".bound").exists():
                        raise MissingRecord()
                    continue
                if not state.exists() or state.read_text().strip()!=original[state]:
                    raise MissingRecord()
                try:
                    sid=self.acquire(state,lambda msg:progress(label,msg),stopped,
                                     deadline=self.reserve_deadline,existing=True)
                except WriterBusy as err:
                    if not self.reserved or time.monotonic()>=self.reserve_deadline:
                        raise WriterBusy(label) from err
                    # Never wait for another process while holding earlier writers.
                    # Only unsubscribe our own connections, before any model turn.
                    for held in self.reserved.values():
                        result=self.rpc("thread/unsubscribe",threadId=held)
                        if result.get("status")!="unsubscribed":
                            raise RuntimeError("thread/unsubscribe")
                    self.reserved.clear()
                    pending.insert(0,pending.pop(i))
                    remaining=self.reserve_deadline-time.monotonic()
                    if remaining<=0:
                        raise WriterBusy(label) from err
                    progress(label,f"会话被占用，已退订本次预检的其他会话，剩余 {ceil(remaining)} 秒。可发 /stop 取消。")
                    if stopped.wait(min(2,remaining)):
                        raise InterruptedError()
                    break
                if sid!=original[state] or sid in self.reserved.values():
                    raise MissingRecord()
                self.reserved[state]=sid
            else:
                return

    def acquire(self,state,progress,stopped=None,*,manual=False,deadline=None,existing=False):
        stop=stopped if stopped is not None else threading.Event()
        if stop.is_set():
            raise InterruptedError()
        if not self.project_id:
            self.register_project(state.read_text().strip() if state.exists() else None)
        opts=dict(cwd=str(self.folder),sandbox="read-only",approvalPolicy="on-request",
                  approvalsReviewer="user")
        if state.exists():
            try:
                sid=str(uuid.UUID(state.read_text().strip()))
            except ValueError as err:
                raise MissingRecord() from err
            if deadline is None:
                deadline=time.monotonic()+WRITER_WAIT
            while True:
                if stop.is_set():
                    raise InterruptedError()
                try:
                    res=self.rpc("thread/resume",threadId=sid,excludeTurns=True,**opts)
                except WriterBusy:
                    if existing and self.reserved:
                        raise
                    remaining=deadline-time.monotonic()
                    if remaining<=0:
                        raise
                    progress(f"会话被占用，自动重试中，剩余 {ceil(remaining)} 秒。可发 /stop 取消。")
                    if stop.wait(min(2 if remaining>WRITER_WAIT-10 else 5,remaining)):
                        raise InterruptedError()
                    continue
                if res["thread"]["id"]!=sid:
                    raise RuntimeError("Wrong thread")
                if existing and res["thread"].get("projectId")!=self.project_id:
                    raise WrongProject()
                self.check_folder(res)
                if state.name.startswith(".session-") and not state.with_name(state.name+".bound").exists():
                    state.with_name(state.name+".bound").touch()
                return sid
        if existing or (not manual and ("-agent-" in state.name or state.with_name(state.name+".bound").exists())):
            raise MissingRecord()
        # Serialize first use across the desktop and script entry points.
        # Keep the ID on disk before any turn can run.
        import msvcrt
        with state.with_name(state.name+".lock").open("a+b") as guard:
            guard.seek(0)
            try:
                msvcrt.locking(guard.fileno(),msvcrt.LK_NBLCK,1)
            except OSError as err:
                raise WriterBusy() from err
            if state.exists():
                return self.acquire(state,progress,stop)
            if stop.is_set():
                raise InterruptedError()
            res=self.rpc("thread/start",projectId=self.project_id,**opts)
            self.check_folder(res)
            new=str(uuid.UUID(res["thread"]["id"]))
            tmp=state.with_name(state.name+".tmp")
            tmp.write_text(new,encoding="ascii")
            tmp.replace(state)
            if state.name.startswith(".session-"):
                state.with_name(state.name+".bound").touch()
            return new

    def ask(self,prompt,state,review=lambda p:False,progress=lambda s:None,stopped=None,output_schema=None,settings=None):
        previous=state.read_text().strip() if state.exists() else None
        if state in self.reserved:
            if previous!=self.reserved[state]:
                raise MissingRecord()
            if stopped and stopped.is_set():
                raise InterruptedError()
            return self.turn(previous,prompt,review,progress,stopped,output_schema,settings)
        sid=self.acquire(state,progress,stopped)
        try:
            if stopped and stopped.is_set():
                return "已停止"
            answer=self.turn(sid,prompt,review,progress,stopped,output_schema,settings)
            if sid!=previous and state.name.startswith(".session-"):
                name="独立复核" if state.name.endswith("-review") else "主会话"
                try:
                    self.rpc("thread/name/set",threadId=sid,name="飞书 · "+name)
                except (RuntimeError,OSError,queue.Empty):
                    pass
            return answer
        finally:
            try:
                self.rpc("thread/unsubscribe",threadId=sid)
            except (OSError,RuntimeError,queue.Empty):
                self.close()

    def turn(self,sid,prompt,review,progress,stopped,output_schema=None,settings=None,*,observe=None):
        opts={"outputSchema":output_schema} if output_schema else {}
        if settings:
            opts.update(model=settings["model"],effort=settings["effort"])
        turn=self.rpc("turn/start",threadId=sid,input=[{"type":"text","text":prompt}],**opts)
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
                if observe and method in ("item/started","item/completed"):
                    observe(method,item)
                if method=="item/started":
                    if item.get("type")=="fileChange":
                        previews[item["id"]]=item.get("changes")
                    progress({"commandExecution":"执行命令","fileChange":"准备修改文件",
                              "webSearch":"搜索中","agentMessage":"生成回复"}.get(item.get("type"),"处理中"))
                if method=="item/completed" and item["type"]=="agentMessage" and item.get("phase")!="commentary":
                    answer.append(item["text"])
        finally:
            self.active=None
