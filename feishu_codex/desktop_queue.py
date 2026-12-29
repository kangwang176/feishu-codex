"""Opt-in native desktop queue. No resume, turn/start or desktop approvals."""
import ctypes
import json
import os
import time
import uuid
from pathlib import Path

from feishu_codex.live import HandoffError, check_home
from feishu_codex.server import MissingRecord, WrongProject, writer_processes


def desktop_owner(sid):
    """Fail closed unless one packaged Windows Codex process holds the file."""
    return packaged_owner(writer_processes(sid))


def packaged_owner(pids):
    if not pids or len(pids)!=1:
        return None
    pid=next(iter(pids))
    kernel=ctypes.windll.kernel32
    handle=kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        size=ctypes.c_ulong(32768)
        name=ctypes.create_unicode_buffer(size.value)
        if not kernel.QueryFullProcessImageNameW(handle,0,name,ctypes.byref(size)):
            return None
        exe=Path(name.value)
        if (exe.parts[-3:]==("app","resources","codex.exe")
                and exe.parents[2].name.startswith("OpenAI.Codex_")
                and exe.parents[2].name.endswith("__2p2nqsd0c76g0")
                and exe.parents[3].name=="WindowsApps"):
            return pid
    finally:
        kernel.CloseHandle(handle)
    return None


def owner_kind(sid,assistant_pid):
    holders=writer_processes(sid)
    if holders is None:
        return "unknown"
    if not holders:
        return "free"
    if assistant_pid in holders:
        return "assistant"
    return "desktop" if packaged_owner(holders) else "external"


def open_snapshot(turn):
    """A foreign reader can see an unfinished turn normalized to interrupted.

    See normalize_thread_turns_status in Codex app-server/thread_processor.rs.
    Never accept this snapshot as a final answer. Only with explicit null
    completion metadata and no error can it still be pending.
    """
    return (turn.get("status")=="interrupted" and "completedAt" in turn
            and turn["completedAt"] is None and turn.get("durationMs") is None
            and not turn.get("error") and isinstance(turn.get("startedAt"),int))


def active_turn(turn):
    # A genuinely abandoned snapshot should not block new work indefinitely.
    return turn["status"]=="inProgress" or (open_snapshot(turn)
            and time.time()-turn["startedAt"]<1200)


def activity(reader,sid,projects):
    """Read only metadata. The reader does not subscribe to the thread."""
    info=reader.rpc("thread/read",threadId=sid,includeTurns=False)["thread"]
    if (info["id"]!=sid or info.get("ephemeral") or not info.get("cwd")
            or Path(info["cwd"]).resolve()!=reader.folder or info.get("projectId") not in projects):
        return "invalid",False
    turns=reader.rpc("thread/turns/list",threadId=sid,limit=1,sortDirection="desc",
                     itemsView="notLoaded")["data"]
    queued=bool(reader.rpc("thread/queue/list",threadId=sid,limit=1)["data"])
    running=(info.get("status") or {}).get("type")=="active" or any(active_turn(t) for t in turns)
    return ("running" if running else "queued" if queued else "idle"),queued


def local_projects(reader):
    cursor=None
    projects=set()
    for _ in range(32):
        page=reader.rpc("project/list",limit=100,cursor=cursor)
        for p in page["data"]:
            if len(p["roots"])==1 and Path(p["roots"][0]["path"]).resolve()==reader.folder:
                projects.add(p["id"])
        cursor=page.get("nextCursor")
        if not cursor:
            break
    return projects


def extract(turns,cid,prompt):
    """Correlate the exact native user item, never 'the latest assistant message'."""
    for turn in turns:
        items=turn.get("items",[])
        users=[i for i in items if i.get("type")=="userMessage"]
        if not any(u.get("clientId")==cid for u in users):
            continue
        if len(users)!=1 or [c.get("text") for c in users[0]["content"]]!=[prompt]:
            raise HandoffError("桌面输入已变化，未回传混合轮次。")
        if turn["status"]=="inProgress" or open_snapshot(turn):
            return None
        answers=[i["text"] for i in items if i.get("type")=="agentMessage" and i.get("phase")=="final_answer"]
        # A separate app-server can reconstruct a "completed" turn from the
        # persisted input before the desktop has written its final response.
        # Keep polling the same clientId within ask's claimed-turn deadline.
        if (turn["status"]=="completed" and not answers and not turn.get("error")
                and turn.get("completedAt") is None):
            return None
        if turn["status"]!="completed" or turn.get("error") or len(answers)!=1 or not answers[0].strip():
            raise HandoffError("桌面轮次未正常结束或无唯一终稿，请核对原记录。")
        return answers[0]
    return None


