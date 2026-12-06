"""闸门的托盘图标：一眼看出 Claude 断网是不是闸门拦的。

以普通权限运行（登录时由 HKCU\\...\\Run 启动，gate.py tray），只读 state.json，不碰过滤器。
绿 = 闸门放行（Claude 连不上就不是闸门的事）；黄 = 正在确认出口国家；红 = 闸门断了 Claude 的网，
或后台程序没在运行；灰 = 已暂停。悬停看原因，左键看详情，右键可以暂停/恢复、打开日志。
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import struct
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes as wt
from dataclasses import dataclass
from pathlib import Path

import gate
from watcher import PENDING

TIP_MAX = 127  # NOTIFYICONDATAW.szTip 是 128 个字符，含结尾的 0
POLL_MS = 1000
CLASS_NAME = "ClaudeAntibanGateTray"
MUTEX_NAME = "Local\\claude-antiban-gate-tray"
PREVIOUS_EXIT_WAIT_MS = 5000  # 重装时旧图标收到 WM_CLOSE 后退出，新图标等它
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "claude-antiban-gate-tray"
LOG_FILE = gate.STATE_DIR / "gate.log"
TRAY_LOG = Path(tempfile.gettempdir()) / "claude-antiban-gate-tray.log"

COLOURS = {"ok": (0x2E, 0xA0, 0x43), "pending": (0xE0, 0xA0, 0x10), "cut": (0xD9, 0x3A, 0x3A),
           "down": (0xD9, 0x3A, 0x3A), "paused": (0x8C, 0x8C, 0x8C)}
HEADLINES = {
    "ok": "闸门放行中：Claude 只能经 Clash 联网。",
    "pending": "闸门正在确认出口国家，确认前 Claude 暂时断网。",
    "cut": "闸门断了 Claude 的网。",
    "down": "闸门的后台程序没在运行，Claude 一直断网。",
    "paused": "闸门已暂停，不拦任何程序。",
}
HINTS = {
    "ok": "闸门现在没拦 Claude。Claude 还是连不上的话，问题在 Clash 节点或网络本身，不在闸门。",
    "pending": "通常几秒内就会放行；一直卡在这里，多半是节点连不上外网。",
    "cut": "是闸门拦的：Clash 现在不安全，所以 Claude 被断网。闸门只管 Claude，浏览器等别的程序不受影响。"
           "Clash 恢复正常后自动放行。确定没问题却一直断网，右键 → 暂停闸门。",
    "down": "阻止规则还在，放行规则没了。右键 → 恢复闸门 重新启动；还不行就运行 gate.py uninstall。",
    "paused": "右键 → 恢复闸门 重新打开。",
}


@dataclass(frozen=True)
class View:
    level: str  # ok | pending | cut | down | paused
    tip: str
    detail: str


def _level(state: dict | None, now: float) -> str:
    if state and state.get("paused"):
        return "paused"
    updated = (state or {}).get("updated")
    if (state is None or not isinstance(updated, (int, float)) or now - updated > gate.STALE_AFTER
            or state.get("stopped")):
        return "down"
    if state.get("safe"):
        return "ok"
    reasons = state.get("reasons") or []
    return "pending" if reasons and str(reasons[0]).startswith(PENDING) else "cut"


def _tip(level: str, state: dict) -> str:
    reasons = state.get("reasons") or []
    second = {
        "ok": f"经 Clash 联网，出口 {state.get('exit_country') or '未知'}",
        "pending": "正在确认出口国家，Claude 暂时断网",
        "cut": str(reasons[0]) if reasons else "原因未知",
        "down": "后台程序没在运行，Claude 一直断网",
        "paused": "不拦 Claude",
    }[level]
    title = {"ok": "放行", "pending": "确认中", "cut": "已断网", "down": "没在运行", "paused": "已暂停"}[level]
    text = f"Claude 网络闸门：{title}\n{second}"
    return text if len(text) <= TIP_MAX else text[:TIP_MAX - 1] + "…"


def view(state: dict | None, now: float) -> View:
    level = _level(state, now)
    lines = gate.status_lines(state, True, now, None)
    detail = f"{HEADLINES[level]}\n\n" + "\n".join(lines) + f"\n\n{HINTS[level]}"
    return View(level, _tip(level, state or {}), detail)


def toggle_command(level: str) -> str:
    return "resume" if level in ("paused", "down") else "pause"


def autostart_command(pythonw: str, script: Path) -> str:
    return f'"{pythonw}" -I "{script}" tray'


def gate_command_line(python: str, script: Path, command: str) -> str:
    """和桌面快捷方式一样：开一个窗口跑 gate.py，结束后按任意键关掉，好看清结果。"""
    return f'cmd.exe /c ""{python}" "{script}" {command} & pause"'


def icon_resource(size: int, rgb: tuple[int, int, int]) -> bytes:
    """32 位图标资源（给 CreateIconFromResourceEx）：实心圆，边缘抗锯齿，外圈略深。"""
    red, green, blue = rgb
    centre, radius = size / 2, size * 0.42
    rows = []
    for y in range(size):  # 图标位图从下往上存，圆是对称的，不用翻
        row = bytearray()
        for x in range(size):
            d = ((x + 0.5 - centre) ** 2 + (y + 0.5 - centre) ** 2) ** 0.5
            alpha = max(0.0, min(1.0, radius - d + 0.5))
            shade = 0.75 if d > radius - 1.2 else 1.0
            row += bytes((int(blue * shade), int(green * shade), int(red * shade), round(alpha * 255)))
        rows.append(bytes(row))
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    mask = bytes(((size + 31) // 32) * 4 * size)  # 有 alpha 通道时 AND 掩码全 0
    return header + b"".join(rows) + mask


def set_autostart(command: str | None) -> None:
    """登录时启动托盘图标（写 HKCU 的 Run）；command 为 None 时删掉。"""
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if command:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, command)
            return
        try:
            winreg.DeleteValue(key, RUN_VALUE)
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------- Win32

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
WM_DESTROY, WM_CLOSE, WM_NULL, WM_TIMER = 0x0002, 0x0010, 0x0000, 0x0113
WM_LBUTTONUP, WM_RBUTTONUP, WM_CALLBACK = 0x0202, 0x0205, 0x8001
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
MF_STRING, MF_SEPARATOR = 0x0, 0x800
TPM_RIGHTBUTTON, TPM_NONOTIFY, TPM_RETURNCMD = 0x2, 0x80, 0x100
MB_ICONINFORMATION, MB_SETFOREGROUND, MB_TOPMOST = 0x40, 0x10000, 0x40000
SM_CXSMICON = 49
MENU_DETAIL, MENU_LOG, MENU_TOGGLE, MENU_QUIT = 1, 2, 3, 4
DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP, CREATE_NEW_CONSOLE = 0x8, 0x200, 0x10


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HANDLE), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", wt.HICON)]


def _user32() -> ctypes.WinDLL:
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    u.DefWindowProcW.restype = LRESULT
    u.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    u.RegisterClassExW.restype = wt.ATOM
    u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    u.CreateWindowExW.restype = wt.HWND
    u.CreateIconFromResourceEx.argtypes = [ctypes.c_char_p, wt.DWORD, wt.BOOL, wt.DWORD, ctypes.c_int,
                                           ctypes.c_int, wt.UINT]
    u.CreateIconFromResourceEx.restype = wt.HICON
    u.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID]
    u.SetTimer.restype = ctypes.c_size_t
    u.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    u.CreatePopupMenu.restype = wt.HMENU
    u.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
    u.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID]
    u.DestroyMenu.argtypes = [wt.HMENU]
    u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    u.MessageBoxW.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
    u.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    u.FindWindowW.restype = wt.HWND
    u.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
    u.RegisterWindowMessageW.restype = wt.UINT
    for name in ("DestroyWindow", "SetForegroundWindow"):
        getattr(u, name).argtypes = [wt.HWND]
    u.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    u.TranslateMessage.argtypes = u.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    u.PostQuitMessage.argtypes = u.GetSystemMetrics.argtypes = [ctypes.c_int]
    return u


def _shell32() -> ctypes.WinDLL:
    s = ctypes.WinDLL("shell32", use_last_error=True)
    s.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    s.Shell_NotifyIconW.restype = wt.BOOL
    return s


def close_running() -> bool:
    """让正在运行的托盘图标退出（重装、卸载时用）；管理员进程也能发给普通进程。"""
    user32 = _user32()
    hwnd = user32.FindWindowW(CLASS_NAME, None)
    if hwnd:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    return bool(hwnd)


def start(pythonw: str, script: Path) -> None:
    subprocess.Popen([pythonw, "-I", str(script), "tray"], creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


class Tray:
    def __init__(self) -> None:
        self.user32, self.shell32 = _user32(), _shell32()
        self.user32.SetProcessDPIAware()
        self.size = self.user32.GetSystemMetrics(SM_CXSMICON) or 16
        self.icons: dict[str, int] = {}
        self.view = View("", "", "")
        self.added = False
        # 建窗口时就会回调 _wndproc，它用到的东西都要先准备好
        self.taskbar_created = self.user32.RegisterWindowMessageW("TaskbarCreated")
        self._proc = WNDPROC(self._wndproc)  # 留住引用，免得回调被回收
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wt.HMODULE  # 不写的话 64 位句柄会被截成 32 位
        instance = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=self._proc, hInstance=instance,
                         lpszClassName=CLASS_NAME)
        self.user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = self.user32.CreateWindowExW(0, CLASS_NAME, CLASS_NAME, 0, 0, 0, 0, 0, None, None, instance, None)
        if not self.hwnd:
            raise OSError(f"托盘图标的窗口没建成：{ctypes.get_last_error()}")

    def _icon(self, level: str) -> int:
        if level not in self.icons:
            data = icon_resource(self.size, COLOURS[level])
            self.icons[level] = self.user32.CreateIconFromResourceEx(data, len(data), True, 0x00030000,
                                                                     self.size, self.size, 0)
        return self.icons[level]

    def _notify(self, message: int) -> bool:
        nid = NOTIFYICONDATAW(cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=self.hwnd, uID=1,
                              uFlags=NIF_MESSAGE | NIF_ICON | NIF_TIP, uCallbackMessage=WM_CALLBACK)
        if message != NIM_DELETE:
            nid.hIcon, nid.szTip = self._icon(self.view.level), self.view.tip
        return bool(self.shell32.Shell_NotifyIconW(message, ctypes.byref(nid)))

    def refresh(self) -> None:
        if not gate.INSTALL_DIR.is_dir():  # 闸门卸载了，图标也退出
            self.user32.DestroyWindow(self.hwnd)
            return
        current = view(_read_state(), time.time())
        if current != self.view or not self.added:
            if current.level != self.view.level:
                logging.getLogger("tray").info("图标：%s", current.tip.replace("\n", " / "))
            self.view = current
            # 登录时任务栏可能还没起来，加不上就下一秒再试
            was_added, self.added = self.added, self._notify(NIM_MODIFY if self.added else NIM_ADD)
            if self.added and not was_added:
                logging.getLogger("tray").info("图标已加到任务栏")

    def _menu(self) -> None:
        menu = self.user32.CreatePopupMenu()
        toggle = "恢复闸门…" if toggle_command(self.view.level) == "resume" else "暂停闸门…"
        for item, text in ((MENU_DETAIL, "查看详情"), (MENU_LOG, "打开日志"), (0, None),
                           (MENU_TOGGLE, toggle), (0, None), (MENU_QUIT, "隐藏图标（下次登录还会出现）")):
            self.user32.AppendMenuW(menu, MF_SEPARATOR if text is None else MF_STRING, item, text)
        point = wt.POINT()
        self.user32.GetCursorPos(ctypes.byref(point))
        self.user32.SetForegroundWindow(self.hwnd)  # 不这样做，点菜单外面时菜单不会消失
        choice = self.user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                                            point.x, point.y, 0, self.hwnd, None)
        self.user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        self.user32.DestroyMenu(menu)
        self._choose(choice)

    def _choose(self, choice: int) -> None:
        if choice == MENU_DETAIL:
            self.user32.MessageBoxW(self.hwnd, self.view.detail, "Claude 网络闸门",
                                    MB_ICONINFORMATION | MB_SETFOREGROUND | MB_TOPMOST)
        elif choice == MENU_LOG:
            subprocess.Popen(["notepad.exe", str(LOG_FILE)])
        elif choice == MENU_TOGGLE:
            python = str(Path(sys.executable).with_name("python.exe"))
            line = gate_command_line(python, gate.INSTALL_DIR / "gate.py", toggle_command(self.view.level))
            subprocess.Popen(line, creationflags=CREATE_NEW_CONSOLE)
        elif choice == MENU_QUIT:
            self.user32.DestroyWindow(self.hwnd)

    def _handle(self, message: int, lparam: int) -> bool:
        """处理自己关心的消息；返回 False 交给 DefWindowProc。"""
        if message == WM_TIMER:
            self.refresh()
        elif message == WM_CALLBACK:
            if lparam == WM_LBUTTONUP:
                self._choose(MENU_DETAIL)
            elif lparam == WM_RBUTTONUP:
                self._menu()
        elif message == self.taskbar_created:  # 资源管理器重启后要重新加图标
            self.added = False
            self.refresh()
        elif message == WM_DESTROY:
            self._notify(NIM_DELETE)
            self.user32.PostQuitMessage(0)
        else:
            return False
        return True

    def _wndproc(self, hwnd: int, message: int, wparam: int, lparam: int) -> int:
        try:
            if self._handle(message, lparam):
                return 0
        except Exception:  # noqa: BLE001 - 回调里的异常 ctypes 会吞掉，记下来
            logging.getLogger("tray").exception("托盘图标处理消息 %#x 出错", message)
            return 0
        return self.user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def loop(self) -> int:
        self.refresh()
        self.user32.SetTimer(self.hwnd, 1, POLL_MS, None)
        msg = wt.MSG()
        while self.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            self.user32.TranslateMessage(ctypes.byref(msg))
            self.user32.DispatchMessageW(ctypes.byref(msg))
        return 0


def _read_state() -> dict | None:
    try:
        data = json.loads(gate.STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def run() -> int:
    logging.basicConfig(filename=TRAY_LOG, level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
    kernel32.CreateMutexW.restype = wt.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if kernel32.WaitForSingleObject(mutex, PREVIOUS_EXIT_WAIT_MS) not in (0x0, 0x80):
        return 0  # 已经有一个图标在了
    logging.getLogger("tray").info("托盘图标启动，pid %s", os.getpid())
    return Tray().loop()
