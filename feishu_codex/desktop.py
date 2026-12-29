"""Single Windows background instance. No visible window or browser is required."""
import ctypes as c
from ctypes import wintypes as w
import os
import json
from feishu_codex import local_tls
import queue
import subprocess
import sys
import time
from pathlib import Path

if sys.stdout is None:
    sys.stdout=open(os.devnull,"w",encoding="utf-8")
if sys.stderr is None:
    sys.stderr=sys.stdout

from feishu_codex import bot
from feishu_codex import tray
from feishu_codex.assistant_runtime import Runtime
from feishu_codex.console_web import WebServer,Console,PORT

DEFAULT_ROOT = bot.root


def trial_mode():
    return "--trial" in sys.argv or Path(sys.executable).name.casefold()=="feishucodex-trial.exe"


def message(text,confirm=False):
    flags=0x10000 | (0x124 if confirm else 0x40)  # MB_SETFOREGROUND, default No
    return c.windll.user32.MessageBoxW(None,text,"Feishu Codex · 本机后台",flags)==6


def authorize(name,code):
    return message(f"允许「{name}」长期管理本机助手吗？\n\n"
                   f"请核对网页上的编号  {code}\n\n"
                   "该浏览器将能读取会话、提交任务和管理其他浏览器。"
                   "如果并非你发起或编号不一致，请选否。",True)


def pump():
    msg=w.MSG()
    while tray.USER.PeekMessageW(c.byref(msg),None,0,0,1):
        tray.USER.TranslateMessage(c.byref(msg))
        tray.USER.DispatchMessageW(c.byref(msg))


def acquire(restarting):
    create=tray.api(tray.KERNEL.CreateMutexW,w.HANDLE,c.c_void_p,w.BOOL,w.LPCWSTR)
    close=tray.api(tray.KERNEL.CloseHandle,w.BOOL,w.HANDLE)
    for _ in range(150 if restarting else 1):
        c.set_last_error(0)
        handle=create(None,False,r"Local\FeishuCodexDesktop_v1")
        if not handle:
            raise c.WinError(c.get_last_error())
        if c.get_last_error()!=183:
            return handle  # retained until this process exits
        close(handle)
        if restarting:
            time.sleep(.1)
    return None


def relaunch():
    cmd=[sys.executable]
    if not getattr(sys,"frozen",False):
        cmd.extend(["-m", "feishu_codex.desktop"])
    if trial_mode():
        cmd.append("--trial")
    subprocess.Popen(cmd+["--background","--restart-wait"],
                     env={**os.environ,"PYINSTALLER_RESET_ENVIRONMENT":"1"},
                     creationflags=subprocess.CREATE_NO_WINDOW,close_fds=True)


def serve(runtime,events):
    def finish(action):
        with runtime.lock:
            if runtime.closing:
                raise ValueError("后台正在退出。")
            if action=="restart":
                relaunch()
            elif action=="unbind":
                with web.access.lock:
                    web.access.save({})
                    web.access.pending.clear()
                    runtime.profile.unlink(missing_ok=True)
            runtime.closing=True
            runtime.cancel()
            events.put(action)

    def open_console():
        try:
            web.open()
        except OSError:
            message(f"请在浏览器打开 {web.origin}/")

    def quit_tray():
        try:
            panel.handle("/api/exit",{"confirmed":True})
        except ValueError:
            message("仍有任务在处理，请等任务结束后再退出。")

    trial=trial_mode()
    icon=tray.Tray(open_console,quit_tray,tray.CLASS+".trial" if trial else tray.CLASS)
    panel=Console(bot,lambda:runtime.online,runtime=runtime,request_exit=finish,
                  set_icon=lambda v:events.put("show" if v else "hide"),trial=trial)
    try:
        web=WebServer(panel,port=PORT+1 if trial else PORT,confirm=authorize,
                      tls=local_tls.context(DEFAULT_ROOT),fallback=True)
    except (OSError,ValueError):
        icon.close()
        message("无法启动控制台。请检查 Windows 用户、HTTPS 证书、授权文件和本机网络设置。")
        return 1
    endpoint=bot.root/"console.json"
    try:
        temp=endpoint.with_suffix(".tmp")
        temp.write_text(json.dumps(dict(pid=os.getpid(),url=web.origin+"/")),encoding="utf8")
        temp.replace(endpoint)
        if panel.icon_pref.exists():
            icon.show()
        runtime.restore()
        if "--background" not in sys.argv:
            open_console()
        while True:
            pump()
            icon.dispatch()
            try:
                event=events.get(timeout=.1)
            except queue.Empty:
                continue
            if event=="show":
                icon.show()
            elif event=="hide":
                icon.hide()
            else:
                break
    finally:
        web.close()
        endpoint.unlink(missing_ok=True)
        icon.close()
        if bot.bridge and bot.bridge.server:
            bot.bridge.server.close()
    return 0


