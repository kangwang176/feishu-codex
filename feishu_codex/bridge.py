"""Feishu controls for an owner-bound project."""
from pathlib import Path
from contextlib import contextmanager
from copy import copy
import json, threading, secrets, uuid, time
from feishu_codex import live, desktop_queue
from feishu_codex.desktop_queue import DesktopQueue
from requests.exceptions import Timeout as RequestTimeout
from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse
from lark_oapi.api.im.v1 import (ReplyMessageRequest, ReplyMessageRequestBody,
                               CreatePinRequest, CreatePinRequestBody, Emoji,
                               CreateMessageReactionRequest, CreateMessageReactionRequestBody)
from feishu_codex.server import Server, WriterBusy, WrongProject, MissingRecord, writer_status
from feishu_codex.project import ensure_project, checked_folder, validate_name
from feishu_codex.pipeline import Pipeline, node_info
from feishu_codex.agents import Agents, FIXED
from feishu_codex.projects import Projects, code
from feishu_codex.exchange import collaborate, InvalidCard
from feishu_codex.model_menu import ModelMenu
from feishu_codex.flow_card import FlowCard
from feishu_codex.receipts import Receipts, permission_status
from feishu_codex.shortcuts import expand, guide, project_menu
from feishu_codex.native import NativeServer, NativeUnavailable

HELP = """Feishu Codex · 使用说明
直接发问题，当前角色就会回答。🤔 表示已接收任务，忙时新问题不会排队。
普通问题遇到桌面已加载的空闲会话时，核对确认卡，点「允许一次」才会投递。

发「复核：问题」只用主会话和独立复核，发「协作：问题」让全员参与。
发「模板」看办公示例。发「帮助」看当前项目。
原生协作：问题（实验，仅专用项目。临时会话请求 Codex 自行分工，消耗额度，不复用固定角色。）
/duo 问题（双人复核） · /desktop duo 问题（桌面复核，需确认）
/pair 角色名 问题（指定一位自建成员起草，独立复核）
/live team 问题（仅当 /live 显示全员已加载时使用）
/desktop pair 角色名 问题（用已打开的 Windows 会话，按桌面权限执行，需确认）
/desktop team 问题（全员桌面协作） · /desktop ask 问题（当前角色）
/team 帮我设计一场 15 分钟的周会
/team! 检查方案风险，给出修改建议
加 ! 会在交付前请你确认方案，不会授权执行命令。

看进度
/topology  横向协作图
/status  当前任务和模型
/sessions  检查各角色的会话占用
选择项目  查看三种用法，发「新建项目：机器人名称」创建独立项目
/projects  列出本机项目，/use 项目名 切换
/sessions 关键词  在其他项目查会话，/bind 主会话 S编号
/unlink 角色名  解除外部绑定，/use default 回专用项目
/receipt  检查 🤔 权限和最近一次回执
/live  检查本机共享服务和已加载的角色
/live ask 问题  接续当前角色已加载的空闲会话（实验）
/cards  查看交接记录
/stop  停止当前任务，已完成的操作不会撤销

管理角色（以下名称可替换）
/agents  先查已有成员
/new 研究员 负责提出方案
/switch 研究员
/switch 主会话
/model  选择角色和模型
/archive 研究员  归档该自建角色，谨慎使用

/card  演练审批，不执行命令
发「全部指令」或 /help 重看，发「置顶说明」存到会话 Pin 列表。"""


class DesktopDetected(Exception):
    """A single direct reservation lost the writer race before starting any turn."""


def desktop_text_ok(text):
    return len(text)<=1200 and not any(c in text for c in '\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069')


def action_row(token,actions):
    return {"tag":"action","actions":[
        dict(tag="button",text=dict(tag="plain_text",content=label),
             type=style,value=dict(ticket=token,choice=key))
        for key,label,style in actions]}


def card(title, text, token="", actions=()):
    elements=[{"tag":"div","text":{"tag":"plain_text","content":text}}]
    if actions:
        elements.append(action_row(token,actions))
    return dict(config=dict(wide_screen_mode=True),header=dict(template="blue",
                title=dict(tag="plain_text",content=title)),elements=elements)


def feedback(text, replace=False):
    body={"toast":{"type":"success" if replace else "info","content":text}}
    if replace:
        body["card"]={"type":"raw","data":card("Feishu Codex",text)}
    return P2CardActionTriggerResponse(body)


