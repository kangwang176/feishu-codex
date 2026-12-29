"""Own the single Feishu connection independently of browser tabs."""
import asyncio
import base64
from collections import deque
import io
import secrets
import subprocess
import threading
import time

import qrcode
from lark_oapi.scene import registration
from feishu_codex import vault


MESSAGES={
    "missing":"未找到 Codex CLI，请安装后重启后台",
    "login":"请先登录 Codex，再重启后台",
    "project_error":"专用项目登记失败，请核对目录权限和 CLI 版本",
    "policy":"飞书拒绝签发令牌（21001），请核对企业策略",
    "auth_error":"飞书鉴权失败，请核对应用凭据",
    "error":"连接失败，请检查网络或应用配置后重启后台",
    "checking":"正在检查飞书应用权限","connecting":"正在连接飞书",
    "online":"飞书已连接","offline":"飞书连接中断，正在重连",
    "paired":"已完成飞书配对","save_error":"无法保存配对，请检查文件权限",
    "busy":"开始处理任务","failed":"任务失败，请查看任务拓扑",
    "sent":"飞书回复已发送","reply_error":"回复失败，请检查发消息权限或网络",
}


def qr_image(url):
    out=io.BytesIO()
    qrcode.make(url,box_size=5,border=4).save(out,format="PNG")
    return "data:image/png;base64,"+base64.b64encode(out.getvalue()).decode()


class Runtime:
    def __init__(self,bot):
        self.bot=bot
        self.profile=bot.root/"binding.dpapi"
        self.lock=threading.RLock()
        self.online=self.started=self.closing=self.worker_started=False
        self.scan=None
        self.image=""
        self.log=deque(maxlen=100)
        self.status="等待配置飞书"
        self.codex="待检查"
        self.bot.notify=self.notify
        self.record("后台已启动")

    def record(self,text):
        with self.lock:
            self.log.append(time.strftime("%H:%M:%S")+"  "+text)

    def notify(self,event):
        with self.lock:
            if event not in MESSAGES:
                return
            self.record(MESSAGES[event])
            if event not in ("sent","busy","failed","reply_error","paired"):
                self.status=MESSAGES[event]
            if event=="online":
                self.online=True
            if event in ("missing","login","project_error","error","policy","auth_error","offline"):
                self.online=False
                if not self.worker_started:
                    self.started=False
            if event in ("missing","login","project_error"):
                self.codex=MESSAGES[event]

    def snapshot(self):
        with self.lock:
            return dict(codex=self.codex,detail=self.status,configured=self.profile.exists(),
                        setup=not (self.started or self.profile.exists() or self.closing),
                        scanning=bool(self.scan),qr=self.image,logs=list(self.log)[::-1],
                        pairing=self.online and not self.bot.bridge and not self.profile.exists())

    def pin(self):
        with self.lock:
            if self.snapshot()["pairing"]:
                return {"pin":self.bot.pin}
            raise ValueError("配对码已失效或连接尚未就绪。")

    def restore(self):
        if self.profile.exists():
            try:
                self.start(*vault.load(self.profile))
            except Exception:
                self.status="无法读取绑定，请检查 Windows 用户和凭据文件"
                self.record(self.status)

    def start(self,app,secret,owner=None):
        with self.lock:
            if self.started or self.closing or self.scan or (not owner and self.profile.exists()):
                raise ValueError("已有连接或绑定，请勿重复配置。")
            if not isinstance(app,str) or not app.startswith("cli_") or not isinstance(secret,str) or not secret.strip():
                raise ValueError("请填写 cli_ 开头的应用编号和应用密钥。")
            self.started=True
            self.codex="检查中"
            self.status="正在检查 Codex 登录与项目"
            self.record(self.status)
            threading.Thread(target=self.connect,args=(app.strip(),secret.strip(),owner),daemon=True).start()
            return {}

    def connect(self,app,secret,owner):
        bot=self.bot
        try:
            asyncio.set_event_loop(bot.lark.ws.client.loop)
            exe=bot.codex_path()
            if not exe:
                return self.notify("missing")
            result=subprocess.run([exe,"login","status"],cwd=bot.work,timeout=30,
                capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode:
                return self.notify("login")
            try:
                bot.register_project()
            except Exception:
                return self.notify("project_error")
            self.codex="登录与项目检查通过"
            bot.app,bot.pin=app,"" if owner else secrets.token_hex(8)
            bot.client=bot.lark.Client.builder().app_id(app).app_secret(secret).timeout(15).build()
            self.notify("checking")
            try:
                bot.check_reply_auth(bot.client)
            except bot.ObtainAccessTokenException as err:
                return self.notify(bot.auth_status(err))
            ws=bot.lark.ws.Client(app,secret,event_handler=bot.dispatcher())
            ws.on_reconnecting=lambda:self.notify("offline")
            ws.on_reconnected=lambda:self.notify("online")
            def bind(uid):
                with self.lock:
                    if self.closing:
                        raise RuntimeError()
                    vault.save(self.profile,app,secret,uid)
            with self.lock:
                if self.closing:
                    return
                self.worker_started=True
                threading.Thread(target=bot.worker,args=(owner,bind),daemon=True).start()
            self.notify("connecting")
            ws.start()
        except Exception:
            self.notify("error")

    def cancel(self):
        with self.lock:
            if self.scan:
                self.scan.set()
                self.scan=None
                self.image=""
                self.status="已取消扫码"
            return {}

    def register(self,images):
        with self.lock:
            if not self.snapshot()["setup"] or self.scan:
                raise ValueError("请勿重复创建飞书应用。")
            self.scan=threading.Event()
            self.status="正在获取飞书二维码"
            self.record(self.status)
            threading.Thread(target=self.enroll,args=(self.scan,images),daemon=True).start()
            return {}

    def enroll(self,cancel,images):
        def display(data):
            image=qr_image(data["url"])
            with self.lock:
                if cancel is self.scan:
                    self.image=image
                    self.status="请在飞书中扫码确认创建"
        scopes=["im:message.p2p_msg:readonly","im:message:send_as_bot"]
        if images:
            scopes.append("im:resource")
        try:
            result=registration.register_app(display,source="feishu-codex",create_only=True,
                cancel_event=cancel,addons={"preset":False,"scopes":{"tenant":scopes},
                "events":{"items":{"tenant":["im.message.receive_v1"]}},
                "callbacks":{"items":["card.action.trigger"]}})
            with self.lock:
                if cancel is self.scan and not self.closing:
                    self.scan=None
                    self.image=""
                    self.start(result["client_id"],result["client_secret"])
        except Exception as err:
            with self.lock:
                if not cancel.is_set() and (not self.scan or cancel is self.scan):
                    self.cancel()
                    self.status=("二维码已过期" if isinstance(err,registration.AppExpiredError)
                                 else "扫码未完成，请检查飞书应用列表后重试或手动配置")
                    self.record(self.status)