def self_test():
    from feishu_codex.verify_desktop import verify
    from feishu_codex.mission import graph_key,render_png
    from feishu_codex.assistant_runtime import qr_image
    from feishu_codex.browser_access import Access
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    from http.client import HTTPConnection
    from unittest.mock import Mock
    assert bot.dispatcher() and bot.codex_path()
    verify()
    assert render_png(graph_key(None)).startswith(b"\x89PNG")
    assert qr_image("offline").startswith("data:image/png;base64,")
    with TemporaryDirectory() as folder:
        root=Path(folder)
        fake=SimpleNamespace(root=root,work=root,bridge=None)
        runtime=Runtime(fake)
        panel=Console(fake,lambda:False,runtime=runtime)
        local=WebServer(panel,port=0)
        try:
            pending=local.access.public("/api/access/request","",{"name":"offline"})
            local.access.decide(next(iter(local.access.pending.values()))["id"],True)
            assert len(Access(root).devices)==1
            for _ in range(2):
                client=HTTPConnection(local.host,timeout=5)
                client.request("POST","/api/state","{}",{"Origin":"http://"+local.host,
                    "Content-Type":"application/json","Authorization":"Bearer "+pending["token"]})
                response=client.getresponse()
                assert response.status==200 and b'"devices"' in response.read()
                client.close()
        finally:
            local.close()
    reopen=Mock()
    icon=tray.Tray(reopen,Mock(),tray.CLASS+".test."+str(os.getpid()))
    try:
        assert not icon.visible and tray.restore_existing(icon.name)
        pump()
        icon.dispatch()
        reopen.assert_called_once_with()
    finally:
        icon.close()
    print("OK: offline checks, QR, hidden Windows launcher")
    return 0


def main():
    tray.USER.SetProcessDPIAware()
    if sys.argv[1:]==["--self-test"]:
        return self_test()
    if sys.argv[1:]==["--enable-https"]:
        if not message("为当前 Windows 用户信任本机 127.0.0.1 的 HTTPS 服务器证书？不会安装通用 CA。重启后需要重新授权浏览器。",True):
            return 1
        try:
            local_tls.enable(bot.root)
        except Exception:
            message("未确认 HTTPS 证书信任，请核对 Windows 提示和证书设置。")
            return 1
        message("HTTPS 已配置。请退出旧后台再启动本版本。")
        return 0
    restarting="--restart-wait" in sys.argv
    mutex=acquire(restarting)
    if not mutex:
        if restarting:
            message("旧后台尚未退出，未重复连接。请稍后双击打开控制台。")
            return 1
        if not tray.restore_existing(tray.CLASS+".trial" if trial_mode() else tray.CLASS):
            message("已有后台运行。如果正在切换正式和试用配置，请在当前网页「连接与设置」中退出后台，再打开所需版本。无需解除绑定。")
        return 0
    try:
        if trial_mode():
            bot.root=DEFAULT_ROOT/"trial"
        bot.prepare_project()
        return serve(Runtime(bot),queue.Queue())
    except OSError:
        message("无法使用专用项目或 Windows 后台入口，请检查目录权限后重试。")
        return 1


if __name__=="__main__":
    raise SystemExit(main())
