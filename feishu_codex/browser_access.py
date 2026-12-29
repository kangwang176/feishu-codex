"""Per-browser credentials. Keep only DPAPI-encrypted digests on the host."""
import hashlib
import json
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path

from feishu_codex import vault


def digest(header):
    if re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}",header):
        return hashlib.sha256(header.encode()).hexdigest()
    return ""


class Access:
    def __init__(self,root,confirm=None,*,secure=False):
        self.file=root/("browsers-tls.dpapi" if secure else "browsers.dpapi")
        self.lock=threading.RLock()
        self.confirm=confirm
        self.pending={}
        self.prompt=None
        self.next_prompt=0
        self.devices={}
        if self.file.exists():
            self.devices=json.loads(vault.transform(self.file.read_bytes(),decrypt=True))
            if not isinstance(self.devices,dict):
                raise ValueError("Invalid browser store")

    def save(self,devices):
        payload=vault.transform(json.dumps(devices).encode())
        with tempfile.NamedTemporaryFile(dir=self.file.parent,delete=False) as f:
            tmp=Path(f.name)
        try:
            tmp.write_bytes(payload)
            tmp.replace(self.file)
            self.devices=devices
        finally:
            tmp.unlink(missing_ok=True)

    def expire(self):
        now=time.monotonic()
        self.pending={k:v for k,v in self.pending.items() if v["until"]>now}

    def authorized(self,key):
        with self.lock:
            return key in self.devices

    def view(self,key):
        with self.lock:
            self.expire()
            if key not in self.devices:
                raise ValueError("浏览器授权已失效。")
            return dict(devices=[dict(d,current=k==key) for k,d in self.devices.items()],
                        requests=[dict(id=d["id"],name=d["name"],code=d["code"])
                                  for d in self.pending.values()])

    def public(self,path,key,data):
        with self.lock:
            self.expire()
            if key in self.devices:
                return {"authorized":True}
            if path=="/api/access/request":
                if len(self.pending)>=8:
                    raise ValueError("待确认请求过多，请稍后再试。")
                name=data.get("name")
                if not isinstance(name,str) or not re.fullmatch(r"[\w .()（）-]{1,32}",name):
                    raise ValueError("请使用 1 至 32 个字的浏览器名称。")
                token=secrets.token_urlsafe(32)
                key=digest("Bearer "+token)
                self.pending[key]=dict(id=secrets.token_hex(12),name=name,
                    code=f"{secrets.randbelow(1000000):06d}",until=time.monotonic()+180)
                return dict(token=token,code=self.pending[key]["code"])
            entry=self.pending.get(key)
            if path=="/api/access/windows":
                if not entry or not self.confirm:
                    raise ValueError("请先重新申请授权。")
                if self.prompt or time.monotonic()<self.next_prompt:
                    raise ValueError("请检查 Windows 确认窗口，或稍后重试。")
                self.prompt=entry["id"]
                self.next_prompt=time.monotonic()+10
                threading.Thread(target=self.ask,args=(entry,),daemon=True).start()
            return dict(authorized=False,code=entry["code"] if entry else None)

    def ask(self,entry):
        try:
            allow=self.confirm(entry["name"],entry["code"])
            self.decide(entry["id"],allow)
        except (OSError,ValueError):
            pass
        finally:
            with self.lock:
                self.prompt=None

    def decide(self,request_id,allow,actor=None):
        with self.lock:
            self.expire()
            if actor is not None and actor not in self.devices:
                raise ValueError("当前浏览器已被撤销。")
            for key,d in self.pending.items():
                if d["id"]==request_id:
                    if allow:
                        self.save({**self.devices,key:dict(id=d["id"],name=d["name"],
                                  since=time.strftime("%Y-%m-%d %H:%M"))})
                    del self.pending[key]
                    return {}
            raise ValueError("授权请求已处理或过期。")

    def revoke(self,actor,device_id):
        with self.lock:
            devices={k:d for k,d in self.devices.items() if d["id"]!=device_id}
            if actor not in self.devices or len(devices)==len(self.devices):
                raise ValueError("授权已变更，请刷新后再试。")
            self.save(devices)
            return {}
