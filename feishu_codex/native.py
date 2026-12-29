"""One ephemeral Codex parent per explicit request. No persistent role handoffs."""
from pathlib import Path

from feishu_codex.server import Server, WrongProject


class NativeUnavailable(RuntimeError):
    pass


class NativeTrace:
    """Only parent-turn protocol events count. Never publish prompts, IDs or child messages."""
    def __init__(self, parent, progress):
        self.parent = parent
        self.progress = progress
        self.seen = set()
        self.done = set()
        self.failed = set()

    def observe(self, method, item):
        if method != "item/completed":
            return
        before = self.summary()
        if item.get("type") == "subAgentActivity":
            self.record(item.get("agentThreadId"), item.get("kind"))
        elif item.get("type") == "collabAgentToolCall" and item.get("senderThreadId") == self.parent:
            if item.get("tool") == "spawnAgent" and item.get("status") == "completed":
                for sid in item.get("receiverThreadIds", []):
                    self.record(sid, "started")
            for sid, state in item.get("agentsStates", {}).items():
                if sid in self.seen:
                    self.record(sid, state.get("status"))
        if self.summary() != before:
            self.progress(self.summary())

    def record(self, sid, status):
        if not isinstance(sid, str) or not sid or sid == self.parent:
            return
        self.seen.add(sid)
        if status == "completed":
            self.done.add(sid)
        elif status in ("interrupted", "errored"):
            self.failed.add(sid)

    def summary(self):
        if not self.seen:
            return "未观测到子智能体事件，无法确认分工"
        return f"观测到 {len(self.seen)} 个子智能体 · 完成 {len(self.done)} · 曾中断或出错 {len(self.failed)}"


class NativeServer(Server):
    # Scope flags to our private process. Fixed roles keep their original server settings.
    arguments = ("--enable", "multi_agent_v2", "-c", "agents.max_threads=3",
                 "-c", "agents.max_depth=1", "-c", "thread_unload_delay_secs=0")

    def select_project(self, member):
        matches = set()
        cursor = None
        while True:
            page = self.rpc("project/list", limit=100, cursor=cursor)
            for project in page["data"]:
                roots = project["roots"]
                if len(roots) == 1 and Path(roots[0]["path"]).resolve() == self.folder:
                    matches.add(project["id"])
            cursor = page.get("nextCursor")
            if not cursor:
                break
        if self.expected_project:
            matches &= {self.expected_project}
        if len(matches) > 1 and member:
            rows = self.rpc("thread/list", includedThreadIds=[member], useStateDbOnly=True,
                            currentAccountOnly=True, sourceKinds=[], limit=1)["data"]
            matches &= {r.get("projectId") for r in rows if r["id"] == member}
        if len(matches) != 1:
            raise WrongProject()
        return matches.pop()

    def open_temporary(self, member=None):
        project = self.select_project(member)
        result = self.rpc("thread/start", projectId=project, ephemeral=True, cwd=str(self.folder),
                          sandbox="read-only", approvalPolicy="on-request", approvalsReviewer="user")
        thread = result["thread"]
        if thread.get("projectId") != project or Path(thread["cwd"]).resolve() != self.folder:
            raise WrongProject()
        sandbox = result["sandbox"]
        if (thread.get("ephemeral") is not True or thread.get("turns") != [] or
                sandbox.get("type") != "readOnly" or sandbox.get("networkAccess", False) is not False or
                result.get("approvalPolicy") != "on-request"):
            raise NativeUnavailable()
        sid = thread["id"]
        cursor = None
        while True:
            page = self.rpc("experimentalFeature/list", threadId=sid, cursor=cursor, limit=100)
            if any(f["name"] == "multi_agent_v2" and f["enabled"] is True for f in page["data"]):
                return sid
            cursor = page.get("nextCursor")
            if not cursor:
                raise NativeUnavailable()

    def run_native(self, question, member, progress, stopped):
        if stopped.is_set():
            raise InterruptedError()
        sid = self.open_temporary(member)
        trace = NativeTrace(sid, progress)
        if stopped.is_set():
            raise InterruptedError()
        prompt = ("请明确委派两个原生子智能体分别独立分析和检查下方文字问题，等待两份结果后汇总。"
                  "仅做文字推理。你和子智能体均不得读取文件、执行命令、访问网络、联系其他会话或再次委派。"
                  "如不能委派，请如实说明。不要把分析结果当作已经完成的外部操作。\n\n"+question)
        answer = self.turn(sid, prompt, lambda request: False, progress, stopped, observe=trace.observe)
        progress(trace.summary())
        return "原生协作 · "+trace.summary()+"\n\n"+answer