class Bridge:
    def __init__(self,bot,owner):
        self.bot=bot
        self.uid=owner
        self.lock=threading.RLock()
        self.start_lock=threading.Lock()
        self.probe_lock=threading.Lock()
        self.prefix=bot.root/(".session-"+uuid.uuid5(uuid.NAMESPACE_URL,bot.app+owner).hex)
        self.projects=Projects(self.prefix)
        self.project_token=secrets.token_urlsafe(16)
        self.suggestion=""
        self.robot_name=self.organization=""
        # One local note per paired app and owner, shared across that pair's projects.
        self.note_path=Path(str(self.projects.prefix)+".note")
        try:
            note=self.note_path.read_text(encoding="utf8")
            self.robot_note=note if note.isprintable() and len(note)<=32 else ""
        except (OSError,UnicodeError):
            self.robot_note=""
        self.receipts=Receipts(bot.root/(self.prefix.name+".receipt.json"))
        self.receipt_check=threading.Lock()
        self.wait_choice=None
        self.switched_to=None
        self.managing=False
        self.prefix,self.folder,self.agents,self.models=self.workspace_state(self.projects)
        self.server=None
        self.phase="空闲"
        self.run_id=""
        self.pending=None
        self.stopped=threading.Event()
        self.flow=Pipeline()
        self.topology=FlowCard(self)
        self.guide_id=None
        self.web_answer=None

    def save_robot_note(self,note):
        if not isinstance(note,str) or not note.isprintable() or len(note)>32:
            raise ValueError("请填写最多 32 个可显示字符。")
        with self.lock:
            note=note.strip()
            if note:
                tmp=self.note_path.with_suffix(".note.tmp")
                tmp.write_text(note,encoding="utf8")
                tmp.replace(self.note_path)
            else:
                self.note_path.unlink(missing_ok=True)
            self.robot_note=note

    def workspace_state(self,projects):
        prefix,folder=projects.prefix,self.bot.work
        if projects.dedicated:
            prefix=Path(str(prefix)+"-project-"+uuid.uuid5(uuid.NAMESPACE_URL,projects.dedicated).hex)
            folder=folder.parent/validate_name(projects.workspace["name"])
        agents=Agents(prefix)
        return prefix,folder,agents,ModelMenu(Path(str(prefix)+".models.json"),agents.roles)

    def check_workspace(self):
        if self.projects.dedicated:
            if (checked_folder(self.folder)!=Path(self.projects.workspace["folder"])
                    or self.folder.parent!=ensure_project().parent):
                raise WrongProject()
        elif ensure_project()!=self.folder:
            raise WrongProject()
        return self.folder

    def select_workspace(self,data,reader):
        # Prepare all role state before replacing either the durable selection or the live one.
        choice=copy(self.projects)
        choice.data=data
        state=self.workspace_state(choice)
        if choice.dedicated:
            if checked_folder(state[1])!=Path(choice.workspace["folder"]):
                raise WrongProject()
            choice.verify_workspace(reader)
        with self.lock:
            if self.run_id or self.server or not self.managing:
                raise ValueError("请等当前任务结束再切换项目。")
            choice.save(data)
            changed=(choice.active,choice.dedicated)!=(self.projects.active,self.projects.dedicated)
            self.projects=choice
            if changed:
                self.prefix,self.folder,self.agents,self.models=state
                self.project_token=secrets.token_urlsafe(16)
                self.topology.token=""
                self.flow.reset()
                self.web_answer=None
                self.phase="空闲"
            if choice.active:
                return ("已切换 · "+choice.describe()+"\n仅飞书使用桌面队列。网页仍使用 "+self.folder.name+
                        "。发「选择项目」可切换。")
            return "已选择专用项目 · "+choice.title+"。飞书和网页均使用此项目。发「帮助」查看当前团队。"

    def state(self,role="main"):
        if role not in FIXED:
            return self.agents.state(role)
        return Path(str(self.prefix)+("" if role=="main" else "-review"))

    @property
    def feishu_members(self):
        return self.projects.members if self.projects.active else self.agents.members

    def sid(self,role="main"):
        file=self.state(role)
        return str(uuid.UUID(file.read_text().strip())) if file.exists() else ""

    def engine(self):
        with self.start_lock:
            self.check_workspace()
            if not self.server or self.server.proc.poll() is not None:
                self.server=Server(self.bot.codex_path(),self.folder)
                self.projects.verify_workspace(self.server)
            if not self.server.project_id:
                self.server.register_project(self.sid() or self.sid("review"))
            return self.server

    @contextmanager
    def lookup(self,*,picker=False):
        # A history or model query must not keep any writer alive.
        with self.lock:
            folder=ensure_project() if picker else self.check_workspace()
            if picker and folder!=self.bot.work:
                raise WrongProject()
            projects=self.projects
        reader=Server(self.bot.codex_path(),folder)
        try:
            if not picker:
                projects.verify_workspace(reader)
            yield reader
        finally:
            reader.close()

    def release_engine(self):
        # Unsubscribe alone has an idle grace period. End only our own
        # task's stdio server, never the desktop process or its locks.
        with self.start_lock:
            server,self.server=self.server,None
        if server:
            server.close()

    def send_card(self,mid,data):
        return self.send_message(mid,"interactive",data)

    def acknowledge(self,mid):
        # Optional receipt on the original message. Never send a placeholder
        # or interrupt an accepted task if the reaction scope is missing.
        started=time.monotonic_ns()
        try:
            body=CreateMessageReactionRequestBody.builder().reaction_type(
                Emoji.builder().emoji_type("THINKING").build()).build()
            req=CreateMessageReactionRequest.builder().message_id(mid).request_body(body).build()
            result=self.bot.client.im.v1.message_reaction.create(req)
            if result.success():
                self.receipts.record(started,"ok")
            else:
                self.receipts.record(started,"rejected",result.code)
        except Exception as err:
            self.receipts.record(started,"timeout" if isinstance(err,(TimeoutError,RequestTimeout)) else "error",
                                 getattr(err,"code",None))

    def receipt_status(self,mid):
        if not self.receipt_check.acquire(blocking=False):
            return self.bot.reply(mid,"正在查询回执权限，请稍后再试。")
        try:
            info=permission_status(self.bot.client)+"\n\n"+self.receipts.describe()
            self.send_card(mid,card("🤔 表情回执",info+"\n\n仅对已接收的问题添加表情。回执失败不影响任务。"))
        except Exception:
            self.bot.notify("reply_error")
        finally:
            self.receipt_check.release()

    def send_message(self,mid,kind,data):
        body=ReplyMessageRequestBody.builder().msg_type(kind).content(
            json.dumps(data,ensure_ascii=False)).build()
        req=ReplyMessageRequest.builder().message_id(mid).request_body(body).build()
        res=self.bot.client.im.v1.message.reply(req)
        if not res.success():
            raise RuntimeError("Message rejected",res.code)
        return getattr(getattr(res,"data",None),"message_id",None)

    def pin_guide(self,mid):
        # Only pin our own guide, never the user's incoming message.
        if not self.guide_id:
            self.guide_id=self.send_message(mid,"text",{"text":HELP})
        if self.guide_id:
            body=CreatePinRequestBody.builder().message_id(self.guide_id).build()
            req=CreatePinRequest.builder().request_body(body).build()
            try:
                ok=self.bot.client.im.v1.pin.create(req).success()
            except Exception:
                ok=False
            if ok:
                return self.bot.reply(mid,"使用说明已加入本会话的 Pin 列表。")
        self.guide_id=None
        return self.bot.reply(mid,"未能确认 Pin。可长按说明消息手动 Pin，或随时发送「帮助」。")

    def control(self,mid):
        with self.lock:
            run=self.run_id
            info=f"项目：{self.folder.name}\n私聊：{self.agents.roles[self.agents.current]}\n{self.phase}\n\n{self.flow.summary()}\n\n下次任务设置\n{self.models.describe()}\n\n发送 /status 刷新，/help 查看指令。"
            if self.projects.active:
                info=self.projects.describe()+"\n"+self.phase+"\n"+self.flow.summary()+"\n沿用桌面模型与权限。"
        info+="\n"+self.receipts.describe()+" · /receipt 查权限"
        self.send_card(mid,card("任务进度",info,run,[("stop","停止本次任务","danger")] if run else []))

    def binding_status(self):
        roles=self.agents.roles
        bindings={}
        states={}
        for role in roles:
            try:
                sid=self.sid(role)
                if sid:
                    bindings[role]=sid
                else:
                    state=self.state(role)
                    states[role]="绑定缺失" if state.with_name(state.name+".bound").exists() else "尚未初始化"
            except (MissingRecord,ValueError,OSError,KeyError):
                states[role]="绑定异常"
        return roles,bindings,states

    def session_status(self):
        server=self.server
        pid=server.proc.pid if server and server.proc.poll() is None else None
        roles,bindings,states=self.binding_status()
        for role,sid in bindings.items():
            states[role]=writer_status(sid,pid)
            if states[role]=="其他进程占用" and desktop_queue.desktop_owner(sid):
                states[role]="桌面已加载"
        rows=[f"{label} · {states[role]}" for role,label in roles.items()]
        return "\n".join(rows)+"\n\n这里只显示会话归属。桌面已加载且空闲时，普通提问会请你确认桌面投递。任务和队列状态请看网页控制台。"

    def live_status(self):
        if not self.probe_lock.acquire(blocking=False):
            return "正在检查共享服务，请稍后再试。"
        try:
            self.check_workspace()
            roles,bindings,states=self.binding_status()
            loaded=live.probe(self.bot.codex_path(),self.folder,bindings)
            for role in bindings:
                states[role]="已加载" if role in loaded else "未加载"
            rows=[f"{label} · {states[role]}" for role,label in roles.items()]
            return ("共享服务可连接，Codex 数据目录一致。\n\n"+"\n".join(rows)+
                    "\n\n加载状态仅代表该服务的内存快照。桌面侧栏和写入权限需另行确认。"
                    "\n普通消息仍用独立连接。单次接续可发 /live ask 问题。请勿同时在两端发送。")
        except live.DifferentHome:
            return "共享服务的 Codex 数据目录不符或无法核实，已停止检查。助手继续使用独立连接。"
        except Exception:
            return ("未能连接或核实共享服务。桌面客户端可能使用独立连接。助手仍按原方式工作。"
                    "\n\n本机写锁检查\n"+self.session_status())
        finally:
            self.probe_lock.release()

    def send_live_status(self,mid):
        try:
            self.send_card(mid,card("共享服务 · 只读检查",self.live_status()))
        except Exception:
            self.bot.notify("reply_error")

    def offer_switch(self,mid,label,message,team,deadline):
        """Only called after a real resume conflict, before any model turn."""
        options={}
        if not team:
            roles,bindings,_=self.binding_status()
            for role,sid in bindings.items():
                if (role!=self.agents.current and sid!=bindings.get(self.agents.current)
                        and writer_status(sid)=="未见占用"):
                    options["switch."+str(len(options))]=(role,sid,roles[role])
        key=secrets.token_urlsafe(20)
        body=label+" · "+message
        if team:
            body+="\n本次任务需要该角色，不能跳过。"
            row=self.flow.read()
            if row and row["mode"]=="双人复核":
                body+="\n如果主会话和独立复核都已在 Windows Codex 打开并空闲，可停止等待，等任务结束后发「桌面复核：问题」。"
        elif options:
            body+="\n可切换到下列暂未占用的角色。切换会停止本次等待，原问题不会转发，请在切换后重发。"
        else:
            body+="\n暂未找到可切换的空闲角色。"
        data=card("会话占用 · 等待中",body)
        actions=[(k,"切到"+v[2],"default") for k,v in options.items()]
        actions.append(("cancel_wait","停止等待","danger"))
        for i in range(0,len(actions),2):
            data["elements"].append(action_row(key,actions[i:i+2]))
        with self.lock:
            if self.stopped.is_set() or not self.run_id:
                return
            offer=(key,self.run_id,deadline,options)
            self.wait_choice=offer

        def notify():
            with self.lock:
                if self.wait_choice is not offer or self.stopped.is_set():
                    return
            try:
                self.send_card(mid,data)
            except Exception:
                with self.lock:
                    if self.wait_choice is not offer or self.stopped.is_set():
                        return
                try:
                    self.bot.reply(mid,label+" · "+message)
                except Exception:
                    self.bot.notify("reply_error")
        threading.Thread(target=notify,daemon=True).start()

    def choose_wait(self,key,choice):
        with self.lock:
            offer=self.wait_choice
            if (not offer or offer[0]!=key or offer[1]!=self.run_id or self.stopped.is_set()
                    or time.monotonic()>=offer[2]):
                return feedback("等待已结束或按钮已失效")
            if choice=="cancel_wait":
                self.stop()
                return feedback("已停止等待",True)
            target=offer[3].get(choice)
            if not target:
                return feedback("无效的角色选择")
            role,sid,label=target
            try:
                if self.sid(role)!=sid or writer_status(sid)!="未见占用":
                    return feedback("目标会话状态已变，未切换。仍在等待原会话。")
                self.agents.save(self.agents.members,role)
            except (KeyError,MissingRecord,OSError,ValueError):
                return feedback("未能核对或保存角色，仍在等待原会话。")
            self.switched_to=label
            self.stop()
            return feedback("已切到"+label+"，原问题未转发。",True)

    def stop(self):
        with self.lock:
            if not self.run_id:
                return False
            self.stopped.set()
            self.phase="正在停止"
            if self.pending:
                self.pending["event"].set()
            server=self.server
            target=server.active if server else None
        if target:
            def send():
                try:
                    server.rpc("turn/interrupt",threadId=target[0],turnId=target[1])
                except Exception:
                    self.bot.notify("failed")
            threading.Thread(target=send,daemon=True).start()
        return True

    def callback(self,uid,val):
        if uid!=self.uid or not uid:
            return feedback("仅限已绑定用户")
        if "topology" in val:
            result=self.topology.click(val)
            if isinstance(result,str):
                return feedback(result)
            return P2CardActionTriggerResponse({"card":{"type":"raw","data":result}})
        if "menu" in val:
            try:
                with self.lock:
                    if self.managing or self.projects.active:
                        return feedback("请回到专用项目，空闲时重新发送 /model")
                    result=self.models.click(val,card)
            except ValueError as err:
                return feedback(str(err))
            except OSError:
                return feedback("无法保存设置，请检查本机目录权限。")
            if isinstance(result,str):
                return feedback(result,True)
            return P2CardActionTriggerResponse({"card":{"type":"raw","data":result}})
        key,choice=val.get("ticket"),val.get("choice")
        if isinstance(choice,str) and (choice=="cancel_wait" or choice.startswith("switch.")):
            return self.choose_wait(key,choice)
        with self.lock:
            if choice=="stop" and key and (key==self.run_id or
                (self.pending and key==self.pending["key"] and not self.pending["event"].is_set()
                 and time.monotonic()<self.pending["until"])) and not self.stopped.is_set():
                self.stop()
                return feedback("已请求停止",True)
            item=self.pending
            if (not item or key!=item["key"] or choice not in ("yes","no")
                or item["event"].is_set() or self.stopped.is_set() or time.monotonic()>=item["until"]):
                return feedback("操作已失效")
            item["allow"]=choice=="yes"
            item["event"].set()
            return feedback(item.get("confirmation","已允许一次") if item["allow"] else "已拒绝",True)

    def approval(self,mid,p=None,*,proposal=None,desktop=None):
        if desktop is not None:
            title="确认交给 Windows Codex · 仅本次任务"
            body=("将向以下原会话投递文字并把结果回传飞书。协作可能包含多轮。\n"
                  "沿用桌面模型和权限，工具限制只靠提示词，审批须在电脑上处理。"
                  "停止只取消后续交接，已投递的消息仍可能执行。\n\n"+desktop)
        elif proposal is not None:
            if not proposal.strip() or len(proposal)>1500 or any(c in proposal for c in '\u202e\u202d\u2066\u2067\u2068\u2069'):
                self.bot.reply(mid,"方案无法完整显示，已拒绝。请缩短任务后重试。")
                return False
            title="方案确认 · 仅本次文字答复"
            body="以下为智能体建议。是否按此方案继续？\n\n"+proposal+"\n\n此选择不授权命令、文件修改或外部操作。"
        elif p is None:
            title,body="审批演练","仅验证回调，不执行命令或修改文件。"
        else:
            command=p.get("command")
            if p.get("method")=="item/fileChange/requestApproval":
                if not p.get("preview") or p.get("grantRoot"):
                    self.bot.reply(mid,"无法展示修改详情或需要扩大写入范围，已拒绝。")
                    return False
                title="文件修改 · 仅本次"
                body=json.dumps(p["preview"],ensure_ascii=False)
            elif not command or p.get("additionalPermissions"):
                self.bot.reply(mid,"未提供完整命令或请求扩大权限，已拒绝。请在电脑端检查。")
                return False
            else:
                title="命令审批 · 仅本次"
                body=f"目录：{p.get('cwd') or self.folder}\n原因：{p.get('reason') or '未说明'}\n命令：\n{command}"
            if len(body)>1800 or any(c in body for c in '\u202e\u202d\u2066\u2067\u2068\u2069'):
                self.bot.reply(mid,"命令无法安全完整显示，已拒绝。")
                return False
        with self.lock:
            if self.stopped.is_set():
                return False
            req=dict(key=secrets.token_urlsafe(24),event=threading.Event(),allow=False,until=time.monotonic()+120)
            if proposal is not None:
                req["confirmation"]="已确认本次文字方案，未授权执行操作"
            if desktop is not None:
                req["confirmation"]="已确认本次桌面任务，操作审批仍由桌面处理。"
            req["card"]=card(title,body+"\n\n2 分钟内有效，超时自动拒绝。",req["key"],
                [("yes","确认方案" if proposal is not None else "允许一次","primary"),("no","拒绝","danger"),("stop","停止","default")])
            self.pending=req
            self.phase="等待确认"
            previous=self.flow.read()
            self.flow.step("gate","等待本人确认，120 秒内有效","wait")
        outcome="发卡失败，已拒绝"
        try:
            self.send_card(mid,req["card"])
            responded=req["event"].wait(max(0,req["until"]-time.monotonic()))
            outcome=("允许一次" if req["allow"] else "已拒绝") if responded else "超时，已拒绝"
            return req["allow"] and not self.stopped.is_set()
        except Exception:
            self.bot.notify("reply_error")
            return False
        finally:
            with self.lock:
                self.pending=None
                self.phase="处理中"
                if not self.stopped.is_set():
                    self.flow.step("gate",outcome)
                    if previous and previous["current"] in previous["states"]:
                        self.flow.step(previous["current"],"已回传审批结果")

    def configure_models(self,mid,text):
        try:
            with self.lookup() as reader:
                result=self.models.command(reader,text,card)
            if isinstance(result,str):
                self.bot.reply(mid,result)
            else:
                self.send_card(mid,result)
        except ValueError as err:
            self.bot.reply(mid,str(err))
        except Exception:
            self.bot.reply(mid,"读取模型或保存配置失败，请检查 Codex 登录与本地目录权限。")
        finally:
            with self.lock:
                self.managing=False

    def manage(self,mid,text):
        try:
            before=self.agents.roles
            try:
                result=self.agents.manage(text,self.engine,self.stopped)
            finally:
                if before!=self.agents.roles:
                    self.models.update_roles(self.agents.roles)
        except ValueError as err:
            result=str(err)
        except (WrongProject,MissingRecord):
            result="绑定记录缺失或项目不符，请检查原会话。未自动替换。"
        except Exception:
            result="智能体操作未完成。请发 /agents 核对名单并检查会话占用和登录状态。"
        finally:
            try:
                self.release_engine()
            finally:
                with self.lock:
                    self.managing=False
        self.bot.reply(mid,result)

    def change_project(self,text):
        cmd=text.split()[0]
        if text in ("/use default","/use feishu-codex") or cmd in ("/switch","/unlink"):
            return self.projects.command(None,text,lambda data:self.select_workspace(data,None))
        with self.lookup(picker=cmd in ("/projects","/use","/newproject")) as reader:
            return self.projects.command(reader,text,lambda data:self.select_workspace(data,reader))

    def project_command(self,mid,text):
        try:
            result=self.change_project(text)
        except WrongProject:
            result="项目或会话归属已变化，未更换绑定。发 /projects 重新核对。"
        except ValueError as err:
            result=str(err) if type(err) is ValueError else "绑定数据异常。"
        except Exception:
            result="无法完成项目操作，请检查本机 Codex 登录和目录，发 /projects 核对。"
        finally:
            with self.lock:
                self.managing=False
        self.bot.reply(mid,result)

    def submit(self,mid,text):
        text=text.strip()
        if text.startswith("／"):
            text="/"+text[1:]
        text,local_reply=expand(text)
        if local_reply:
            return self.bot.reply(mid,local_reply)
        if text=="选择项目":
            return self.bot.reply(mid,"当前项目 · "+self.projects.title+"\n"+project_menu(self.suggestion))
        if text in ("帮助","使用说明","菜单"):
            with self.lock:
                external=bool(self.projects.active)
                roster=self.projects if external else self.agents
                help_text=guide(self.projects.title,roster.roles,roster.current,external)
            return self.bot.reply(mid,help_text)
        cmd=text.split(maxsplit=1)[0] if text else ""
        prefixes=("/new","/newproject","/archive","/switch","/agents","/team","/bind","/unlink","/use","/projects","/sessions")
        if cmd.startswith(prefixes) and cmd not in (*prefixes,"/team!"):
            return self.bot.reply(mid,"指令和名称之间请留空格。例如 /new 研究员 提出方案。未执行任务。")
        with self.lock:
            scoped=self.projects.active
            token=self.project_token
            managing=self.managing
            project_cmd=(cmd in ("/projects","/use","/newproject","/bind","/unlink") or
                         (scoped and cmd in ("/sessions","会话状态","/switch")))
            if project_cmd and not managing and not self.run_id:
                self.managing=True
                text=" ".join(text.split(maxsplit=1))
                if cmd=="会话状态":
                    text="/sessions"
                threading.Thread(target=self.project_command,args=(mid,text),daemon=True).start()
                return
        if project_cmd or (managing and cmd not in ("/status","/help","/stop")):
            return self.bot.reply(mid,"请等当前任务或成员操作结束再试。")
        if scoped:
            if cmd=="/native":
                return self.bot.reply(mid,"原生协作只支持专用项目。未投递，请先发 /use default 返回。")
            if cmd=="/agents":
                return self.bot.reply(mid,self.projects.describe())
            if cmd in ("/new","/archive","/live","共享状态","/model","/models","/effort","/team!"):
                return self.bot.reply(mid,"其他项目只接续桌面会话。用 /bind、/switch、/unlink 管理，/use default 返回。")
            if cmd in ("/team","/pair","/duo"):
                text="/desktop "+text[1:]
                cmd="/desktop"
            elif not cmd.startswith("/") and text not in ("置顶说明","回执诊断"):
                text="/desktop ask "+text
                cmd="/desktop"
        roster=self.projects if scoped else self.agents
        if cmd=="/agents":
            return self.send_card(mid,card("项目智能体",self.agents.describe()))
        if cmd in ("/new","/switch","/archive"):
            with self.lock:
                busy=self.managing or bool(self.run_id) or token!=self.project_token
                if not busy:
                    self.managing=True
                    self.stopped.clear()
            if busy:
                return self.bot.reply(mid,"请等当前任务或成员操作结束再试。")
            threading.Thread(target=self.manage,args=(mid,text),daemon=True).start()
            return
        if text and text.split(maxsplit=1)[0] in ("/model","/models","/effort"):
            with self.lock:
                if self.managing or token!=self.project_token:
                    return self.bot.reply(mid,"项目正在切换或已变更。请核对后重新发送。")
                self.managing=True
            threading.Thread(target=self.configure_models,args=(mid,text),daemon=True).start()
            return
        if text=="置顶说明":
            return self.pin_guide(mid)
        if text=="/help":
            return self.bot.reply(mid,HELP)
        if text=="/status":
            return self.control(mid)
        if text in ("/receipt","回执诊断"):
            threading.Thread(target=self.receipt_status,args=(mid,),daemon=True).start()
            return
        if text in ("/sessions","会话状态"):
            return self.send_card(mid,card("会话占用",self.session_status()))
        if text in ("/live","共享状态"):
            threading.Thread(target=self.send_live_status,args=(mid,),daemon=True).start()
            return
        if text=="/topology":
            return self.topology.open(mid,background=True)
        if text=="/cards":
            return self.send_card(mid,card("协作卡片 · 交接记录",self.flow.card_summary()))
        if text=="/stop":
            return self.bot.reply(mid,"已请求停止" if self.stop() else "当前没有运行中的任务")
        if cmd=="/native":
            args=text.split(maxsplit=1)
            if len(args)!=2 or len(args[1])>6000:
                return self.bot.reply(mid,"请发送「原生协作：问题」，正文限 1 到 6000 字。未发起任务。")
            text="/native "+args[1]
        elif cmd in ("/live","/desktop"):
            parts=text.split(maxsplit=2)
            if len(parts)!=3 or parts[1] not in ("ask","team","pair","duo"):
                return self.bot.reply(mid,f"用法 {cmd} ask 问题、{cmd} duo 问题、{cmd} team 问题 或 {cmd} pair 角色名 问题。")
            if cmd=="/desktop" and not desktop_text_ok(text):
                return self.bot.reply(mid,"桌面指令请限制在 1200 字内，且不使用双向控制符。")
            if parts[1]=="pair":
                args=parts[2].split(maxsplit=1)
                if len(args)!=2 or args[0] not in roster.members:
                    return self.bot.reply(mid,f"用法 {cmd} pair 自建角色名 问题。")
                parts[2]=" ".join(args)
            text=" ".join(parts)
        elif cmd=="/pair":
            parts=text.split(maxsplit=2)
            if len(parts)!=3 or parts[1] not in self.agents.members:
                return self.bot.reply(mid,"用法 /pair 自建角色名 问题。发 /agents 查看成员。")
            text=" ".join(parts)
        elif cmd in ("/team","/team!","/duo") and len(text.split(maxsplit=1))==2:
            text=" ".join(text.split(maxsplit=1))
        elif cmd in ("/team","/team!","/duo"):
            return self.bot.reply(mid,f"请在 {cmd} 后面加空格和问题。")
        elif cmd.startswith("/") and text!="/card":
            return self.bot.reply(mid,"指令未识别，请检查空格或发送「帮助」。未执行任务。")
        with self.lock:
            busy=self.managing or bool(self.run_id) or token!=self.project_token
            if not busy:
                if scoped and cmd=="/desktop":
                    required={"team":["main","review"],"duo":["main","review"],"pair":["review",parts[2].split()[0]],
                              "ask":[roster.current]}[parts[1]]
                    if not all(k in roster.roles for k in required):
                        return self.bot.reply(mid,"请先用 /sessions 和 /bind 绑定参与者。双人复核和全员协作需要主会话和独立复核。发「帮助」查看当前项目。")
                self.run_id=secrets.token_urlsafe(20)
                self.stopped.clear()
                self.phase="准备中"
                route=text.split(" ",1)[1] if cmd in ("/live","/desktop") and parts[1]!="ask" else None
                self.flow.begin("/"+route if route else text,roster.members,roster.current,
                                desktop=cmd=="/desktop",project=self.projects.title if scoped else "")
        if busy:
            self.bot.reply(mid,"上一条仍在处理。本条未排队，发「进度」或 /status 查看，结束后再发。")
            return
        threading.Thread(target=self.execute,args=(mid,text,self.models.snapshot()),daemon=True).start()
        if text!="/card":
            threading.Thread(target=self.acknowledge,args=(mid,),daemon=True).start()

    def run_live(self,prompt):
        role=self.agents.current
        state=self.state(role)
        sid=self.sid(role)
        if not sid:
            raise live.HandoffError("当前角色尚未绑定会话，请先用普通消息初始化。")
        self.check_workspace()
        with self.start_lock:
            if self.server:
                raise live.HandoffError("本机服务仍在使用中，未接续。")
            self.server=live.LiveServer(self.bot.codex_path(),self.folder)
            self.projects.verify_workspace(self.server)
        if role in self.agents.members:
            prompt="你是"+role+"。职责为"+self.agents.members[role]["duty"]+"。\n"+prompt
        def progress(message):
            self.phase=self.agents.roles[role]+" · "+message
            self.flow.step(role,message)
        return self.server.handoff(sid,state,"仅做文字问答，不调用工具，不读取文件。\n"+prompt,
                                   self.stopped,progress)

    def submit_web(self,mode,role,question,*,transport="direct",confirmed=None,targets=None):
        """Share the Feishu scheduler, never its credentials or approval callbacks."""
        if transport not in ("direct","desktop"):
            raise ValueError("不支持该执行方式。")
        desktop=transport=="desktop"
        if not isinstance(question,str) or not 0<len(question.strip())<=6000:
            raise ValueError("请输入 1 到 6000 字。")
        question=question.strip()
        with self.lock:
            if self.managing or self.run_id:
                raise ValueError("当前任务尚未结束，未排队。")
            if mode=="single" and role in self.agents.roles:
                text="仅做文字问答，不调用工具或读取文件。\n"+question
                roles=[role]
            elif mode=="pair" and role in self.agents.members:
                text="/pair "+role+" "+question
                roles=[role,"review"]
            elif mode=="team":
                text="/team "+question
                roles=["main",*self.agents.members,"review"]
            else:
                raise ValueError("请重新选择已绑定角色。")
            if not all(self.sid(k) for k in roles):
                raise ValueError("有角色尚未绑定，请先在飞书初始化。")
            if desktop:
                if confirmed is not True or targets!=roles:
                    raise ValueError("请核对本次桌面任务的参与者并重新确认。")
                if not desktop_text_ok(question):
                    raise ValueError("桌面任务请限制在 1200 字内，且不使用双向控制符。")
            self.run_id=secrets.token_urlsafe(20)
            self.stopped.clear()
            self.phase="准备中"
            self.flow.begin(text,self.agents.members,roles[0],web=True,desktop=desktop)
            if desktop:
                text="/desktop "+("ask "+question if mode=="single" else text[1:])
            self.web_answer=None
            number=self.flow.seq
            try:
                threading.Thread(target=self.execute,args=(None,text,self.models.snapshot(),roles[0]),
                                 daemon=True).start()
            except Exception:
                self.run_id=""
                self.phase="空闲"
                self.flow.finish("fail","无法启动任务")
                raise
            return number

    def run_model(self,mid,text,settings,web_role=None):
        scope=self.projects if not web_role and self.projects.active else None
        if scope and not text.startswith("/desktop "):
            raise WrongProject()
        if text.startswith("/native "):
            if web_role:
                raise WrongProject()
            self.check_workspace()
            with self.start_lock:
                if self.server:
                    raise NativeUnavailable()
                self.server=engine=NativeServer(self.bot.codex_path(),self.folder)
                self.projects.verify_workspace(engine)
            def report(note):
                self.phase="原生协作 · "+note
                self.flow.step("原生调度",note)
            report("检查临时会话与原生子智能体功能")
            return engine.run_native(text.removeprefix("/native "),self.sid() or self.sid("review"),
                                     report,self.stopped)
        roster=scope or self.agents
        state_for=(lambda k:k) if scope else self.state
        sid_for=(lambda k:scope.team["links"][k]["id"]) if scope else self.sid
        if text.startswith("/live ask "):
            return self.run_live(text.removeprefix("/live ask "))
        shared=text.startswith(("/live team ","/live pair ","/live duo "))
        desktop=text.startswith("/desktop ")
        # Only ordinary private messages are eligible. Never change an explicit mode,
        # a web submission, the participant set, or a role's saved thread.
        auto_sid=self.sid(roster.current) if web_role is None and not text.startswith("/") else ""
        desktop_pid=desktop_queue.desktop_owner(auto_sid) if auto_sid else None
        if desktop or desktop_pid:
            if desktop:
                text="/"+text.removeprefix("/desktop ")
            self.check_workspace()
            with self.start_lock:
                if self.server:
                    raise live.HandoffError("本机服务仍在使用中，未投递。")
                self.server=engine=Server(self.bot.codex_path(),self.folder)
                self.projects.verify_workspace(engine)
        elif shared:
            text="/"+text.removeprefix("/live ")
            self.check_workspace()
            with self.start_lock:
                if self.server:
                    raise live.HandoffError("本机服务仍在使用中，未接续。")
                self.server=engine=live.LiveServer(self.bot.codex_path(),self.folder)
                self.projects.verify_workspace(engine)
        else:
            engine=self.engine()
        duo=text.startswith("/duo ")
        team=duo or text.startswith(("/team ","/team! "))
        members={} if duo else roster.members
        pair=text.startswith("/pair ")
        if pair:
            _,author,question=text.split(" ",2)
            if author not in roster.members or ("review" not in roster.roles if scope else not self.state("review").exists()):
                raise MissingRecord()
            roles=[author,"review"]
        else:
            roles=["main",*members,"review"] if team else [web_role or roster.current]
        participants=[(roster.roles[k],state_for(k)) for k in roles]
        notified=set()

        def waiting(label,message):
            if auto_sid and (pid:=desktop_queue.desktop_owner(auto_sid)):
                raise DesktopDetected(pid)
            self.phase=label+" · "+message
            self.flow.step("server",self.phase,"busy")
            if web_role is None and label not in notified:
                notified.add(label)
                self.offer_switch(mid,label,message,team or pair,engine.reserve_deadline)

        try:
            if shared:
                engine.reserve_loaded([(self.state(k),self.sid(k)) for k in roles],self.stopped)
            elif not desktop and not desktop_pid:
                engine.reserve(participants,waiting,self.stopped)
        except DesktopDetected as detected:
            # The callback above is invoked only on WriterBusy inside reserve().
            # Reuse the same reader. No task has started and no writer was acquired.
            desktop_pid=detected.args[0]
        finally:
            with self.lock:
                self.wait_choice=None
        if desktop_pid:
            if self.stopped.is_set():
                raise InterruptedError()
            if not desktop_text_ok(text):
                raise live.HandoffError("当前会话已在桌面打开。请将问题限制在 1200 字内，去掉双向控制符。未投递。")
            desktop=True
            self.flow.use_desktop(self.projects.title)
        if desktop:
            dispatch=DesktopQueue(engine,self.stopped,scope) if scope else DesktopQueue(engine,self.stopped)
            bindings=[(roster.roles[k],state_for(k),sid_for(k)) for k in roles]
            if desktop_pid and (len(bindings)!=1 or bindings[0][2]!=auto_sid):
                raise MissingRecord()
            dispatch.preflight(bindings)
            summary="、".join(label for label,_ in participants)
            if desktop_pid:
                if dispatch.pid!=desktop_pid:
                    raise live.HandoffError("桌面持有进程已变更，未投递。请核对会话后重试。")
                summary=("Windows Codex 已打开此会话，目前空闲。\n项目 · "+self.projects.title+
                         "\n角色 · "+summary+" · "+code("S",auto_sid)+"\n\n本次问题")
            elif scope:
                summary=scope.title+"\n"+"\n".join(
                    label+" · "+scope.team["links"][k]["title"]+" · "+code("S",sid) for label,k,sid in bindings)
            if web_role is None and not self.approval(mid,desktop=summary+"\n"+text):
                if self.stopped.is_set():
                    raise InterruptedError()
                return "未确认桌面任务，未投递。"
        if self.stopped.is_set():
            raise InterruptedError()
        self.flow.step("server","会话检查完成")

        def ask(role,msg,schema=None):
            if self.stopped.is_set():
                raise InterruptedError()
            label=roster.roles[role]
            if role in roster.members:
                msg="你是"+role+"。职责为"+roster.members[role]["duty"]+"。禁止自动创建分支或子智能体。\n"+msg
            def progress(stage):
                self.phase=label+" · "+stage
                self.flow.step(role,stage)
            progress("正在处理" if scope or self.state(role).exists() else "正在创建会话")
            if desktop:
                return dispatch.ask(state_for(role),msg,schema,progress)
            if shared:
                state=self.state(role)
                return engine.handoff(engine.reserved[state],state,"仅做文字协作，不调用工具或读取文件。\n"+msg,
                                      self.stopped,progress,schema)
            authorize=(lambda p:False) if schema or pair or duo or web_role else (lambda p:self.approval(mid,p))
            return engine.ask(msg,self.state(role),authorize,progress,self.stopped,schema,settings.get(role))
        def decide(proposal):
            return False if web_role else self.approval(mid,proposal=proposal)
        if pair:
            return collaborate(question,ask,self.flow,self.stopped,decide,author=author)
        if team:
            return collaborate(text.split(" ",1)[1].strip(),ask,self.flow,self.stopped,
                decide,text.startswith("/team! "),members)
        else:
            return ask(roles[0],text.removeprefix("/ask ") if desktop else text)

    def execute(self,mid,text,settings=None,web_role=None):
        if settings is None:
            settings=self.models.snapshot()
        try:
            self.bot.notify("busy")
            if text=="/card":
                out="演练通过：允许一次。" if self.approval(mid) else "演练结束：拒绝、超时或取消。"
            else:
                self.flow.step("server","检查本机服务" if web_role else "检查飞书回复权限和本机服务")
                if not web_role:
                    self.bot.check_reply_auth(self.bot.client)
                try:
                    out=self.run_model(mid,text,settings,web_role) if web_role else self.run_model(mid,text,settings)
                finally:
                    self.release_engine()
            if self.stopped.is_set():
                raise InterruptedError()
            if web_role:
                with self.lock:
                    self.web_answer=dict(number=self.flow.seq,text=out)
                    self.flow.step("out","正在回传网页")
                    self.flow.finish("done","已返回本机控制台")
                return
            self.flow.step("out","正在发送飞书回复")
            if self.bot.reply(mid,out) is False:
                raise RuntimeError("send")
            self.flow.finish("done","飞书已接收全部回复")
        except Exception as err:
            row=self.flow.read()
            key=row["current"] if row else "server"
            if self.stopped.is_set() and key!="out":
                stopped_msg="已停止"
                if row and row.get("desktop"):
                    stopped_msg=("已停止，未投递。" if key in ("in","server","gate") else
                                 "已停止后续交接。已投递的消息可能仍会执行，请检查桌面。")
                self.flow.finish("stop",stopped_msg)
                if web_role:
                    return
                self.bot.reply(mid,("已切到"+self.switched_to+"，请重新发送问题。") if self.switched_to else stopped_msg)
                return
            if isinstance(err,NativeUnavailable):
                reason="未通过临时会话、只读权限或原生子智能体功能检查。未改用固定角色。"
            elif isinstance(err,InvalidCard):
                reason="协作卡格式无效或过长，已停止，未自动通过。"
            elif isinstance(err,WrongProject) and text.startswith("/native "):
                reason="无法唯一确认专用项目。请核对项目和原绑定。若是首次配对，请先发一条普通问题，收到回答后再试。"
            elif isinstance(err,WrongProject):
                reason="项目、会话或目录不符，已停止。请核对原绑定。"
            elif isinstance(err,WriterBusy):
                label=err.args[0] if err.args else node_info(key)[0]
                reason=f"{label}仍被占用。请在桌面端结束该角色的操作，释放后重新发送。未创建分支。"
            elif isinstance(err,MissingRecord):
                reason="找不到固定会话，请检查是否被归档并恢复原会话。未创建新对话。"
            elif key=="out":
                reason="飞书未确认完整回复，请在助手的聊天记录中查看结果。"
            elif isinstance(err,live.HandoffError):
                reason=str(err)
            elif isinstance(err,live.DifferentHome):
                reason="共享服务数据目录不符或无法核实，未发起任务。"
            elif text.startswith("/native "):
                reason="原生任务未完成，请核对 Codex CLI 版本、登录和额度。未自动重发或切换到固定角色。"
            elif text.startswith("/live "):
                reason="共享接续未完成，未自动重发。请发 /live 检查，并在电脑端核对会话记录。"
            elif row and row.get("desktop"):
                reason="桌面投递或回读未完成，未自动重发。请检查原会话和排队消息。"
            elif isinstance(err,FileNotFoundError):
                reason="找不到 Codex 或工作目录，请检查项目路径。"
            elif isinstance(err,RuntimeError) and err.args and err.args[0] in (
                    "initialize","thread/start","thread/resume","turn/start","No final answer"):
                reason={"initialize":"本机服务初始化失败。","thread/start":"创建会话失败。",
                        "thread/resume":"恢复会话失败，原记录保留。","turn/start":"未能启动本轮任务。",
                        "No final answer":"Codex 未返回完整答案。"}[err.args[0]]
            else:
                reason="本阶段未完成，发「进度」或在网页查看「任务拓扑」。"
            self.flow.finish("fail",reason)
            self.bot.notify("failed")
            if web_role:
                return
            try:
                if key!="out":
                    self.bot.reply(mid,node_info(key)[0]+"失败。"+reason)
            except Exception:
                self.bot.notify("reply_error")
        finally:
            with self.lock:
                self.run_id=""
                self.switched_to=None
                self.phase="空闲"