class DesktopQueue:
    def __init__(self,reader,stopped,scope=None):
        self.scope=scope
        self.reader=reader
        self.stop=stopped
        self.roles={}
        self.project=None
        self.pid=None
        check_home(reader.info,Path(os.environ.get("CODEX_HOME") or Path.home()/".codex"))

    def preflight(self,bindings):
        self.roles.clear()
        self.pid=self.project=None
        for label,state,sid in bindings:
            if not sid or sid in (r[1] for r in self.roles.values()):
                raise MissingRecord()
            self.roles[state]=(label,sid)
            self.check(state)
        if not self.scope and self.project not in local_projects(self.reader):
            raise WrongProject()

    def recent(self,sid):
        return self.reader.rpc("thread/turns/list",threadId=sid,limit=4,
                               sortDirection="desc",itemsView="full")["data"]

    def validate(self,state,sid):
        if self.scope:
            info=self.reader.rpc("thread/read",threadId=sid,includeTurns=False)["thread"]
            self.scope.check(self.reader,state,sid,info)
            return info
        if not state.exists() or state.read_text().strip()!=sid:
            raise MissingRecord()
        info=self.reader.rpc("thread/read",threadId=sid,includeTurns=False)["thread"]
        if (info["id"]!=sid or info.get("ephemeral") or not info.get("projectId")
                or isinstance(self.reader.expected_project,str) and self.reader.expected_project!=info["projectId"]
                or not info.get("cwd") or Path(info["cwd"]).resolve()!=self.reader.folder
                or self.project and self.project!=info["projectId"]):
            raise WrongProject()
        self.project=info["projectId"]
        return info

    def check(self,state):
        if self.stop.is_set():
            raise InterruptedError()
        label,sid=self.roles[state]
        info=self.validate(state,sid)
        pid=desktop_owner(sid)
        if not pid or (self.pid and self.pid!=pid):
            raise HandoffError(label+" 未由同一 Windows Codex 持有。请先在桌面打开对应会话，等它空闲。")
        self.pid=pid
        if (info.get("status") or {}).get("type")=="active":
            raise HandoffError(label+" 正在桌面运行，未追加。请等桌面空闲后再发。")
        if self.reader.rpc("thread/queue/list",threadId=sid,limit=1)["data"]:
            raise HandoffError(label+" 已有排队消息，未追加。请等桌面处理完再发。")
        turns=self.reader.rpc("thread/turns/list",threadId=sid,limit=4,
                              sortDirection="desc",itemsView="notLoaded")["data"]
        if any(active_turn(t) for t in turns):
            raise HandoffError(label+" 在桌面还有未完成的任务，未追加。请等桌面空闲后再发。")
        return sid

    def ask(self,state,message,schema,progress):
        # A user may have changed projects while the confirmation was open.
        if not self.scope and self.project not in local_projects(self.reader):
            raise WrongProject()
        sid=self.check(state)
        prompt="飞书桌面协作。仅做文字分析，不得调用工具、执行命令、读取或修改文件、联网、创建子任务或代替本人授权。\n"
        if schema:
            prompt+="只返回符合此结构的 JSON 对象，不使用代码块或额外说明。\n"+json.dumps(schema,ensure_ascii=False)+"\n"
        prompt+=message
        cid=str(uuid.uuid4())
        if self.stop.is_set():
            raise InterruptedError()
        queued=self.reader.rpc("thread/queue/add",threadId=sid,clientUserMessageId=cid,
                               input=[dict(type="text",text=prompt)])["queuedSubmission"]
        if queued["clientUserMessageId"]!=cid or not queued.get("id"):
            raise HandoffError("无法确认入队结果，请检查桌面，不要重复发送。")
        try:
            progress("已排队，等待桌面执行")
            start=time.monotonic()
            claimed=False
            while not self.stop.wait(2):
                if not self.scope and (not state.exists() or state.read_text().strip()!=sid):
                    raise MissingRecord()
                if desktop_owner(sid)!=self.pid:
                    raise HandoffError("桌面持有进程发生变化，已停止跟进，请检查桌面队列。")
                turns=self.recent(sid)
                answer=extract(turns,cid,prompt)
                if answer is not None:
                    if self.scope:
                        self.validate(state,sid)
                    return answer
                if not claimed and any(i.get("type")=="userMessage" and i.get("clientId")==cid
                                       for t in turns for i in t["items"]):
                    claimed=True
                    progress("桌面正在执行，请在桌面处理可能的审批")
                if time.monotonic()-start>(1200 if claimed else 90):
                    raise HandoffError("桌面响应超时，请核对原会话，已开始的任务可能仍会继续。")
            raise InterruptedError()
        except Exception:
            # Only retract our exact unclaimed submission. Never interrupt the owner.
            try:
                self.reader.rpc("thread/queue/delete",threadId=sid,queuedSubmissionId=queued["id"])
            except Exception:
                pass
            raise
