"""Bound-user model picker. Never accept arbitrary turn options from Feishu."""
import json
import secrets
import time
from threading import RLock

ROLES={"main":"主会话","review":"独立复核"}
LEVELS={"low":"低","medium":"中","high":"高","xhigh":"超高","max":"最大",
        "minimal":"最低","none":"无","ultra":"极高","persistent":"持续"}
USAGE="发送 /model 点选，或 /model main 模型ID 强度、/model review 模型ID 强度。"


class ModelMenu:
    def __init__(self,path,roles=None):
        self.roles=roles or ROLES
        self.path=path
        self.lock=RLock()
        self.selection={}
        self.actions={}
        self.catalog={}
        self.expires=0
        self.token=None
        if path.exists():
            try:
                data=json.loads(path.read_text(encoding="utf8"))
                for role in self.roles:
                    v=data.get(role)
                    if isinstance(v,dict) and all(isinstance(v.get(k),str) and v[k] for k in ("model","effort")):
                        self.selection[role]=dict(model=v["model"],effort=v["effort"])
            except (ValueError,OSError,AttributeError):
                pass

    def update_roles(self,roles):
        with self.lock:
            self.roles=roles
            self.token=None
            self.selection={k:v for k,v in self.selection.items() if k in roles}
            if self.path.exists():
                tmp=self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.selection),encoding="utf8")
                tmp.replace(self.path)

    def snapshot(self):
        with self.lock:
            return {r:v.copy() for r,v in self.selection.items()}

    def describe(self):
        rows=[]
        for role,label in self.roles.items():
            v=self.snapshot().get(role)
            rows.append(label+" · "+(v["model"]+" / "+v["effort"] if v else "沿用会话设置"))
        return "\n".join(rows)

    def _save(self,role,model,effort):
        if role not in self.roles or model not in self.catalog or effort not in self.catalog[model]:
            raise ValueError("不支持该模型或强度。"+USAGE)
        data={**self.selection,role:dict(model=model,effort=effort)}
        tmp=self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data),encoding="utf8")
        tmp.replace(self.path)
        self.selection=data
        self.actions.clear()
        self.token=None
        return self.roles[role]+"已设为 "+model+" / "+effort+"，下一项任务生效。"

    def command(self,server,text,card):
        models={}
        cursor=None
        while True:
            page=server.rpc("model/list",includeHidden=False,limit=100,cursor=cursor)
            for entry in page["data"]:
                levels=[v["reasoningEffort"] for v in entry["supportedReasoningEfforts"]]
                if levels and not entry.get("hidden"):
                    models[entry["model"]]=levels
            cursor=page.get("nextCursor")
            if not cursor:
                break
        if not models:
            raise ValueError("当前账号没有可选模型。")
        with self.lock:
            self.catalog=models
            self.token=None
            args=text.split()
            role=args[1] if len(args)>1 else None
            if role and role not in self.roles:
                raise ValueError(USAGE)
            if args[0]=="/effort":
                if len(args)!=3 or role not in self.selection:
                    raise ValueError("先用 /model 选择模型，再发送 /effort main high 或 /effort review medium。")
                return self._save(role,self.selection[role]["model"],args[2])
            if len(args)==4:
                return self._save(role,args[2],args[3])
            if len(args)>2:
                raise ValueError(USAGE)
            return self._page(card,role)

    def _page(self,card,role=None,model=None,offset=0):
        self.token=secrets.token_urlsafe(20)
        self.expires=time.monotonic()+300
        self.actions={}
        choices=[]
        if not role:
            title="选择要设置的会话"
            choices=[(label,(r,None,0,None)) for r,label in self.roles.items()]
        else:
            title=self.roles[role]+" · "+("选择模型" if not model else model+" · 选择推理强度")
            options=self.catalog[model] if model else list(self.catalog)
            for item in options[offset:offset+6]:
                label=LEVELS.get(item,item)+" · "+item if model and item in LEVELS else item
                choices.append((label,(role,model,0,item) if model else (role,item,0,None)))
            if offset:
                choices.append(("上一页",(role,model,offset-6,None)))
            if offset+6<len(options):
                choices.append(("下一页",(role,model,offset+6,None)))
            choices.append(("返回",(role if model else None,None,0,None)))
        body=card(title,self.describe()+"\n\n选择强度后保存，下一项任务生效。5 分钟有效。")
        for i,(label,action) in enumerate(choices):
            self.actions[str(i)]=action
            if i%2==0:
                body["elements"].append(dict(tag="action",actions=[]))
            body["elements"][-1]["actions"].append(dict(tag="button",type="default",
                text={"tag":"plain_text","content":label},value=dict(menu=self.token,option=str(i))))
        return body

    def click(self,value,card):
        with self.lock:
            key=value.get("option")
            if (not self.token or self.token!=value.get("menu") or time.monotonic()>=self.expires
                or not isinstance(key,str) or key not in self.actions):
                raise ValueError("设置卡已失效，请重新发送 /model。")
            role,model,offset,effort=self.actions[key]
            if effort:
                return self._save(role,model,effort)
            return self._page(card,role,model,offset)
