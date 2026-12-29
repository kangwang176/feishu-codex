"""Local Codex daemon diagnostics and one-shot handoff for a bound role."""
import json
import os
import queue
import subprocess
import threading
import time
import uuid
from pathlib import Path

from feishu_codex.server import Server, WrongProject, MissingRecord
from websockets.client import ClientProtocol
from websockets.frames import Frame, Opcode
from websockets.protocol import OPEN
from websockets.uri import parse_uri


class DifferentHome(RuntimeError):
    pass


class Proxy:
    """WebSocket frames over the CLI's pipes. No TCP listener or daemon lifecycle."""
    def __init__(self, proc):
        self.proc = proc
        self.lock = threading.Lock()
        self.ws = ClientProtocol(parse_uri("ws://localhost/"), max_size=1024 * 1024)
        self.ws.send_request(self.ws.connect())
        self.messages = self._messages()
        self.seq = 0
        while self.ws.state != OPEN:
            self._receive()

    def _flush(self):
        for data in self.ws.data_to_send():
            self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def _receive(self):
        with self.lock:
            self._flush()
        chunk = self.proc.stdout.read1(65536)
        if not chunk:
            raise ConnectionError()
        with self.lock:
            self.ws.receive_data(chunk)
            if self.ws.handshake_exc or self.ws.close_rcvd:
                raise ConnectionError()

    def send(self, msg):
        with self.lock:
            self.ws.send_text(json.dumps(msg).encode())
            self._flush()

    def _messages(self):
        data = bytearray()
        while True:
            for frame in self.ws.events_received():
                if isinstance(frame, Frame) and frame.opcode in (Opcode.TEXT, Opcode.BINARY, Opcode.CONT):
                    data.extend(frame.data)
                    if frame.fin:
                        yield json.loads(data)
                        data.clear()
            self._receive()

    def call(self, method, **params):
        self.seq += 1
        msg = {"method": method, "params": params}
        if method != "initialized":
            msg["id"] = self.seq
        self.send(msg)
        if "id" in msg:
            for reply in self.messages:
                # Ignore notifications and never answer or approve server requests.
                if "method" not in reply and reply.get("id") == self.seq:
                    if "error" in reply:
                        raise RuntimeError(method)
                    return reply["result"]


def check_home(info, home):
    if not info.get("codexHome") or Path(info["codexHome"]).resolve() != home.resolve():
        raise DifferentHome()


def loaded_roles(call, home, bindings):
    info = call("initialize", clientInfo={"name": "feishu_codex_probe", "version": "3.1.0"},
                capabilities={"experimentalApi": True})
    check_home(info, home)
    call("initialized")
    loaded = set()
    cursor = None
    for _ in range(32):
        page = call("thread/loaded/list", limit=100, cursor=cursor)
        if not isinstance(page["data"], list):
            raise ValueError()
        loaded.update(role for role, sid in bindings.items() if sid and sid in page["data"])
        cursor = page.get("nextCursor")
        if not cursor or len(loaded) == len(bindings):
            return loaded
    raise RuntimeError("Incomplete loaded list")


