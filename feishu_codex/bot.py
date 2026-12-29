import getpass, json, queue, secrets, shutil, subprocess, threading, uuid, sys, tempfile, os
from pathlib import Path
import lark_oapi as lark
from lark_oapi.core.log import logger as sdk_logger
from lark_oapi.core.token.manager import TokenManager
from lark_oapi.core.exception import ObtainAccessTokenException
from lark_oapi.api.im.v1 import ReplyMessageRequest, ReplyMessageRequestBody

from feishu_codex.project import ensure_project, project_folder, validate_name

root = Path(os.environ["LOCALAPPDATA"]) / "FeishuCodex"
work = project_folder()

def prepare_project():
    global work
    work = ensure_project()
    root.mkdir(parents=True, exist_ok=True)
    return work

def register_project():
    server=Server(codex_path(),work)
    try:
        return server.register_project()
    finally:
        server.close()
jobs = queue.Queue()
seen = set()
notify = lambda status: None

def check_reply_auth(client):
    # A working WebSocket does not imply permission to call the messaging API.
    if not TokenManager.get_self_tenant_token(client.config):
        raise RuntimeError("No tenant token")

def auth_status(error):
    return "policy" if str(error.code) == "21001" else "auth_error"

def codex_path():
    local = Path.home() / "AppData" / "Local" / "Programs" / "OpenAI" / "Codex" / "bin" / "codex.exe"
    return (str(local) if local.is_file() else
            shutil.which("codex.exe") or shutil.which("codex") or
            shutil.which("codex.cmd", path=str(Path.home() / "AppData" / "Roaming" / "npm")))

def safe_log(record):
    # The SDK includes a signed WebSocket URL in its default connection log.
    message = record.getMessage()
    if "wss://" in message or "access_key=" in message or "ticket=" in message:
        if "disconnected" in message:
            record.msg = "Feishu disconnected"
            notify("offline")
        elif "connected to " in message:
            record.msg = "Feishu connected"
            notify("online")
        else:
            record.msg = "Feishu connection details hidden"
        record.args = ()
        record.exc_info = record.exc_text = None
    return True

sdk_logger.addFilter(safe_log)

from feishu_codex.bridge import Bridge, feedback
from feishu_codex.shortcuts import WELCOME
from feishu_codex.server import Server
bridge = None
client = None

def on_card(data):
    try:
        ev = data.event
        if bridge:
            return bridge.callback(ev.operator.open_id,ev.action.value or {})
    except Exception:
        pass
    return feedback("操作无效，请检查配对")

def dispatcher():
    return (lark.EventDispatcherHandler.builder("", "")
            .register_p2_im_message_receive_v1(receive)
            .register_p2_card_action_trigger(on_card).build())

def reply(mid, text):
    for i in range(0,len(text),2400):
        body = ReplyMessageRequestBody.builder().msg_type("text").content(
            json.dumps({"text":text[i:i+2400]}, ensure_ascii=False)).build()
        req = ReplyMessageRequest.builder().message_id(mid).request_body(body).build()
        result = client.im.v1.message.reply(req)
        if not result.success():
            notify("reply_error")
            print("飞书回复失败", result.code)
            return False
    else:
        notify("sent")
        return True

def receive(data):
    e = data.event
    m = e.message
    if e.sender.sender_type != "user" or m.chat_type != "p2p" or m.message_type != "text":
        return
    uid = e.sender.sender_id.open_id
    if uid and m.message_id not in seen:
        seen.add(m.message_id)
        jobs.put((uid, m.message_id, json.loads(m.content)["text"].strip()))

def display_name(value):
    if not isinstance(value,str):
        return ""
    return "".join(c for c in value if c.isprintable()).strip()[:100]


def suggest_project(target):
    # Display names need not be valid Windows folder names. Never turn them into paths.
    try:
        import asyncio
        from lark_oapi.channel.bot_identity import fetch_bot_identity
        identity=asyncio.run(fetch_bot_identity(client.config))
        if identity and identity.app_id==app:
            with target.lock:
                target.robot_name=display_name(identity.name)
                target.suggestion=validate_name(identity.name)
    except Exception:
        pass
    # Optional tenant information. Never request additional scopes or block pairing.
    try:
        from lark_oapi.api.tenant.v2 import QueryTenantRequest
        result=client.tenant.v2.tenant.query(QueryTenantRequest.builder().build())
        if result.success():
            with target.lock:
                target.organization=display_name(result.data.tenant.name)
    except Exception:
        pass

def paired_bridge(owner):
    target=Bridge(sys.modules[__name__],owner)
    if client is not None:
        threading.Thread(target=suggest_project,args=(target,),daemon=True).start()
    return target

def worker(owner=None, bind=None):
    global bridge
    bridge = paired_bridge(owner) if owner else None
    while True:
        uid, mid, text = jobs.get()
        try:
            if owner is None and uid and pin and text == pin:
                if bind is not None:
                    try:
                        bind(uid)
                    except Exception:
                        notify("save_error")
                        continue
                owner = uid
                bridge = paired_bridge(uid)
                notify("paired")
                reply(mid, WELCOME.replace("配对成功。","配对成功。当前项目 · "+bridge.projects.title+"\n",1))
            elif owner == uid and text and text != pin:
                bridge.submit(mid,text)
        except ObtainAccessTokenException as err:
            notify(auth_status(err))
            print("Feishu token error",err.code)
        except Exception as err:
            notify("reply_error")
            print("处理失败", type(err).__name__)

def check(live=False):
    handler = dispatcher()
    assert handler is not None
    exe = codex_path()
    if not exe:
        raise SystemExit("Codex CLI missing. See README.md")
    subprocess.run([exe, "--version"], check=True, timeout=30)
    if subprocess.run([exe,"login","status"], timeout=30).returncode:
        raise SystemExit("Run codex login, then retry.")
    register_project()
    print("OK: Codex CLI + login + Feishu SDK (offline check only)")
    if live:
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "test"
            word = secrets.token_hex(6)
            engine=Server(exe,work)
            try:
                engine.ask("记住暗号 "+word+"，仅回复 OK，不调用工具。",state)
                if word not in engine.ask("上轮的暗号是什么？仅回复暗号，不调用工具。",state):
                    raise SystemExit("Session resume failed")
                assert len(engine.history(state.read_text())) >= 4
                print("OK: App Server + resume + history")
            finally:
                engine.close()

if __name__ == "__main__":
    try:
        print("Codex project:",prepare_project())
    except OSError:
        raise SystemExit("无法使用固定项目目录，请检查磁盘和权限："+str(project_folder()))
    if sys.argv[1:] in (["--check"], ["--smoke"]):
        check("--smoke" in sys.argv)
        sys.exit(0)
    if not sys.stdin.isatty():
        raise SystemExit("Please run scripts/start.cmd in an interactive terminal.")
    register_project()
    app = input("App ID: ").strip()
    secret = getpass.getpass("App Secret (hidden): ").strip()
    if not app or not secret:
        raise SystemExit("缺少应用凭据")
    client = lark.Client.builder().app_id(app).app_secret(secret).timeout(15).build()
    try:
        check_reply_auth(client)
    except ObtainAccessTokenException as err:
        raise SystemExit(f"Feishu token error {err.code}. See README.md") from None
    handler = dispatcher()
    pin = secrets.token_hex(8)
    print("仅发给自己的飞书机器人，切勿粘贴到其他聊天或截图中。配对码", pin)
    threading.Thread(target=worker, daemon=True).start()
    lark.ws.Client(app, secret, event_handler=handler).start()
