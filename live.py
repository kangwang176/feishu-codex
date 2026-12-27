"""Read-only snapshot of the local Codex daemon, independent of task servers."""
import json
import os
import subprocess
import threading
from pathlib import Path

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
        self._flush()
        chunk = self.proc.stdout.read1(65536)
        if not chunk:
            raise ConnectionError()
        self.ws.receive_data(chunk)
        if self.ws.handshake_exc or self.ws.close_rcvd:
            raise ConnectionError()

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
        self.ws.send_text(json.dumps(msg).encode())
        self._flush()
        if "id" in msg:
            for reply in self.messages:
                # Ignore notifications and never answer or approve server requests.
                if "method" not in reply and reply.get("id") == self.seq:
                    if "error" in reply:
                        raise RuntimeError(method)
                    return reply["result"]


def loaded_roles(call, home, bindings):
    info = call("initialize", clientInfo={"name": "feishu_codex_probe", "version": "3.1.0"},
                capabilities={"experimentalApi": True})
    if not info.get("codexHome") or Path(info["codexHome"]).resolve() != home.resolve():
        raise DifferentHome()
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