def probe(executable, folder, bindings):
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    with subprocess.Popen([executable, "app-server", "proxy"], cwd=folder,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        # Bound even a stalled handshake. We own only the short-lived CLI proxy.
        timer = threading.Timer(5, proc.kill)
        timer.daemon = True
        timer.start()
        try:
            return loaded_roles(Proxy(proc).call, home, bindings)
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()


class HandoffError(RuntimeError):
    """Only locally authored explanations are safe to show in Feishu."""


class LiveServer(Server):
    """One proxy, one already loaded project thread, one explicitly requested turn."""
    arguments = ("proxy",)

    def prepare_transport(self):
        timer = threading.Timer(5, self.proc.kill)
        timer.daemon = True
        timer.start()
        try:
            self.proxy = Proxy(self.proc)
        finally:
            timer.cancel()

    def messages(self):
        return self.proxy.messages

    def write(self, msg):
        self.proxy.send(msg)

    def close(self):
        # Never send daemon/stop. Disconnecting the proxy drops our subscription.
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=5)
        if hasattr(self, "reader") and self.reader.is_alive():
            self.reader.join(timeout=2)
        self.proc.stdin.close()
        self.proc.stdout.close()

    def check_thread(self, info, sid):
        if (info.get("id") != sid or not info.get("projectId") or info.get("ephemeral")
                or self.expected_project and info["projectId"]!=self.expected_project
                or not info.get("cwd") or Path(info["cwd"]).resolve() != self.folder):
            raise WrongProject()
        status = (info.get("status") or {}).get("type")
        if status == "active":
            raise HandoffError("该角色正在其他端处理任务，请等本轮结束。未追加消息。")
        if status != "idle":
            raise HandoffError("共享服务未加载该角色或状态无法确认。请发 /live 检查。")
        return info["projectId"]

    def attach(self, sid):
        check_home(self.info, Path(os.environ.get("CODEX_HOME") or Path.home()/".codex"))
        # Never create a project, move a thread or override a desktop thread on resume.
        info = self.rpc("thread/read", threadId=sid, includeTurns=False)["thread"]
        project = self.check_thread(info, sid)
        cursor = None
        for _ in range(32):
            page = self.rpc("project/list", limit=100, cursor=cursor)
            if any(p["id"] == project and len(p["roots"]) == 1
                   and Path(p["roots"][0]["path"]).resolve() == self.folder for p in page["data"]):
                break
            cursor = page.get("nextCursor")
            if not cursor:
                raise WrongProject()
        else:
            raise WrongProject()
        res = self.rpc("thread/resume", threadId=sid, excludeTurns=True)
        if (self.check_thread(res["thread"], sid) != project or Path(res["cwd"]).resolve() != self.folder
                or [Path(p).resolve() for p in res.get("runtimeWorkspaceRoots", [])] != [self.folder]):
            raise WrongProject()
        if (res.get("sandbox") != {"type": "readOnly", "networkAccess": False}
                or res.get("approvalPolicy") != "on-request" or res.get("approvalsReviewer") != "user"):
            raise HandoffError("该会话未使用只读沙箱、关闭网络和本人按需审批。未改动桌面设置，已取消接续。")
        self.project_id = project

    def reserve_loaded(self, participants, stopped):
        """Only join idle, previously loaded, bound threads in one project."""
        for state,sid in participants:
            if stopped.is_set():
                raise InterruptedError()
            if not sid or sid in self.reserved.values() or state.read_text().strip()!=sid:
                raise MissingRecord()
            project=self.project_id
            self.attach(sid)
            if project and self.project_id!=project:
                raise WrongProject()
            self.reserved[state]=sid

    def handoff(self, sid, state, prompt, stopped, progress, schema=None):
        if stopped.is_set():
            raise InterruptedError()
        prior=getattr(self,"project_id",None)
        if getattr(self,"reserved",{}) and self.reserved.get(state)!=sid:
            raise MissingRecord()
        self.attach(sid)
        if prior and self.project_id!=prior:
            raise WrongProject()
        info = self.rpc("thread/read", threadId=sid, includeTurns=False)["thread"]
        if self.check_thread(info, sid) != self.project_id:
            raise WrongProject()
        if state.read_text().strip() != sid:
            raise MissingRecord()
        client_id = str(uuid.uuid4())
        progress("共享会话已核对，正在接续")
        if stopped.is_set():
            raise InterruptedError()
        result = self.rpc("turn/start", threadId=sid, clientUserMessageId=client_id,
                          input=[{"type": "text", "text": prompt}],
                          sandboxPolicy={"type": "readOnly", "networkAccess": False},
                          approvalPolicy="on-request", approvalsReviewer="user",
                          **({"outputSchema":schema} if schema else {}))
        tid = result["turn"]["id"]
        try:
            return self.collect(sid, tid, client_id, stopped, progress)
        finally:
            self.active = None

    def collect(self, sid, tid, client_id, stopped, progress):
        # turn/start can steer another client's active turn. Its response alone
        # never authorizes interrupting it, answering requests or returning text.
        started = False
        answer = []
        deadline = time.monotonic() + 30
        conflict = "无法确认轮次归属，已断开接续。请在电脑端核对记录，避免重复发送。"
        while True:
            if time.monotonic() >= deadline:
                self.interrupt()
                raise TimeoutError()
            try:
                msg = self.events.get(timeout=1)
            except queue.Empty:
                if stopped.is_set() and not self.active:
                    raise InterruptedError()
                continue
            if msg is None:
                raise ConnectionError()
            p = msg.get("params") or {}
            method = msg["method"]
            if p.get("threadId") != sid:
                continue
            if "id" in msg and (not self.active or p.get("turnId") != tid):
                continue
            if method in ("turn/started", "turn/completed"):
                if p["turn"]["id"] != tid:
                    continue
                if method == "turn/started":
                    started = True
                    continue
                if not self.active:
                    raise HandoffError(conflict)
                if p["turn"]["status"] != "completed" or not answer:
                    raise HandoffError("共享轮次未返回完整答案，请在电脑端核对记录。")
                return "\n".join(answer)
            if p.get("turnId") != tid:
                continue
            item = p.get("item") or {}
            if method in ("item/started", "item/completed") and item.get("type") == "userMessage":
                if not started or item.get("clientId") != client_id:
                    raise HandoffError(conflict)
                if not self.active:
                    self.active = (sid, tid)
                    deadline = time.monotonic() + 1200
                    if stopped.is_set():
                        self.interrupt()
                        raise InterruptedError()
                    progress("共享会话正在回复")
                continue
            if not self.active:
                continue
            if "id" in msg:
                # Shared mode never issues a grant or opens a Feishu approval card.
                if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
                    self.write({"id": msg["id"], "result": {"decision": "decline"}})
                elif method == "item/permissions/requestApproval":
                    self.write({"id": msg["id"], "result": {"permissions": {}, "scope": "turn"}})
                else:
                    self.write({"id": msg["id"], "error": {"code": -32601, "message": "Unsupported request"}})
            elif method == "item/completed" and item.get("type") == "agentMessage" and item.get("phase") != "commentary":
                answer.append(item["text"])
