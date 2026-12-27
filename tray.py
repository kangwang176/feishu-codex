"""Windows notification-area icon on Tk's existing GUI thread."""
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
from collections import deque


ICON = Path(__file__).with_name("assets") / "feishu-codex.ico"
USER = c.WinDLL("user32", use_last_error=True)
SHELL = c.WinDLL("shell32", use_last_error=True)
KERNEL = c.WinDLL("kernel32", use_last_error=True)
CLASS = "FeishuCodex.Tray.1"
TRAY, RESTORE = 0x8001, 0x8002
WM_LBUTTONUP, WM_RBUTTONUP, WM_CONTEXTMENU = 0x202, 0x205, 0x7B
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
WNDPROC = c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class WindowClass(c.Structure):
    _fields_ = [("style", w.UINT), ("proc", WNDPROC), ("cls_extra", c.c_int),
                ("win_extra", c.c_int), ("instance", w.HINSTANCE), ("icon", w.HICON),
                ("cursor", w.HANDLE), ("background", w.HBRUSH),
                ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]


class IconData(c.Structure):
    # NOTIFYICONDATAW version 2 (no GUID or balloon icon).
    _fields_ = [("size", w.DWORD), ("window", w.HWND), ("uid", w.UINT),
                ("flags", w.UINT), ("message", w.UINT), ("icon", w.HICON),
                ("tip", w.WCHAR * 128), ("state", w.DWORD), ("mask", w.DWORD),
                ("info", w.WCHAR * 256), ("version", w.UINT),
                ("title", w.WCHAR * 64), ("info_flags", w.DWORD)]


def api(func, result, *args):
    func.restype, func.argtypes = result, args
    return func


module = api(KERNEL.GetModuleHandleW, w.HINSTANCE, w.LPCWSTR)
register = api(USER.RegisterClassW, w.ATOM, c.POINTER(WindowClass))
unregister = api(USER.UnregisterClassW, w.BOOL, w.LPCWSTR, w.HINSTANCE)
create = api(USER.CreateWindowExW, w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
             c.c_int, c.c_int, c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p)
destroy = api(USER.DestroyWindow, w.BOOL, w.HWND)
default_proc = api(USER.DefWindowProcW, c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
post = api(USER.PostMessageW, w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
find = api(USER.FindWindowW, w.HWND, w.LPCWSTR, w.LPCWSTR)
notify = api(SHELL.Shell_NotifyIconW, w.BOOL, w.DWORD, c.POINTER(IconData))
load_image = api(USER.LoadImageW, w.HICON, w.HINSTANCE, w.LPCWSTR, w.UINT,
                 c.c_int, c.c_int, w.UINT)
destroy_icon = api(USER.DestroyIcon, w.BOOL, w.HICON)
popup = api(USER.CreatePopupMenu, w.HMENU)
append = api(USER.AppendMenuW, w.BOOL, w.HMENU, w.UINT, c.c_size_t, w.LPCWSTR)
track = api(USER.TrackPopupMenu, w.UINT, w.HMENU, w.UINT, c.c_int, c.c_int,
            c.c_int, w.HWND, c.c_void_p)
foreground = api(USER.SetForegroundWindow, w.BOOL, w.HWND)
destroy_menu = api(USER.DestroyMenu, w.BOOL, w.HMENU)


def restore_existing(name=CLASS):
    hwnd = find(name, None)
    return bool(hwnd and post(hwnd, RESTORE, 0, 0))


send_message = api(USER.SendMessageW, c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
get_parent = api(USER.GetParent, w.HWND, w.HWND)


def window_icons(root):
    # Tk wraps the client area in a native top-level window. Give Explorer
    # a dedicated large icon instead of letting it upscale the caption icon.
    root.update_idletasks()
    hwnd = get_parent(root.winfo_id())
    icons = []
    if hwnd:
        for kind, size in ((0, USER.GetSystemMetrics(49) or 16), (1, 64)):
            handle = load_image(None, str(ICON), 1, size, size, 0x10)
            if handle:
                send_message(hwnd, 0x80, kind, handle)  # WM_SETICON
                icons.append(handle)
    return icons


def tray_icon():
    size = USER.GetSystemMetrics(49) or 16  # SM_CXSMICON at the current DPI
    return load_image(None, str(ICON), 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE


class Tray:
    def __init__(self, restore, quit_app, name=CLASS):
        self.restore, self.quit_app = restore, quit_app
        self.open_web = None
        self.pending = deque()
        self.visible = False
        self.name = name
        self.recreated = USER.RegisterWindowMessageW("TaskbarCreated")
        self.instance = module(None)
        self.proc = WNDPROC(self._window_proc)
        wc = WindowClass(proc=self.proc, instance=self.instance, name=name)
        if not register(c.byref(wc)):
            raise c.WinError(c.get_last_error())
        # A hidden top-level window also receives Explorer restart broadcasts.
        self.hwnd = create(0x80, name, "", 0x80000000, 0, 0, 0, 0, None, None, self.instance, None)
        if not self.hwnd:
            unregister(name, self.instance)
            raise c.WinError(c.get_last_error())
        self.data = IconData(IconData.info_flags.offset + 4, self.hwnd, 1, 7, TRAY,
                             tray_icon(), "Feishu Codex · 飞书助手")

    def show(self):
        if not self.data.icon:
            return False
        first, fallback = (NIM_MODIFY, NIM_ADD) if self.visible else (NIM_ADD, NIM_MODIFY)
        self.visible = bool(notify(first, self.data) or notify(fallback, self.data))
        return self.visible

    def hide(self):
        if self.visible:
            notify(NIM_DELETE, self.data)
            self.visible = False

    def close(self):
        self.hide()
        if self.hwnd:
            destroy(self.hwnd)
            self.hwnd = None
            unregister(self.name, self.instance)
            if self.data.icon:
                destroy_icon(self.data.icon)

    def _menu(self):
        menu = popup()
        if not menu:
            self.restore()
            return
        try:
            if self.open_web:
                append(menu, 0, 3, "打开网页控制台")
            append(menu, 0, 1, "打开飞书助手")
            append(menu, 0, 2, "退出助手")
            point = w.POINT()
            USER.GetCursorPos(c.byref(point))
            foreground(self.hwnd)
            choice = track(menu, 0x102, point.x, point.y, 0, self.hwnd, None)
            post(self.hwnd, 0, 0, 0)
        finally:
            destroy_menu(menu)
        if choice == 1:
            self.restore()
        elif choice == 2:
            self.quit_app()
        elif choice == 3 and self.open_web:
            self.open_web()

    def dispatch(self):
        # Tcl is already dispatching native messages inside the ctypes callback.
        # Only enter Tk again from its own timer, never from the window proc.
        while self.pending and self.hwnd:
            self.pending.popleft()()

    def _window_proc(self, hwnd, msg, wp, lp):
        if msg == RESTORE:
            self.pending.append(self.open_web or self.restore)
        elif msg == TRAY and wp == 1:
            if lp in (WM_LBUTTONUP, 0x400, 0x401):
                self.pending.append(self.open_web or self.restore)
            elif lp in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self.pending.append(self._menu)
        elif msg == self.recreated and msg and self.visible:
            if not self.show():
                self.pending.append(self.restore)
        elif msg == 0x10:  # WM_CLOSE on the helper should never strand a hidden UI.
            self.pending.append(self.restore)
        else:
            return default_proc(hwnd, msg, wp, lp)
        return 0
