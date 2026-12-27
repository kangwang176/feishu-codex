"""Bounded Feishu reaction diagnostics. Never store SDK payloads or message IDs."""
import json
import threading
import time

from lark_oapi.api.application.v6 import ListScopeRequest


SCOPE = "im:message.reactions:write_only"
RESULTS = {"ok": "飞书已接受", "rejected": "飞书拒绝", "error": "请求异常", "timeout": "请求超时"}


def safe_code(value):
    if type(value) is int and 0 < value <= 999999999:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 9:
        return int(value) or None
    return None


def permission_status(client):
    try:
        response = client.application.v6.scope.list(ListScopeRequest.builder().build())
        if not response.success():
            code = safe_code(response.code)
            return "权限查询失败" + (f"（错误码 {code}）" if code else "")
        scopes = response.data.scopes
        if not isinstance(scopes, list):
            return "未能核实应用权限"
        if any(s.scope_type == "tenant" and s.grant_status == 1 and
               s.scope_name == SCOPE for s in scopes):
            return "应用已获表情回复权限。"
        return f"未查到已授权的应用身份权限 {SCOPE}。请在飞书开放平台申请并发布新版，生效后重新检查。"
    except Exception:
        return "暂时无法查询应用权限，请稍后再试。"


class Receipts:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.latest = 0
        self.last = None
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
            if type(row["time"]) is int and row["result"] in RESULTS and 0 < row["time"] <= time.time():
                self.last = (row["time"], row["result"], safe_code(row.get("code")))
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def record(self, started, result, code=None):
        with self.lock:
            if started < self.latest:
                return
            self.latest = started
            now, code = int(time.time()), safe_code(code)
            self.last = (now, result, code)
            try:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(dict(time=now, result=result, code=code)), encoding="utf-8")
                tmp.replace(self.path)
            except OSError:
                pass  # A read-only profile must not block regular replies.

    def describe(self):
        with self.lock:
            if not self.last:
                return "暂无表情回执记录"
            when, result, code = self.last
            stamp = time.strftime("%m-%d %H:%M:%S", time.localtime(when))
            return f"最近回执 {stamp} · {RESULTS[result]}" + (f"（错误码 {code}）" if code else "")
