"""Owner-scoped workspaces and links to existing desktop conversations."""
import hashlib
import json
import re
import uuid
from copy import deepcopy
from pathlib import Path

from feishu_codex.agents import FIXED, LIMIT
from feishu_codex.server import WrongProject, MissingRecord
from feishu_codex.pipeline import NODES
from feishu_codex.project import checked_folder, validate_name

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
        self.prefix=prefix
        self.file=Path(str(prefix)+".projects.json")
        self.data=json.loads(self.file.read_text(encoding="utf8")) if self.file.exists() else dict(active="",teams={})

    @property
    def active(self):
        return self.data["active"]

    @property
    def dedicated(self):
        return self.data.get("dedicated","")

    @property
    def workspace(self):
        return self.data["owned"][self.dedicated] if self.dedicated else None

    def verify_workspace(self,reader):
        if not self.dedicated:
            return
        item=self.workspace
        rows=[p for p in pages(reader,"project/list") if p["id"]==self.dedicated]
        if (len(rows)!=1 or rows[0].get("name")!=item["name"] or len(rows[0]["roots"])!=1
                or Path(rows[0]["roots"][0]["path"]).resolve(strict=True)!=Path(item["folder"])):
            raise WrongProject()
        reader.expected_project=reader.project_id=self.dedicated

    def choices(self,reader):
        # The picker always uses the bootstrap directory, including during recovery.
        owned=self.data.get("owned",{})
        protected={Path(item["folder"]) for item in owned.values()}
        for pid,p in catalog(reader).items():
            dedicated=pid in owned
            if dedicated:
                if p["folder"]!=owned[pid]["folder"] or p["name"]!=owned[pid]["name"]:
                    continue
            elif Path(p["folder"]) in protected:
                continue
            yield dict(p,token=code("P",pid),dedicated=dedicated)

    def create(self,reader,name):
        name=validate_name(name)
        folder=reader.folder.parent/name
        if any(p["name"].casefold()==name.casefold() for p in self.data.get("owned",{}).values()):
            raise ValueError("本机器人已有同名专用项目。请发「项目列表」按编号切回。")
        for p in pages(reader,"project/list"):
            if ((p.get("name") or "").casefold()==name.casefold()
                    or any(Path(r["path"])==folder for r in p["roots"])):
                raise ValueError("Codex 已登记同名项目或目录。请发「项目列表」选择，或换一个新名字。")
        try:
            folder.mkdir()
        except FileExistsError:
            raise ValueError("同名目录已存在。不会接管或覆盖，请换一个名字。") from None
        try:
            folder=checked_folder(folder)
            entry=reader.create_project(folder)
        except Exception as err:
            raise ValueError("已新建目录，但无法确认 Codex 登记结果。原选择保留，请核对目录和项目列表后再试。") from err
        data=deepcopy(self.data)
        pid=entry["id"]
        if pid in data.get("owned",{}) or pid in data["teams"]:
            raise WrongProject()
        data.setdefault("owned",{})[pid]=dict(folder=str(folder),name=name)
        data.update(dedicated=pid,active="")
        return data

    @property
    def team(self):
        return self.data["teams"][self.active]

    @property
    def title(self):
        if self.active:
            return self.team["name"]+" · "+code("P",self.active)
        return self.workspace["name"] if self.dedicated else DEFAULT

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

    def command(self,reader,text,select):
        cmd,_,arg=text.partition(" ")
        arg=arg.strip()
        data=deepcopy(self.data)
        if cmd=="/projects":
            rows=[p["token"]+" · "+p["name"]+("（专用）" if p["dedicated"] else "（桌面）")
                  for p in self.choices(reader)]
            return "\n".join(["当前 · "+self.title,"default · feishu-codex（专用项目）",*rows,
                              "发「使用项目：P编号」或 /use 唯一项目名。仅列本机单目录项目。"])
        if cmd=="/newproject":
            return select(self.create(reader,arg))
        if cmd=="/use":
            if arg in ("default",DEFAULT):
                data.update(active="",dedicated="")
                return select(data)
            if not arg:
                raise ValueError("用法 /use 项目编号 或 /use 项目名。")
            p=pick([(k,p) for p in self.choices(reader) for k in {p["token"],p["name"]}],arg)
            if p["dedicated"]:
                data.update(active="",dedicated=p["id"])
                return select(data)
            item=data["teams"].setdefault(p["id"],dict(folder=p["folder"],links={},current=""))
            if item["folder"]!=p["folder"]:
                raise WrongProject()
            item["name"]=p["name"]
            data["active"]=p["id"]
            return select(data)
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
