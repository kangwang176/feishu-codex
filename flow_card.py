"""One short-lived Feishu dashboard per owner. No model requests or trace persistence."""
import json
import secrets
import threading
from hashlib import sha256
from time import monotonic, sleep

from lark_oapi.api.im.v1 import PatchMessageRequest, PatchMessageRequestBody
from pipeline import NODES, STATES

DOT = dict(idle="⚪", next="⚪", run="🔵", wait="🟠", done="🟢",
           stop="🟠", skip="⚪", fail="🔴")
THEME = dict(done="green", wait="orange", fail="red", stop="grey")


def plain(text):
    return {"tag":"div", "text":{"tag":"plain_text", "content":text}}


def buttons(*items):
    return {"tag":"action", "actions":list(items)}


def fingerprint(data):
    # Do not retain the approval preview body as the last rendered view.
    return sha256(json.dumps(data,ensure_ascii=False).encode()).digest()


def render(row, token, focus="", run="", pending=None, stopping=False):
    states = row["states"] if row else dict.fromkeys(NODES, "idle")
    current = row["current"] if row else None
    state = states.get(current, "idle")
    active = bool(run and row and row["end"] is None and not stopping)
    edges = row["edges"] if row else []
    last = row.get("last_edge") if row else None

    def button(title, target, kind="default", **data):
        return dict(tag="button", type=kind, text=dict(tag="plain_text",content=title),
                    value=dict(topology=token, target=target, **data))

    def node(key):
        s = states[key]
        style = "danger" if s=="fail" else "primary" if s in ("wait","run") or key==focus else "default"
        return button(DOT[s]+" "+NODES[key][0], key, style)

    def pair(a,b):
        forward, reverse = (a,b) in edges, (b,a) in edges
        arrow = "⇄" if forward and reverse else "←" if reverse else "→"
        if active and last in ((a,b),(b,a)):
            arrow = "➜" if last==(a,b) else "⬅"
        return buttons(node(a),button(arrow,"links","primary" if active and last in ((a,b),(b,a)) else "default"),node(b))

    def link(label, targets):
        color = "blue" if active and current in targets else "green" if any(
            states[k]=="done" for k in targets) else "grey"
        return dict(tag="markdown",text_align="center",content=f"<font color='{color}'>↓  {label}</font>")

    title = "协作拓扑"
    if row:
        title += f'   /   #{row["number"]}  {row["mode"]}'
        status = "正在停止" if stopping and not row["end"] else STATES[state]
        stamp, _, note = row["events"][-1]
        top = f"{DOT[state]}  {NODES[current][0]} · {status}     {stamp}\n{note}"
    else:
        top = "等待任务  ·  发 /team 加问题开始协作"
    body = [plain(top), {"tag":"hr"}]
    if row and row["mode"]=="审批演练":
        body += [buttons(node("in")), link("仅演练",["gate"]), buttons(node("gate"))]
    else:
        body += [pair("in","server"),link("处理任务",["main","review"])]
        if row and row["mode"]=="单会话":
            body.append(buttons(node("main")))
        else:
            body.append(pair("main","review"))
        if row and row["cards"]:
            stamp, route, label = row["cards"][-1]
            body.append(plain(f"{stamp}   {route}  ·  {label}"))
        if states["gate"]!="idle":
            body += [link("请求确认",["gate"]),buttons(node("gate"))]
    body += [link("交付",["out"]),buttons(node("out")),{"tag":"hr"}]

    if focus in NODES:
        lines = [NODES[focus][0]+"  ·  "+STATES[states[focus]],NODES[focus][1]]
        for name, keys in (("接收自",[a for a,b in edges if b==focus]),
                           ("交给",[b for a,b in edges if a==focus])):
            if keys:
                lines.append(name+"  "+"、".join(NODES[k][0] for k in keys))
        events = [t+"  "+msg for t,k,msg in row["events"] if k==focus] if row else []
        body.append(plain("\n".join(lines+events[-3:])))
    elif focus=="links":
        lines = [NODES[a][0]+" → "+NODES[b][0] for a,b in edges]
        body.append(plain("实际经过的连线\n"+("\n".join(lines) or "暂未交接")))
    else:
        body.append(plain("点节点看详情，点箭头看实际连线。\n跟随最新任务 20 分钟，失效后重发 /topology。"))
    controls = [button("刷新","refresh")]
    if focus:
        controls.append(button("收起","overview"))
    if active:
        controls.append(button("停止任务","stop","danger",ticket=run))
    body.append(buttons(*controls))
    if pending and active:
        body.append(buttons(button("查看审批详情","preview","primary",ticket=pending["key"])))
    return dict(config=dict(wide_screen_mode=True,update_multi=True,enable_forward=False),
                header=dict(template=THEME.get(state,"blue"),title=dict(tag="plain_text",content=title)),
                elements=body)


