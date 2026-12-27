"""Windows desktop entry point. Keep all Tk calls on the main thread."""
import sys, os, threading, queue, secrets, subprocess, ctypes
import tkinter as tk
from tkinter import messagebox
from PIL import Image, ImageTk

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = sys.stdout

import webbrowser, time, asyncio
import bot
import vault
import tray
from console_web import WebServer, Console
from pathlib import Path
from topology import Topology

profile = Path(os.environ["LOCALAPPDATA"]) / "FeishuCodex" / "binding.dpapi"
lock = threading.Lock()
closing = False
web = None

events = queue.Queue()
bot.notify = events.put
smoke = sys.argv[1:] == ["--self-test"]

def dispatcher():
    return bot.dispatcher()

def run(app, secret, owner):
    try:
        asyncio.set_event_loop(bot.lark.ws.client.loop)
        exe = bot.codex_path()
        if not exe:
            events.put("missing")
            return
        result = subprocess.run([exe, "login", "status"], cwd=bot.work, timeout=30,
                                capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            events.put("login")
            return
        try:
            bot.register_project()
        except Exception:
            events.put("project_error")
            return
        bot.app, bot.pin = app, "" if owner else secrets.token_hex(8)
        bot.client = bot.lark.Client.builder().app_id(app).app_secret(secret).timeout(15).build()
        events.put("checking")
        try:
            bot.check_reply_auth(bot.client)
        except bot.ObtainAccessTokenException as err:
            events.put(bot.auth_status(err))
            return
        ws = bot.lark.ws.Client(app, secret, event_handler=dispatcher())
        ws.on_reconnecting = lambda: events.put("offline")
        ws.on_reconnected = lambda: events.put("online")
        def bind(uid):
            with lock:
                if closing:
                    raise RuntimeError()
                profile.parent.mkdir(parents=True, exist_ok=True)
                vault.save(profile, app, secret, uid)
        threading.Thread(target=bot.worker, args=(owner, bind), daemon=True).start()
        events.put("connecting")
        ws.start()
    except Exception:
        events.put("error")

ctypes.windll.user32.SetProcessDPIAware()
win = tk.Tk()
win.withdraw()
win.iconbitmap(default=str(tray.ICON))
window_icons = tray.window_icons(win)
win.title("飞书助手 · Feishu Codex 4.0 Alpha 3")
win.resizable(False, False)
scale = win.winfo_fpixels("1i") / 96
def px(n):
    return round(n * scale)

navy, blue, muted, green = "#142744", "#2256D0", "#526783", "#08785D"
paper, pale, white = "#F2F5FB", "#E7EEFF", "#FFFFFF"
font = "Microsoft YaHei UI"
win.configure(bg=paper)
paired, copied, online = False, False, False
app_name = ""
last_reply = "等待第一条消息"
secret_visible = False
notification = None
icon_enabled = smoke or (bot.root/"tray.enabled").exists()
hidden_windows = []
was_zoomed = False

def box(parent, bg=white, x=0, y=0):
    return tk.Frame(parent,bg=bg,padx=px(x),pady=px(y))

def text(parent, value, size=10, color=navy, bold=False, **kw):
    return tk.Label(parent,text=value,fg=color,bg=parent["bg"],anchor="w",justify="left",
                    font=(font,size,"bold" if bold else "normal"),**kw)

def line(parent, value, size=10, color=navy, bold=False, gap=0):
    label = text(parent,value,size,color,bold,wraplength=px(450))
    label.pack(fill="x",pady=(px(gap),0))
    return label

def button(parent, title, callback, primary=False):
    return tk.Button(parent,text=title,command=callback,relief="flat",bd=0,
        cursor="hand2",bg=blue if primary else pale,fg=white if primary else blue,
        font=(font,10,"bold"),activebackground="#153FA8",activeforeground=white,
        padx=px(12),pady=px(8),disabledforeground="#B9C9E9")

def link(parent, title, callback):
    return tk.Button(parent,text=title,command=callback,bg=parent["bg"],fg=blue,
                     cursor="hand2",font=(font,9),relief="flat",bd=0,
                     activebackground=parent["bg"],activeforeground=navy)

def portal():
    webbrowser.open("https://open.feishu.cn/app")

def help_user():
    messagebox.showinfo("第一次使用", "1. 在飞书开发者后台创建自建应用，添加机器人。\n\n"
        "2. 开通「读取用户发给机器人的单聊消息」和「以应用的身份发消息」。图形拓扑还需「获取与上传图片或文件资源」。\n\n"
        "3. 复制「凭证与基础信息」里的两项凭据到本窗口，点击连接。\n\n"
        "4. 在「事件与回调」保存长连接，添加「接收消息」，只向本人发布。\n\n"
        "5. 去飞书私聊机器人，发送本机显示的配对码。")

def clear_pin():
    global copied
    if copied:
        try:
            if win.clipboard_get() == bot.pin:
                win.clipboard_clear()
        except tk.TclError:
            pass
        copied = False

def restore_window():
    if closing:
        return
    win.deiconify()
    if was_zoomed and monitor and monitor.win.winfo_manager():
        win.state("zoomed")
    win.lift()
    for child in hidden_windows:
        if child.winfo_exists():
            child.deiconify()
    hidden_windows.clear()
    win.focus_force()

def to_tray():
    global was_zoomed
    if closing or win.state()=="withdrawn":
        return
    if not notification or (icon_enabled and not notification.show() and not web):
        status.configure(text="后台入口不可用，已改为最小化到任务栏。",fg=muted)
        win.iconify()
        return
    was_zoomed=win.state()=="zoomed"
    for child in win.winfo_children():
        if isinstance(child,tk.Toplevel) and child.state()!="withdrawn":
            hidden_windows.append(child)
            child.withdraw()
    win.withdraw()

def open_console():
    if web:
        try:
            web.open()
            return
        except OSError:
            pass
    restore_window()
    status.configure(text="网页控制台不可用，已打开本机窗口。",fg=muted)

def install_tray():
    global notification
    try:
        name=tray.CLASS+(".test."+str(os.getpid()) if smoke else "")
        notification=tray.Tray(restore_window,exit_app,name)
        if icon_enabled:
            notification.show()
        if not smoke:
            win.after(3000,retry_tray)
    except OSError:
        notification=None

def retry_tray():
    if not closing and notification:
        if icon_enabled and not notification.visible:
            notification.show()
        win.after(15000,retry_tray)


def close():
    global closing
    with lock:
        closing = True
    if notification:
        notification.close()
    if web:
        web.close()
    clear_pin()
    if bot.bridge:
        bot.bridge.stop()
        server = bot.bridge.server
        if server:
            server.close()
    win.destroy()
    for handle in window_icons:
        tray.destroy_icon(handle)

def exit_app():
    if bot.bridge and (bot.bridge.run_id or bot.bridge.managing):
        restore_window()
        if not messagebox.askyesno("退出助手","仍有任务在处理。要停止任务并退出助手吗？",default="no"):
            return
    close()

def reset():
    global closing
    if not messagebox.askyesno("解除绑定","清除本机保存的飞书凭据和绑定并退出？\n下次打开需要重新配对。Codex 对话记录会保留。"):
        return
    with lock:
        try:
            profile.unlink(missing_ok=True)
        except OSError:
            messagebox.showerror("无法解除绑定","请检查本机文件权限。")
            return
        closing = True
    close()

win.protocol("WM_DELETE_WINDOW",to_tray)
dashboard=box(win,paper)
dashboard.pack(fill="both",expand=True)
header = box(dashboard,navy,22,15)
header.pack(fill="x")
with Image.open(tray.ICON.with_suffix(".png")) as artwork:
    logo_image=ImageTk.PhotoImage(artwork.resize((px(38),px(38)),Image.Resampling.LANCZOS))
logo = tk.Label(header,image=logo_image,bd=0,highlightthickness=0,bg=navy)
logo.pack(side="left",padx=(0,px(10)))
text(header,"Feishu Codex  4.0 Alpha 3",14,white,True).pack(side="left")
badge = text(header,"●  未连接",10,"#CAD6F4",True)
badge.pack(side="right")
strip = box(dashboard,paper,22,14)
strip.pack(fill="x")
steps = []
for i, name in enumerate(("连接飞书","手机配对","开始对话")):
    if i:
        text(strip,"  ───  ",9,"#9EB2CF").pack(side="left",expand=True)
    label = text(strip,str(i+1)+"   "+name,10,muted,True)
    label.pack(side="left",expand=True)
    steps.append(label)
card = box(dashboard,white,24,19)
card.pack(fill="both",expand=True,padx=px(20))
card.grid_columnconfigure(0,minsize=px(450),weight=1)
pages = [box(card) for _ in range(3)]
for page in pages:
    page.grid(row=0,column=0,sticky="nsew")

def show(index):
    pages[index].tkraise()
    for i, label in enumerate(steps):
        label.configure(fg=blue if i==index else green if i<index else muted)

def field(parent, title, mask=False):
    line(parent,title,10,navy,True,10)
    outer=box(parent,"#CAD5E7",1,1)
    outer.pack(fill="x",pady=(px(4),0))
    inside=box(outer,"#F9FBFF",8,4)
    inside.pack(fill="x")
    entry=tk.Entry(inside,bd=0,relief="flat",font=("Consolas",11),bg=inside["bg"],
                   fg=navy,show="●" if mask else "",width=28)
    entry.pack(side="left",fill="x",expand=True,ipady=px(5))
    if mask:
        def toggle():
            entry.configure(show="" if entry["show"] else "●")
            reveal.configure(text="显示" if entry["show"] else "隐藏")
        reveal=link(inside,"显示",toggle)
        reveal.pack(side="right")
    return entry

setup, pair, home = pages
line(setup,"连接你的飞书机器人",16,navy,True)
line(setup,"在飞书开发者后台选择应用，打开「凭证与基础信息」。",10,muted,gap=4)
link(setup,"打开飞书开发者后台 ↗",portal).pack(anchor="w")
ident = field(setup,"应用编号   App ID")
key = field(setup,"应用密钥   App Secret",True)
line(setup,"首次配对后，Windows 会为当前用户加密保存凭据。",9,muted,gap=10)

def connect(saved=None):
    global paired, app_name
    app, secret, owner = saved or (ident.get().strip(),key.get().strip(),None)
    if not app.startswith("cli_") or not secret:
        status.configure(text="请填写 cli_ 开头的应用编号和应用密钥。",fg="#AC3F26")
        return
    paired, app_name = bool(owner),app
    key.delete(0,"end")
    for item in (ident,key,start):
        item.configure(state="disabled")
    if paired:
        show(2)
        home_title.configure(text="正在恢复上次连接…")
        identity.configure(text="已绑定本人  ·  应用尾号 "+app[-4:])
    status.configure(text="正在检查这台电脑的 Codex 登录状态…",fg=blue)
    badge.configure(text="●  连接中")
    threading.Thread(target=run,args=(app,secret,owner),daemon=True).start()

start=button(setup,"连接飞书",connect,True)
start.pack(fill="x",pady=(px(12),0))
key.bind("<Return>",lambda e: start.invoke())
line(pair,"用手机完成首次配对",16,navy,True)
line(pair,"新机器人请先在后台订阅「接收消息」并发布。",10,muted,gap=6)
line(pair,"1   在手机飞书里搜索你创建的机器人，打开单聊。",10,navy,True,18)
line(pair,"2   只把下面的配对码发给它。请勿发到群聊。",10,navy,True,10)
codebox=box(pair,pale,12,12)
codebox.pack(fill="x",pady=px(15))
code=tk.Label(codebox,font=("Consolas",15,"bold"),bg=pale,fg=navy)
code.pack(side="left")

def copy_pin():
    global copied
    if not online or paired:
        return
    win.clipboard_clear()
    win.clipboard_append(bot.pin)
    copied=True
    copy.configure(text="已复制")
    win.after(2000,lambda:copy.configure(text="复制配对码"))

copy=button(codebox,"复制配对码",copy_pin,True)
copy.pack(side="right")
line(pair,"3   收到「配对成功」后，这里会自动进入运行页面。",10,navy,True)
line(pair,"以后双击打开即可，不用再发配对码。",10,muted,gap=12)
link(pair,"打开后台检查事件与发布 ↗",portal).pack(anchor="w",pady=px(8))
home_title=line(home,"可以开始对话了",16,navy,True)
identity=line(home,"",10,muted,gap=4)
info=box(home,"#EFF8F5",14,12)
info.pack(fill="x",pady=px(15))
project_label=line(info,"feishu-codex",11,green,True)
project_path=line(info,"",9,muted,gap=3)
line(info,"发 /new 名称 创建智能体，/agents 查看，/switch 名称 切换。/team 问题 全员协作，/team! 要求确认。/topology 查看拓扑。",10,navy,gap=5)
def open_project():
    def launch():
        try:
            folder=bot.ensure_project()
            if folder!=bot.work:
                raise OSError()
            subprocess.run([bot.codex_path(),"app",str(folder)],cwd=folder,check=True,
                           timeout=30,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError,TypeError,subprocess.SubprocessError):
            events.put("open_error")
    threading.Thread(target=launch,daemon=True).start()

handoff_timer=None

def open_thread(role=None):
    global handoff_timer
    if handoff_timer is not None:
        if role is not None:
            messagebox.showinfo("交给 Codex","已有交接等待中。如需更改，请先在主页点「取消交接」。")
            return
        win.after_cancel(handoff_timer)
        handoff_timer=None
        handoff_button.configure(text="交给 Codex")
        return
    bridge=bot.bridge
    if not bridge:
        return
    role=role or bridge.agents.current
    try:
        sid=bridge.sid(role)
    except (OSError,RuntimeError,ValueError,KeyError):
        sid=""
    if not sid or bridge.managing:
        messagebox.showinfo("交给 Codex","请等角色初始化或成员操作结束，再从「聊天记录」打开会话。")
        return
    run=bridge.run_id
    if run and not messagebox.askyesno("交给 Codex","当前任务结束后，在 Codex 打开「"+
            bridge.agents.roles[role]+"」的固定会话？可点「取消交接」撤销。"):
        return

    def deliver():
        global handoff_timer
        handoff_timer=None
        if bot.bridge is bridge and run and bridge.run_id==run:
            handoff_button.configure(text="取消交接")
            handoff_timer=win.after(400,deliver)
            return
        handoff_button.configure(text="交给 Codex")
        try:
            if (bot.bridge is bridge and not bridge.managing and not bridge.run_id
                    and not bridge.server and bridge.sid(role)==sid):
                os.startfile("codex://threads/"+sid)
                return
        except (OSError,RuntimeError,ValueError,KeyError):
            pass
        messagebox.showinfo("交给 Codex","会话已变更、仍在使用或无法打开。请从「聊天记录」重试。")
    deliver()

def history():
    if not bot.bridge:
        return
    from tkinter.scrolledtext import ScrolledText
    window=tk.Toplevel(win)
    window.title("聊天记录 · "+bot.bridge.folder.name)
    bar=box(window,paper,12,8)
    bar.pack(fill="x")
    log=ScrolledText(window,font=(font,10),bg=white,fg=navy,wrap="word",
                     height=22,width=72,padx=16,pady=10,bd=0)
    log.pack(expand=True,fill="both")
    log.tag_configure("actor",foreground=blue,font=(font,10,"bold"))
    role=tk.StringVar(value=bot.bridge.agents.current)
    def load():
        selected=role.get()
        sid=bot.bridge.sid(selected)
        log.configure(state="normal")
        log.delete("1.0","end")
        log.insert("end","正在读取…" if sid else "本项目还没有这类消息。")
        log.configure(state="disabled")
        if not sid:
            return
        results=queue.Queue()
        def fetch():
            try:
                with bot.bridge.lookup() as reader:
                    results.put(reader.history(sid))
            except Exception:
                results.put([("提示","读取失败，请检查 Codex 版本或稍后重试。")])
        def draw():
            if not window.winfo_exists() or role.get()!=selected:
                return
            if results.empty():
                window.after(150,draw)
                return
            log.configure(state="normal")
            log.delete("1.0","end")
            for name,msg in results.get():
                log.insert("end",name+"\n","actor")
                log.insert("end",msg+"\n\n")
            log.configure(state="disabled")
            log.see("end")
        threading.Thread(target=fetch,daemon=True).start()
        draw()
    from tkinter import ttk
    labels=bot.bridge.agents.roles
    picker=ttk.Combobox(bar,state="readonly",values=list(labels.values()),width=16)
    picker.current(list(labels).index(role.get()))
    picker.pack(side="left")
    def select_role(event):
        role.set(list(labels)[picker.current()])
        load()
    picker.bind("<<ComboboxSelected>>",select_role)
    link(bar,"刷新",load).pack(side="left")
    def check_live():
        bridge=bot.bridge
        if not bridge:
            return
        check.configure(text="检查中…",state="disabled")
        result=queue.Queue()
        def show_result():
            if not window.winfo_exists():
                return
            if result.empty():
                window.after(120,show_result)
                return
            check.configure(text="共享状态",state="normal")
            messagebox.showinfo("共享服务 · 只读检查",result.get(),parent=window)
        threading.Thread(target=lambda:result.put(bridge.live_status()),daemon=True).start()
        window.after(120,show_result)
    check=link(bar,"共享状态",check_live)
    check.pack(side="left")
    link(bar,"在 Codex 中打开",lambda:open_thread(role.get())).pack(side="right")
    load()

monitor=None
home_geometry=None

def return_home(event=None):
    if monitor is None or not monitor.win.winfo_manager():
        return
    if win.state()=="zoomed":
        win.state("normal")
    monitor.win.pack_forget()
    dashboard.pack(fill="both",expand=True)
    win.minsize(1,1)
    win.resizable(False,False)
    win.geometry(home_geometry)
    win.geometry("")
    win.title("飞书助手 · Feishu Codex 4.0 Alpha 3")
    win.focus_set()

def show_flow():
    global monitor,home_geometry
    if not bot.bridge or (monitor and monitor.win.winfo_manager()):
        return
    if monitor is None:
        monitor=Topology(win,bot.bridge,return_home)
    win.update_idletasks()
    home_geometry=win.geometry()
    u=monitor.u
    width,height=u(1110),u(688)
    # Keep the expanded page on the same display, including a secondary monitor.
    from ctypes import wintypes
    user32=ctypes.windll.user32
    class MonitorInfo(ctypes.Structure):
        _fields_=[("size",wintypes.DWORD),("area",wintypes.RECT),
                  ("work",wintypes.RECT),("flags",wintypes.DWORD)]
    info=MonitorInfo()
    info.size=ctypes.sizeof(info)
    user32.MonitorFromWindow.restype=wintypes.HANDLE
    screen=user32.MonitorFromWindow(wintypes.HWND(win.winfo_id()),2)
    if user32.GetMonitorInfoW(wintypes.HANDLE(screen),ctypes.byref(info)):
        area=info.work
        x=max(area.left,min(win.winfo_x()+(win.winfo_width()-width)//2,area.right-width-u(18)))
        y=max(area.top,min(win.winfo_y()+(win.winfo_height()-height)//2,area.bottom-height-u(48)))
        position=f"+{x}+{y}"
    else:
        position=""
    dashboard.pack_forget()
    win.title("流水线拓扑 · Feishu Codex 4.0 Alpha 3")
    win.resizable(True,True)
    win.minsize(u(940),u(580))
    win.geometry(f"{width}x{height}"+position)
    monitor.win.pack(fill="both",expand=True)
    monitor.draw()
    win.focus_set()

win.bind("<Escape>",return_home)
button(home,"流水线拓扑    →",show_flow).pack(fill="x",pady=(0,px(7)))
controls=box(home)
controls.pack(fill="x")
link(controls,"聊天记录",history).pack(side="left",expand=True)
handoff_button=link(controls,"交给 Codex",open_thread)
handoff_button.pack(side="left",expand=True)
link(controls,"打开 Codex 项目",open_project).pack(side="left",expand=True)
link(controls,"停止任务",lambda:bot.bridge and bot.bridge.stop()).pack(side="left",expand=True)
activity=line(home,last_reply,10,muted,gap=3)
line(home,"点 × 后机器人继续运行。双击 FeishuCodex.exe 重新打开网页控制台。",9,muted,gap=12)
status=text(dashboard,"请先确认电脑上的 Codex 已登录。",9,muted,wraplength=px(475))
status.pack(fill="x",padx=px(23),pady=(px(10),0))
bottom=box(dashboard,paper,20,8)
bottom.pack(fill="x")
link(bottom,"使用帮助",help_user).pack(side="left")
link(bottom,"网页控制台",open_console).pack(side="left",padx=px(8))
exit_button=link(bottom,"退出助手",exit_app)
exit_button.pack(side="right")
unbind=link(bottom,"清除凭据并解除绑定",reset)
unbind.pack(side="left",padx=px(14))

errors={
    "project_error":"无法登记固定项目。请更新 Codex CLI 并检查目录权限后重启。",
    "open_error":"请在 Codex 添加项目，选择上方显示的固定目录。",
    "policy":"飞书拒绝签发令牌（21001）。请联系管理员核查平台策略，或改用获准的团队应用。",
    "auth_error":"飞书鉴权失败，请检查应用编号和密钥。",
    "missing":"找不到 Codex。请安装 Codex CLI 后重新打开助手。",
    "login":"请先登录 Codex，再重新打开助手。",
    "error":"连接失败。请检查网络和应用凭据。换密钥请解除绑定后重开。",
    "failed":"任务未完成，打开「流水线拓扑」查看失败节点。",
    "reply_error":"回复发送失败，请检查机器人发消息权限和网络。",
    "save_error":"未能保存绑定，请检查本机文件权限后重新配对。"
}

def update(event):
    global paired, online
    if event in errors:
        status.configure(text=errors[event],fg="#AD402D")
        if event in ("missing","login","error","policy","auth_error","project_error"):
            online=False
            badge.configure(text="●  未连接",fg="#FFC59F")
            if not paired:
                show(0)
                for item in (ident,key,start):
                    item.configure(state="normal")
            else:
                home_title.configure(text="未能连接，请查看下方提示")
        return
    if event=="checking":
        status.configure(text="正在确认飞书是否允许机器人回复…",fg=blue)
    elif event=="connecting":
        status.configure(text="正在连接飞书，请稍候…",fg=blue)
    elif event=="offline":
        online=False
        badge.configure(text="●  正在重连",fg="#FFD197")
        status.configure(text="网络已断开，正在自动重试。",fg="#AD402D")
        if paired:
            home_title.configure(text="正在恢复网络连接…")
    elif event in ("online","paired"):
        if event=="paired":
            paired=True
            clear_pin()
            code.configure(text="")
        else:
            online=True
        if not online:
            return
        badge.configure(text="●  已连接",fg="#86EBC6")
        if paired:
            show(2)
            home_title.configure(text="可以开始对话了")
            identity.configure(text="已绑定本人  ·  应用尾号 "+app_name[-4:])
            status.configure(text="下次打开自动连接。仅响应已绑定账号的私聊。",fg=green)
        else:
            show(1)
            code.configure(text=bot.pin)
            status.configure(text="连接成功，等待你在飞书里发送配对码。",fg=green)
    elif event=="busy":
        status.configure(text="点击「流水线拓扑」查看实时进度。",fg=blue)
        activity.configure(text="Codex 正在回复…",fg=blue)
    elif event=="sent":
        activity.configure(text="上次回复   "+time.strftime("%H:%M:%S"),fg=green)

def poll():
    global icon_enabled
    if notification:
        notification.dispatch()
        if closing:
            return
    while not events.empty():
        event=events.get_nowait()
        if event=="native":
            restore_window()
        elif event=="exit":
            close()
            return
        elif event in ("icon_on","icon_off") and notification:
            icon_enabled=event=="icon_on"
            if icon_enabled:
                notification.show()
            else:
                notification.hide()
        else:
            update(event)
    if bot.bridge:
        project_label.configure(text=bot.bridge.folder.name+"  ·  "+bot.bridge.phase)
    win.after(400,poll)

show(0)
if smoke:
    assert dispatcher() and bot.codex_path()
    from verify_desktop import verify
    verify()
    from types import SimpleNamespace
    from pipeline import Pipeline
    from mission import graph_key, render_png
    assert render_png(graph_key(None)).startswith(b"\x89PNG")
    demo=SimpleNamespace(flow=Pipeline(),folder=bot.work,stopped=threading.Event())
    bot.bridge=demo
    show_flow()
    panel=monitor
    assert panel.win.winfo_toplevel() is win and not dashboard.winfo_manager()
    demo.flow.begin("/team test")
    for stage in ("server","main","gate","main","review","out"):
        demo.flow.step(stage,"test")
    demo.flow.finish("done","ok")
    for i in range(4):
        panel.switch(i)
        panel.draw((px(690),px(420)))
        assert panel.map.find_withtag("node_main")
        panel.select("main")
    panel.show_cards()
    # The root remains withdrawn in self-test, so Tk cannot measure the canvas.
    panel.draw((px(690),px(420)))
    assert panel.showing_cards and panel.win.winfo_toplevel() is win
    assert "暂无交接记录" in panel.info.get("1.0","end")
    demo.flow.begin("/team demo")
    demo.flow.handoff(dict(sender="main",recipient="review",kind="draft"))
    panel.draw((px(690),px(420)))
    assert "主会话 → 独立复核" in panel.info.get("1.0","end")
    panel.show_cards()
    demo.flow.begin("/team demo",["研究员","风控"])
    demo.flow.step("研究员","模拟")
    panel.draw((px(690),px(420)))
    assert panel.map.find_withtag("node_研究员")
    return_home()
    show_flow()
    assert panel is monitor and panel.win.winfo_manager()
    return_home()
    assert dashboard.winfo_manager() and not panel.win.winfo_manager()
    bot.bridge=None
    bot.pin="1234567890abcdef"
    update("online")
    assert code["text"]==bot.pin
    update("paired")
    assert paired and not code["text"]
    update("offline")
    update("online")
    win.update_idletasks()
    assert win.winfo_reqwidth() < px(680) and win.winfo_reqheight() < px(760)
    from unittest.mock import Mock, patch
    win.attributes("-alpha",0)
    bot.bridge=Mock(run_id="test",managing=False,server=None)
    bot.bridge.agents.roles={"main":"主会话"}
    bot.bridge.sid.return_value="bound"
    with patch.object(os,"startfile") as launch, patch.object(messagebox,"askyesno",return_value=True), \
            patch.object(win,"after",return_value="timer") as later, patch.object(win,"after_cancel") as cancel:
        open_thread("main")
        launch.assert_not_called()
        open_thread()
        cancel.assert_called_once_with("timer")
        open_thread("main")
        bot.bridge.run_id=""
        later.call_args.args[1]()
        launch.assert_called_once_with("codex://threads/bound")
    bot.bridge=Mock(run_id="test",managing=False)
    win.deiconify()
    win.update_idletasks()
    assert len(window_icons)==2
    for kind,handle in enumerate(window_icons):
        assert tray.send_message(tray.get_parent(win.winfo_id()),0x7F,kind,0)==handle
    with patch.object(tray.Tray,"show",autospec=True,side_effect=tray.Tray.show) as initial_show:
        install_tray()
    if notification:
        initial_show.assert_called_once_with(notification)
        assert notification.data.icon, "Failed to load the tray icon"
        if notification.visible:
            assert win.state()=="normal"
            win.iconify()
            win.update_idletasks()
            assert notification.visible
            win.deiconify()
        dialog=tk.Toplevel(win)
        dialog.attributes("-alpha",0)
        win.update_idletasks()
        win.tk.call(win.protocol("WM_DELETE_WINDOW"))
        win.update_idletasks()
        if notification.visible:
            assert win.state()=="withdrawn" and dialog.state()=="withdrawn" and not closing
            assert tray.post(notification.hwnd,tray.TRAY,1,tray.WM_LBUTTONUP)
            win.update()
            notification.dispatch()
            win.update_idletasks()
            assert win.state()=="normal" and dialog.state()=="normal" and notification.visible
            to_tray()
            assert tray.restore_existing(notification.name)
            win.update()
            notification.dispatch()
            win.update_idletasks()
            assert win.state()=="normal" and notification.visible
            to_tray()
            with patch.object(tray,"track",return_value=2), patch.object(tray,"foreground"), \
                    patch.object(messagebox,"askyesno",return_value=False) as confirm:
                assert tray.post(notification.hwnd,tray.TRAY,1,tray.WM_RBUTTONUP)
                win.update()
                notification.dispatch()
                confirm.assert_called_once()
                win.update_idletasks()
                assert win.state()=="normal" and notification.visible and not closing
            print("OK: Windows tray, restore and second launch signal")
            icon_enabled=False
            notification.hide()
            notification.open_web=Mock()
            to_tray()
            assert win.state()=="withdrawn" and not notification.visible
            assert tray.restore_existing(notification.name)
            win.update()
            notification.dispatch()
            notification.open_web.assert_called_once_with()
            assert win.state()=="withdrawn" and not notification.visible
            notification.open_web=None
            icon_enabled=True
            restore_window()
            win.update_idletasks()
            print("OK: hidden background instance reopens web console")
        else:
            print("Windows notification area unavailable")
        dialog.destroy()
    with patch.object(tray.Tray,"show",return_value=False):
        win.tk.call(win.protocol("WM_DELETE_WINDOW"))
    win.update_idletasks()
    assert win.state()=="iconic" and not closing
    bot.bridge.stop.assert_not_called()
    win.deiconify()
    win.update_idletasks()
    assert win.state()=="normal"
    with patch.object(messagebox,"askyesno",side_effect=[False,True]):
        exit_button.invoke()
        assert not closing
        exit_button.invoke()
    assert closing
    assert not notification or not notification.visible
    bot.bridge.stop.assert_called_once()
    bot.bridge.server.close.assert_called_once()
else:
    mutex=ctypes.windll.kernel32.CreateMutexW(None,False,"Local\\FeishuCodexDesktop_v1")
    if ctypes.windll.kernel32.GetLastError()==183:
        if not tray.restore_existing():
            messagebox.showinfo("Feishu Codex","后台已启动，请稍后再次双击打开网页控制台。")
    else:
        install_tray()
        try:
            project_path.configure(text=str(bot.prepare_project()))
        except OSError:
            messagebox.showerror("无法使用专用项目","请检查目录和磁盘权限后重试。\n"+str(bot.project_folder()))
            win.destroy()
            raise SystemExit(1)
        if profile.exists():
            try:
                saved=vault.load(profile)
            except Exception:
                status.configure(text="无法读取绑定。请检查 Windows 用户，或解除绑定后重试。",fg="#AC3F26")
                start.configure(state="disabled")
            else:
                connect(saved)
                del saved
        else:
            ident.focus_set()
        try:
            toggle=(lambda enabled: events.put("icon_on" if enabled else "icon_off")) if notification else None
            web=WebServer(Console(bot,lambda: online,lambda: events.put("native"),
                                  request_exit=lambda:events.put("exit"),set_icon=toggle))
        except OSError:
            web=None
        if web and notification:
            notification.open_web=open_console
        if not (paired and web and notification):
            win.deiconify()
        elif "--background" not in sys.argv:
            open_console()
        poll()
        win.mainloop()
