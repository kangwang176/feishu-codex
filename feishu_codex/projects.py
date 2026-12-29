"""Owner-scoped links to existing desktop conversations. Never resume or reassign."""
import hashlib
import json
import re
import uuid
from copy import deepcopy
from pathlib import Path

from feishu_codex.agents import FIXED, LIMIT
from feishu_codex.server import WrongProject, MissingRecord
from feishu_codex.pipeline import NODES

DEFAULT="feishu-codex"


def code(kind,identity):
    return kind+hashlib.sha256(identity.encode()).hexdigest()[:10]


def label(value):
    return "".join(c for c in (value or "") if c.isprintable()).strip()[:60]


def pages(reader,method,**kwargs):
    cursor=None
    for _ in range(32):
        page=reader.rpc(method,limit=100,cursor=cursor,**kwargs)
        yield from page["data"]
        cursor=page.get("nextCursor")
        if not cursor:
            return
    raise ValueError("项目或会话列表过长，未能完整核对。")


def catalog(reader):
    result={}
    for p in pages(reader,"project/list"):
        if len(p["roots"])!=1:
            continue
        root=Path(p["roots"][0]["path"])
        if not root.is_absolute() or root.drive.startswith("\\\\"):
            continue
        try:
            folder=root.resolve(strict=True)
            if folder==reader.folder or not folder.is_dir():
                continue
        except (OSError,RuntimeError):
            continue
        key=p["id"]
        result[key]=dict(id=key,folder=str(folder),root=str(root),name=label(p.get("name") or root.name))
    return result


def pick(items,query):
    matches=[x for token,x in items if token==query]
    if len(matches)!=1:
        raise ValueError("未找到唯一匹配，请使用列表中的编号。")
    return matches[0]


def suitable(t,p,unique):
    return (not t.get("ephemeral") and not t.get("parentThreadId") and not t.get("attachedToThreadId")
            and t.get("source") in ("vscode","cli","appServer")
            and bool(t.get("cwd")) and Path(t["cwd"]).resolve()==Path(p["folder"])
            and "projectId" in t and (t["projectId"]==p["id"] or (unique and t["projectId"] is None)))


def threads(reader,p,unique,ids=None):
    # Explicit account + index filters also find sidebar-created, unassigned threads.
    filters=dict(archived=False,currentAccountOnly=True,useStateDbOnly=True,sourceKinds=["vscode","cli","appServer"])
    if ids is not None:
        filters.update(includedThreadIds=ids)
    else:
        filters.update(cwd=list(dict.fromkeys([p["root"],p["folder"]])))
    for t in pages(reader,"thread/list",**filters):
        if suitable(t,p,unique):
            yield t


