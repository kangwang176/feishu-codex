"""A bounded, in-memory trace per project. Never record prompts, commands or tokens."""
from collections import deque
from copy import deepcopy
from threading import RLock
from time import monotonic, strftime
from feishu_codex.exchange import LABEL, ROLE

NODES = {
    "in": ("飞书私聊", "核对绑定身份，接收单聊文字并识别任务类型。"),
    "server": ("本机服务", "校验回复权限，在选定目录启动或复用 Codex App Server。"),
    "main": ("主会话", "接收原问题，生成答案。双会话模式下将初稿交给复核会话。"),
    "review": ("独立复核", "向起草人回传通过、修改或决策卡。修订稿最多再复核一次。"),
    "gate": ("飞书审批", "仅允许绑定人作出一次决定。超过 120 秒未响应将拒绝。拒绝单项操作后任务可能继续。"),
    "out": ("结果回传", "通过飞书回复原消息。长回复分段发送，全部发送成功才标记完成。"),
}
STATES = {"idle":"未参与", "next":"待执行", "run":"进行中", "wait":"待批准", "busy":"等会话",
          "done":"已完成", "fail":"失败", "stop":"已停止", "skip":"未执行"}


def node_info(key):
    if key=="原生调度":
        return key,"临时会话由 Codex 自行委派。只汇报实际观测到的活动，未观测到时不推断复核通过。"
    return NODES.get(key,(key,"手动创建的项目智能体，按分工处理任务并交接结果。"))


class Pipeline:
    def __init__(self):
        self.lock = RLock()
        self.runs = deque(maxlen=20)
        self.seq = 0

    def reset(self):
        with self.lock:
            self.runs.clear()

    def begin(self, text, members=(), current="main", *, web=False, desktop=False, project=""):
        with self.lock:
            self.seq += 1
            route = ["in"]
            if text == "/card":
                mode = "审批演练"
                route += ["gate"]
            elif text.startswith("/native "):
                mode = "原生协作"
                route += ["server", "原生调度"]
            else:
                mode = "双会话" if text.startswith(("/team ","/team! ")) else "单会话"
                route += ["server"]
                if text.startswith("/duo "):
                    mode="双人复核"
                    route+=["main","review"]
                elif text.startswith("/pair "):
                    mode="指定复核"
                    route += [text.split(" ",2)[1],"review"]
                elif mode == "双会话":
                    route += ["main",*members,"review"]
                    if members:
                        mode="多人协作"
                else:
                    route.append(current)
            route += ["out"]
            self.runs.appendleft(dict(number=self.seq, mode=mode, project=project, source="网页" if web else "飞书", desktop=desktop, clock=strftime("%H:%M:%S"),
                start=monotonic(), end=None, current=None, route=route, events=[], edges=[],cards=[],
                states={k: "next" if k in route else "idle" for k in dict.fromkeys([*NODES,*route])}))
            self.step("in", "已接收本机网页任务" if web else "已接收绑定用户的消息")

    def use_desktop(self,project):
        with self.lock:
            if self.runs and self.runs[0]["end"] is None:
                self.runs[0].update(desktop=True,project=project)
                self.step("server","检测到 Windows Codex 持有会话，检查桌面队列")

    def handoff(self,packet):
        with self.lock:
            row=self.runs[0]
            sender=packet["sender"]
            route=ROLE.get(sender,sender)+" → "+ROLE.get(packet["recipient"],packet["recipient"])
            label=LABEL[packet["kind"]]
            row["cards"].append((strftime("%H:%M:%S"),route,label))
            self.step(sender,"发出"+label+"卡")

    def card_summary(self):
        row=self.read()
        if not row:
            return "尚无任务。"
        if row["mode"]=="原生协作":
            notes=[msg for _,key,msg in row["events"] if key=="原生调度" and "子智能体" in msg]
            return "原生协作 · 仅显示 Codex 报告的活动，不生成固定角色交接卡。\n"+(notes[-1] if notes else "尚无活动记录。")
        lines=[f"{t}   {route} · {label}" for t,route,label in row["cards"]]
        return f'任务 #{row["number"]}  ·  {row["mode"]}\n'+("\n".join(lines) or "尚无卡片交接。")

    def step(self, key, message, state="run"):
        with self.lock:
            if not self.runs or self.runs[0]["end"] is not None:
                return
            row = self.runs[0]
            old = row["current"]
            if old and old != key:
                row["states"][old] = "done"
                edge = (old, key)
                row["last_edge"] = edge
                if edge not in row["edges"]:
                    row["edges"].append(edge)
            row["current"] = key
            row["states"][key] = state
            events = row["events"]
            if not events or events[-1][1:] != (key, message):
                row["elapsed"] = int(monotonic()-row["start"])
                events.append((strftime("%H:%M:%S"), key, message))
                del events[:-100]

    def finish(self, state, message):
        with self.lock:
            if not self.runs or self.runs[0]["end"] is not None:
                return
            row = self.runs[0]
            self.step(row["current"], message, state)
            row["end"] = monotonic()
            for key, value in row["states"].items():
                if value == "next":
                    row["states"][key] = "skip"

    def read(self, number=None):
        with self.lock:
            return deepcopy(next((r for r in self.runs if number in (None, r["number"])), None))

    def menu(self):
        with self.lock:
            return [(r["number"], r["clock"], r["mode"]) for r in self.runs]

    def summary(self):
        row = self.read()
        if not row:
            return "本次启动后还没有任务。"
        labels = ["%s · %s" % (node_info(k)[0], STATES[v]) for k,v in row["states"].items() if v!="idle"]
        return f'{row["mode"]}  #{row["number"]}  {row["clock"]}\n'+"\n".join(labels)+"\n\n"+row["events"][-1][2]
