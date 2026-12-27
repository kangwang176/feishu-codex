import getpass, json, queue, secrets, shutil, subprocess, threading, uuid, sys, tempfile, os
from pathlib import Path
import lark_oapi as lark
from lark_oapi.core.log import logger as sdk_logger
from lark_oapi.core.token.manager import TokenManager
from lark_oapi.core.exception import ObtainAccessTokenException
from lark_oapi.api.im.v1 import ReplyMessageRequest, ReplyMessageRequestBody

root = (Path(os.environ["LOCALAPPDATA"]) / "FeishuCodex"
        if getattr(sys, "frozen", False) else Path(__file__).resolve().parent)
work = root / "work"
work.mkdir(parents=True, exist_ok=True)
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

def ask(prompt, state):
    cmd = [codex_path(), "exec", "--sandbox", "read-only",
           "--skip-git-repo-check", "--json"]
    sid = state.read_text().strip() if state.exists() else None
    if sid:
        cmd += ["resume", str(uuid.UUID(sid))]
    p = subprocess.run(cmd + ["-"], cwd=work, capture_output=True, timeout=240,
                       creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),
                       input=("仅做文字问答，不调用工具，不读取文件。\n" + prompt).encode())
    answer = ""
    for line in p.stdout.splitlines():
        event = json.loads(line)
        if event["type"] == "thread.started":
            current = str(uuid.UUID(event["thread_id"]))
            if sid and current != sid:
                raise ValueError("session mismatch")
            state.write_text(current)
        if event["type"] == "item.completed":
            item = event["item"]
            if item["type"] == "agent_message" and item.get("phase") in (None, "final_answer"):
                answer = item["text"]
    if p.returncode or not answer:
        raise RuntimeError("Codex failed")
    return answer

def reply(mid, text):
    for i in range(0,len(text),2400):
        body = ReplyMessageRequestBody.builder().msg_type("text").content(
            json.dumps({"text":text[i:i+2400]}, ensure_ascii=False)).build()
        req = ReplyMessageRequest.builder().message_id(mid).request_body(body).build()
        result = client.im.v1.message.reply(req)
        if not result.success():
            notify("reply_error")
            print("飞书回复失败", result.code)
            break
    else:
        notify("sent")

def receive(data):
    e = data.event
    m = e.message
    if e.sender.sender_type != "user" or m.chat_type != "p2p" or m.message_type != "text":
        return
    uid = e.sender.sender_id.open_id
    if uid and m.message_id not in seen:
        seen.add(m.message_id)
        jobs.put((uid, m.message_id, json.loads(m.content)["text"].strip()))

def worker(owner=None, bind=None):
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
                notify("paired")
                reply(mid, "配对成功，可以开始对话。")
            elif owner == uid and text and text != pin:
                check_reply_auth(client)
                state = root / (".session-" + uuid.uuid5(uuid.NAMESPACE_URL, app + uid).hex)
                try:
                    notify("busy")
                    answer = ask(text, state)
                    notify("paired")
                except Exception as err:
                    notify("failed")
                    print("Codex", type(err).__name__)
                    answer = "本次无法获取回复，请在电脑上检查 Codex 登录和网络。"
                reply(mid, answer)
        except ObtainAccessTokenException as err:
            notify(auth_status(err))
            print("Feishu token error",err.code)
        except Exception as err:
            notify("reply_error")
            print("处理失败", type(err).__name__)

def check(live=False):
    handler = lark.EventDispatcherHandler.builder("", "").register_p2_im_message_receive_v1(receive).build()
    assert handler is not None
    exe = codex_path()
    if not exe:
        raise SystemExit("Codex CLI missing. See README.md")
    subprocess.run([exe, "--version"], check=True, timeout=30)
    if subprocess.run([exe,"login","status"], timeout=30).returncode:
        raise SystemExit("Run codex login, then retry.")
    print("OK: Codex CLI + login + Feishu SDK (offline check only)")
    if live:
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "test"
            word = secrets.token_hex(6)
            ask("记住暗号 " + word + "，仅回复 OK。", state)
            if word not in ask("上轮的暗号是什么？仅回复暗号。", state):
                raise SystemExit("Session resume failed")
            print("OK: two-turn Codex session")

if __name__ == "__main__":
    if sys.argv[1:] in (["--check"], ["--smoke"]):
        check("--smoke" in sys.argv)
        sys.exit(0)
    if not sys.stdin.isatty():
        raise SystemExit("Please run start.cmd in an interactive terminal.")
    app = input("App ID: ").strip()
    secret = getpass.getpass("App Secret (hidden): ").strip()
    if not app or not secret:
        raise SystemExit("缺少应用凭据")
    client = lark.Client.builder().app_id(app).app_secret(secret).timeout(15).build()
    try:
        check_reply_auth(client)
    except ObtainAccessTokenException as err:
        raise SystemExit(f"Feishu token error {err.code}. See README.md") from None
    handler = lark.EventDispatcherHandler.builder("", "").register_p2_im_message_receive_v1(receive).build()
    pin = secrets.token_hex(8)
    print("仅发给自己的飞书机器人，切勿粘贴到其他聊天或截图中。配对码", pin)
    threading.Thread(target=worker, daemon=True).start()
    lark.ws.Client(app, secret, event_handler=handler).start()
