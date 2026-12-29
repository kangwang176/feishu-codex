"""One short-lived Feishu dashboard per owner. No model requests or trace persistence."""
import json
import secrets
import threading
from hashlib import sha256
from time import monotonic, sleep

from lark_oapi.api.im.v1 import PatchMessageRequest, PatchMessageRequestBody
from feishu_codex.pipeline import NODES, STATES, node_info
from feishu_codex.mission import graph_key, idle_states, upload

THEME = dict(done="green", wait="orange", busy="orange", fail="red", stop="grey")


def plain(text):
    return {"tag":"div", "text":{"tag":"plain_text", "content":text}}


def buttons(*items):
    row = {"tag":"action", "actions":list(items)}
    if len(items) in (2,3):
        row["layout"] = "trisection" if len(items)==3 else "bisected"
    return row


def fingerprint(data):
    # Do not retain the approval preview body as the last rendered view.
    return sha256(json.dumps(data,ensure_ascii=False).encode()).digest()


def render(row, token, focus="", run="", pending=None, stopping=False, image_key=None, error="", members=()):
    states = row["states"] if row else idle_states(members)
    current = row["current"] if row else None
    state = states.get(current, "idle")
    active = bool(run and row and row["end"] is None and not stopping)
    edges = row["edges"] if row else []

    def button(title, target, kind="default", **data):
        return dict(tag="button", type=kind, text=dict(tag="plain_text",content=title),
                    value=dict(topology=token, target=target, **data))

    title = "协作拓扑"
    if row:
        elapsed=row.get("elapsed",0)
        title = f'{row["mode"]} #{row["number"]} · {elapsed//60:02}:{elapsed%60:02}'
        status = "正在停止" if stopping and row["end"] is None else STATES[state]
        _, _, note = row["events"][-1]
        top = f"{node_info(current)[0]} · {status}"
        if state in ("fail","stop","wait","busy") or row["mode"]=="原生协作":
            top += "\n"+note
    else:
        top = "等待任务 · 自动更新 20 分钟"
    body = []
    if image_key:
        body.append(dict(tag="img",img_key=image_key,mode="fit_horizontal",preview=True,
                         alt=dict(tag="plain_text",content="协作拓扑 · "+top.splitlines()[0])))
    elif error:
        body.append(plain(error))
    if not row and not image_key:
        body.append(plain(" → ".join(node_info(k)[0] for k in states)))
    body.append(plain(top))
    if focus in states:
        label = STATES[states[focus]] if row else "待命"
        lines = [node_info(focus)[0]+"  ·  "+label,node_info(focus)[1]]
        for name, keys in (("接收自",[a for a,b in edges if b==focus]),
                           ("交给",[b for a,b in edges if a==focus])):
            if keys:
                lines.append(name+"  "+"、".join(node_info(k)[0] for k in keys))
        events = [t+"  "+msg for t,k,msg in row["events"] if k==focus] if row else []
        body.append(plain("\n".join(lines+events[-3:])))
    elif focus=="links":
        lines = [node_info(a)[0]+" → "+node_info(b)[0] for a,b in edges]
        cards = [f"{t}   {route} · {label}" for t,route,label in row["cards"]] if row else []
        body.append(plain("实际连线\n"+("\n".join(lines) or "暂未交接")+
                          ("\n\n交接记录\n"+"\n".join(cards) if cards else "")))
    if focus in states or focus=="nodes":
        visible = [k for k in states if not row or states[k]!="idle"]
        for i in range(0,len(visible),3):
            body.append(buttons(*(button(node_info(k)[0],k,"primary" if k==focus else "default")
                                  for k in visible[i:i+3])))
    if pending and active:
        body.append(buttons(button("查看审批详情","preview","primary",ticket=pending["key"])))
    controls = [button("刷新","refresh")]
    if focus:
        controls.append(button("收起","overview"))
    else:
        controls.extend([button("节点","nodes"),button("交接","links")])
    body.append(buttons(*controls))
    if active:
        body.append(buttons(button("停止本次任务","stop","danger",ticket=run)))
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
        self.images = {}
        self.previous = None
        self.retry_at = 0
        self.error = ""

    def current_row(self):
        # Keep the result on its live card. A fresh idle card starts with the roster.
        row=self.bridge.flow.read()
        if row and row["number"]!=self.previous:
            return row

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
        row=self.current_row()
        members=tuple(b.feishu_members)
        if row and row["end"] is None:
            row["elapsed"]=max(row.get("elapsed",0),int(monotonic()-row["start"])//15*15)
        return render(row,self.token,self.focus,b.run_id,p,b.stopped.is_set(),
                      self.images.get(graph_key(row,members)),self.error,members)

    def prepare(self,token):
        """Render and upload outside both the message queue and the callback lock."""
        b=self.bridge
        with b.lock:
            if token!=self.token or monotonic()>=self.until:
                return
            key=graph_key(self.current_row(),b.feishu_members)
            if key in self.images or monotonic()<self.retry_at or self.focus=="preview":
                return
        try:
            image_key=upload(b.bot.client,key)
        except Exception as exc:
            denied=isinstance(exc,RuntimeError) and exc.args==(99991672,)
            with b.lock:
                if self.token==token:
                    self.retry_at=monotonic()+(60 if denied else 10)
                    self.error=("缺少图片权限，请开通 im:resource 后点刷新。" if denied else
                                "图片暂时不可用，正在重试。")
            return
        with b.lock:
            if token==self.token:
                self.images[key]=image_key
                if len(self.images)>48:
                    del self.images[next(iter(self.images))]
                self.error=""

    def open(self,mid,background=False):
        with self.bridge.lock:
            row=self.bridge.flow.read()
            self.previous=row["number"] if row and row["end"] is not None else None
            self.token = token = secrets.token_urlsafe(16)
            self.focus = self.error = ""
            self.retry_at = 0
            self.until = monotonic()+1200
        if background:
            threading.Thread(target=self.send,args=(mid,token),daemon=True).start()
        else:
            self.send(mid,token)

    def send(self,mid,token):
        b=self.bridge
        self.prepare(token)
        with b.lock:
            if token!=self.token:
                return
            data=self.snapshot()
            self.last=fingerprint(data)
        try:
            message=b.send_card(mid,data)
        except Exception:
            b.bot.notify("reply_error")
            b.bot.reply(mid,"拓扑卡发送失败，请用 /status 查看进度。")
            return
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
            elif target in NODES or target in b.feishu_members or target in ("links","nodes"):
                self.focus = target if target!=self.focus else ""
            elif target=="refresh":
                self.retry_at=0
            else:
                return "无效操作"
            data = self.snapshot()
            self.last = fingerprint(data)
            return data

    def update(self, token, message):
        b = self.bridge
        self.prepare(token)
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
        delay=2
        while True:
            sleep(delay)
            with self.bridge.lock:
                if token!=self.token or monotonic()>=self.until:
                    return
            try:
                ok=self.update(token,message)
            except Exception:
                ok=False
            delay=2 if ok else min(30,delay*2)
