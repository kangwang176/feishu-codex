"""Owner-local, explicit agent membership. Never derive a path from a display name."""
import json
import re
import uuid
from pathlib import Path
from feishu_codex.server import MissingRecord, WrongProject

FIXED={"main":"主会话","review":"独立复核"}
LIMIT=4


class Agents:
    def __init__(self,prefix):
        self.prefix=prefix
        self.file=Path(str(prefix)+".agents.json")
        self.members={}
        self.current="main"
        if self.file.exists():
            data=json.loads(self.file.read_text(encoding="utf8"))
            self.members=data["members"]
            self.current=data["current"]
            if self.current not in self.roles:
                raise MissingRecord()

    @property
    def roles(self):
        return {**FIXED,**{k:k for k in self.members}}

    def save(self,members,current):
        tmp=self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(members=members,current=current)),encoding="utf8")
        tmp.replace(self.file)
        self.members,self.current=members,current

    def state(self,name):
        entry=self.members[name]
        path=Path(str(self.prefix)+"-agent-"+str(uuid.UUID(entry["file"])))
        if not path.exists() or path.read_text().strip()!=entry["id"]:
            raise MissingRecord()
        return path

    def describe(self):
        lines=[]
        for k,label in self.roles.items():
            duty=self.members[k]["duty"] if k in self.members else ("调度与汇总" if k=="main" else "独立检查")
            lines.append(("● " if k==self.current else "○ ")+label+" · "+duty)
        return "\n".join(lines)+"\n\n● 是当前私聊对象。发 /switch 名称 切换。\n复核：问题 → 只用主会话和独立复核\n协作：问题 → 全员参与"

    def resolve(self,name):
        for k,label in self.roles.items():
            if name in (k,label):
                return k
        raise ValueError("找不到该智能体，请发 /agents 查看。")

    def manage(self,text,engine,stopped):
        args=text.split(maxsplit=2)
        cmd=args[0]
        if len(args)<2 or (cmd!="/new" and len(args)!=2):
            raise ValueError("用法 /new 名称 可选职责、/switch 名称、/archive 名称")
        name=args[1]
        if cmd=="/switch":
            role=self.resolve(name)
            if role in self.members:
                self.state(role)
            self.save(self.members,role)
            return "当前私聊 · "+self.roles[role]
        if cmd=="/archive":
            role=self.resolve(name)
            if role not in self.members:
                raise ValueError("主会话和独立复核不可归档。")
            sid=self.state(role).read_text().strip()
            if any(p.exists() and p.read_text().strip()==sid for p in
                   (self.prefix,Path(str(self.prefix)+"-review"))):
                raise WrongProject()
            server=engine()
            info=server.rpc("thread/read",threadId=sid,includeTurns=False)["thread"]
            if info["id"]!=sid or Path(info["cwd"]).resolve()!=server.folder:
                raise WrongProject()
            if not server.project_id or info.get("projectId")!=server.project_id:
                raise WrongProject()
            server.rpc("thread/archive",threadId=sid)
            self.save({k:v for k,v in self.members.items() if k!=role},
                      "main" if self.current==role else self.current)
            return "已归档 "+name+"，历史可在 Codex 恢复。当前私聊 · "+self.roles[self.current]
        if cmd!="/new" or not re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9_-]{1,8}",name):
            raise ValueError("名称限 1–8 个汉字、字母、数字、下划线或短横线。")
        if name.casefold() in {k.casefold() for k in (*self.roles,*FIXED.values(),"in","server","gate","out","nodes","preview","links","stop","overview","refresh","飞书审批","飞书私聊","本机服务","结果回传")}:
            raise ValueError("名称已使用或保留，请换一个名字。")
        if len(self.members)>=LIMIT:
            raise ValueError("最多同时启用 4 个自定义智能体，请先归档闲置角色。")
        duty=args[2].strip() if len(args)>2 else "负责"+name+"相关工作"
        if len(duty)>160 or not duty.isprintable():
            raise ValueError("职责请使用 160 字以内的单行文字。")
        server=engine()
        key=str(uuid.uuid4())
        path=Path(str(self.prefix)+"-agent-"+key)
        sid=server.acquire(path,lambda _:None,stopped,manual=True)
        try:
            entry=dict(id=sid,file=key,duty=duty)
            self.save({**self.members,name:entry},name)
            # A real first turn makes the conversation durable and visible in Codex.
            server.turn(sid,"这是新会话的初始化。只回复「就绪」，禁止使用工具和创建子任务。",
                        lambda _:False,lambda _:None,stopped)
            server.rpc("thread/name/set",threadId=sid,name="飞书 · "+name)
            return "已创建并切换到 "+name+"。发「团队」查看名单，发「协作：问题」让全员参与。"
        finally:
            try:
                server.rpc("thread/unsubscribe",threadId=sid)
            except Exception:
                server.close()