class FlowCard:
    """Serialize selection with task transitions, never hold the bridge lock during HTTP."""
    def __init__(self, bridge):
        self.bridge = bridge
        self.token = self.focus = ""
        self.until = 0
        self.last = None

    def snapshot(self):
        b = self.bridge
        p = b.pending
        if p and (p["event"].is_set() or monotonic()>=p["until"]):
            p = None
        if self.focus=="preview":
            if p and p["key"]==self.preview_key:
                original = p["card"]
                back = dict(tag="button",text=dict(tag="plain_text",content="返回拓扑"),
                            type="default",value=dict(topology=self.token,target="overview"))
                return dict(original,config=dict(original["config"],update_multi=True,enable_forward=False),
                            elements=original["elements"]+[buttons(back)])
            self.focus = ""
        return render(b.flow.read(),self.token,self.focus,b.run_id,p,b.stopped.is_set())

    def open(self, mid):
        b = self.bridge
        with b.lock:
            self.token = token = secrets.token_urlsafe(16)
            self.focus = ""
            self.until = monotonic()+1200
            data = self.snapshot()
            self.last = fingerprint(data)
        message = b.send_card(mid,data)
        if message:
            threading.Thread(target=self.watch,args=(token,message),daemon=True).start()

    def click(self, value):
        b = self.bridge
        with b.lock:
            if not self.token or self.token!=value.get("topology") or monotonic()>=self.until:
                return "这张卡已失效，请重新发送 /topology"
            target = value.get("target")
            if target=="preview":
                p = b.pending
                if not p or p["key"]!=value.get("ticket") or p["event"].is_set() or monotonic()>=p["until"]:
                    return "审批已失效"
                self.preview_key = p["key"]
                self.focus = target
            elif target=="stop":
                row = b.flow.read()
                if not b.run_id or b.run_id!=value.get("ticket") or b.stopped.is_set() or not row or row["end"] is not None:
                    return "该任务已经结束"
                b.stop()
            elif target=="overview":
                self.focus = ""
            elif target in NODES or target=="links":
                self.focus = target if target!=self.focus else ""
            elif target!="refresh":
                return "无效操作"
            data = self.snapshot()
            self.last = fingerprint(data)
            return data

    def update(self, token, message):
        b = self.bridge
        with b.lock:
            if token!=self.token or monotonic()>=self.until:
                return False
            data = self.snapshot()
            current = fingerprint(data)
            if current==self.last:
                return True
        body = PatchMessageRequestBody.builder().content(json.dumps(data,ensure_ascii=False)).build()
        req = PatchMessageRequest.builder().message_id(message).request_body(body).build()
        if not b.bot.client.im.v1.message.patch(req).success():
            return False
        with b.lock:
            if token==self.token:
                # A click during the patch may have changed focus. Reconcile next tick.
                self.last = current
        return True

    def watch(self, token, message):
        while True:
            sleep(2)
            try:
                if not self.update(token,message):
                    return
            except Exception:
                # Manual refresh uses the callback directly, independently of PATCH.
                return