class Projects:
    def __init__(self,prefix):
        self.file=Path(str(prefix)+".projects.json")
        self.data=json.loads(self.file.read_text(encoding="utf8")) if self.file.exists() else dict(active="",teams={})

    @property
    def active(self):
        return self.data["active"]

    @property
    def team(self):
        return self.data["teams"][self.active]

    @property
    def title(self):
        return self.team["name"]+" · "+code("P",self.active) if self.active else DEFAULT

    @property
    def roles(self):
        return {k:FIXED.get(k,k) for k in self.team["links"]}

    @property
    def current(self):
        return self.team["current"]

    @property
    def members(self):
        return {k:{"duty":"按本次分工进行文字分析"} for k in self.roles if k not in FIXED}

    def save(self,data):
        tmp=self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data,ensure_ascii=False),encoding="utf8")
        tmp.replace(self.file)
        self.data=data

    def describe(self):
        rows=[self.title+" · 桌面队列"]
        for k,name in self.roles.items():
            link=self.team["links"][k]
            rows.append(("● " if k==self.current else "○ ")+name+" · "+link["title"]+" · "+code("S",link["id"]))
        return "\n".join(rows)+("\n/switch 角色名 切换。发「复核：问题」用主会话和独立复核，发「协作：问题」让全员参与。" if self.roles else "\n尚未绑定。发 /sessions 查看。")

    def verify(self,reader):
        projects=catalog(reader)
        p=projects.get(self.active)
        if not p or p["folder"]!=self.team["folder"] or p["name"]!=self.team["name"]:
            raise WrongProject()
        return p,sum(Path(x["folder"])==Path(p["folder"]) for x in projects.values())==1

    def check(self,reader,role,sid,info):
        if not self.file.exists() or json.loads(self.file.read_text(encoding="utf8"))!=self.data:
            raise MissingRecord()
        p,unique=self.verify(reader)
        link=self.team["links"][role]
        if (link["id"]!=sid or info["id"]!=sid or not suitable(info,p,unique)
                or info["projectId"]!=link["projectId"]):
            raise WrongProject()
        found=list(threads(reader,p,unique,[sid]))
        if len(found)!=1 or found[0]["id"]!=sid or found[0]["projectId"]!=link["projectId"]:
            raise WrongProject()

    def command(self,reader,text):
        cmd,_,arg=text.partition(" ")
        arg=arg.strip()
        data=deepcopy(self.data)
        if cmd=="/projects":
            rows=[code("P",p["id"])+" · "+p["name"] for p in catalog(reader).values()]
            return "\n".join(["当前 · "+self.title,"default · feishu-codex（专用项目）",*rows,
                              "发 /use 项目编号 或 /use 唯一项目名。只列其他本机单目录项目。"])
        if cmd=="/use":
            if arg in ("default",DEFAULT):
                data["active"]=""
                self.save(data)
                return "已回到 feishu-codex，沿用原团队。"
            if not arg:
                raise ValueError("用法 /use 项目编号 或 /use 项目名。")
            projects=catalog(reader)
            p=pick([(k,p) for p in projects.values() for k in {code("P",p["id"]),p["name"]}],arg)
            item=data["teams"].setdefault(p["id"],dict(folder=p["folder"],links={},current=""))
            if item["folder"]!=p["folder"]:
                raise WrongProject()
            item["name"]=p["name"]
            data["active"]=p["id"]
            self.save(data)
            return "已切换 · "+self.describe()+"\n只接续已绑定的桌面会话。发 /use default 返回原团队。"
        if not self.active:
            raise ValueError("专用项目保留原绑定。先用 /projects 和 /use 选择其他项目。")
        team=data["teams"][self.active]
        links=team["links"]
        if cmd in ("/unlink","/switch"):
            role=pick([(name,k) for k,name in self.roles.items()],arg)
            if cmd=="/unlink":
                del links[role]
                if team["current"]==role:
                    team["current"]=""
            else:
                team["current"]=role
            self.save(data)
            return ("已解除本机绑定，原会话保留。\n" if cmd=="/unlink" else "")+self.describe()
        p,unique=self.verify(reader)
        rows=list(threads(reader,p,unique))
        if cmd=="/sessions":
            rows=[t for t in rows if arg in label(t.get("name"))]
            lines=[]
            for t in rows[:20]:
                role=next((self.roles[k] for k,v in links.items() if v["id"]==t["id"]),"未绑定")
                lines.append(f'{code("S",t["id"])} · {label(t.get("name")) or "未命名"} · {role}')
            return "\n".join([self.title+f" · {len(rows)} 个匹配（最多显示 20 个）",*lines,
                          "/sessions 标题关键词 筛选。用 /bind 主会话 S编号 或 /bind 独立复核 S编号。"])
        if cmd!="/bind" or len(arg.split())!=2:
            raise ValueError("用法 /bind 主会话 S编号、/bind 独立复核 S编号 或 /bind 自定义名 S编号。")
        name,token=arg.split()
        role={v:k for k,v in FIXED.items()}.get(name,name)
        if (name not in FIXED.values() and (not re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9_-]{1,8}",name)
                or name.casefold() in {*NODES,"nodes","links","preview","overview","refresh","stop"}
                or len(self.members)>=LIMIT)):
            raise ValueError("请用 1–8 字的非保留角色名，最多 4 名自定义成员。")
        t=pick([(code("S",t["id"]),t) for t in rows],token)
        sid=str(uuid.UUID(t["id"]))
        if any(k.casefold()==role.casefold() or v["id"]==sid for k,v in links.items()):
            raise ValueError("角色或会话已绑定。先发 /agents 核对，需要更换时发 /unlink 角色名。")
        info=reader.rpc("thread/read",threadId=sid,includeTurns=False)["thread"]
        if info["id"]!=sid or not suitable(info,p,unique) or info["projectId"]!=t["projectId"]:
            raise WrongProject()
        links[role]=dict(id=sid,title=label(t.get("name")) or "未命名",projectId=t["projectId"])
        if not team["current"] or role=="main":
            team["current"]=role
        self.save(data)
        return "已绑定 · "+self.describe()
