"""闸门的托盘图标：显示 Claude 的网络连接是否被闸门阻断。

以普通权限运行（登录时由 HKCU\\...\\Run 启动，gate.py tray），只读 state.json，不碰过滤器。
绿 = 闸门放行（Claude 连不上就不是闸门的事）；黄 = 正在确认出口国家；红 = 闸门断了 Claude 的网，
或后台程序没在运行；灰 = 已暂停。悬停看原因，左键看详情，右键可以暂停/恢复、打开日志。
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes as wt
from dataclasses import dataclass
from pathlib import Path

import gate
import tray_flyout
import tray_icon
import winapi as w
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

HINTS = {
    "ok": "说明：闸门当前未拦截 Claude。如 Claude 仍无法连接，请检查 Clash 节点或本机网络。",
    "pending": "说明：闸门正在确认出口地区，确认完成前暂时阻断 Claude 的网络连接，通常在数秒内完成。",
    "cut": "说明：Clash 当前状态不满足安全条件，闸门已阻断 Claude 的网络连接，其他程序不受影响。"
           "条件恢复后将自动放行；如确认网络无异常，可在托盘菜单中选择“暂停闸门”。",
    "down": "说明：阻断规则仍然生效，放行规则已失效。可在托盘菜单中选择“恢复闸门”重新启动后台程序；"
            "如仍无法恢复，请运行 gate.py uninstall 移除闸门。",
    "paused": "说明：可在托盘菜单中选择“恢复闸门”重新启用。",
}


@dataclass(frozen=True)
class View:
    level: str  # ok | pending | cut | down | paused
    tip: str  # 悬停提示
    title: str  # 已放行 / 已阻断 …
    lines: tuple[str, ...]  # 状态行，和 gate.py status 一样
    hint: str  # 说明

    @property
    def detail(self) -> str:
        return "\n".join(self.lines) + f"\n\n{self.hint}"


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


FLAG = re.compile("[\U0001F1E6-\U0001F1FF]+\\s*")  # 国旗表情（两个地区指示符）
TITLES = {"ok": "已放行", "pending": "正在确认", "cut": "已阻断", "down": "未运行", "paused": "已暂停"}


def _tip(level: str, state: dict) -> str:
    reasons = state.get("reasons") or []
    second = {
        "ok": f"经由 Clash 代理，出口地区 {state.get('exit_country') or '未知'}",
        "pending": "正在确认出口地区",
        "cut": str(reasons[0]) if reasons else "原因未知",
        "down": "后台程序未运行，网络连接已阻断",
        "paused": "不限制 Claude 的网络连接",
    }[level]
    text = f"Claude 网络闸门：{TITLES[level]}\n{second}"
    return text if len(text) <= TIP_MAX else text[:TIP_MAX - 1] + "…"


def program_label(path: str) -> str:
    """面板里显示的程序名称，代替很长的路径；认不出的保留原路径。完整路径见 gate.py status。"""
    parts = path.replace("/", "\\").split("\\")
    lower = [part.lower() for part in parts]
    for i, part in enumerate(lower[1:], start=1):
        if lower[i - 1] == "windowsapps" and part.startswith("claude_"):
            return f"Claude 桌面端 {parts[i].split('_')[1]}"
        if lower[i - 1] == "claude" and part == "claude-code" and i + 1 < len(parts):
            return f"桌面端内置 Claude Code {parts[i + 1]}"
    if lower[-3:] == [".local", "bin", "claude.exe"]:
        return "Claude Code 命令行"
    return path


def view(state: dict | None, now: float) -> View:
    level = _level(state, now)
    paths = (state or {}).get("paths") or []
    lines = [FLAG.sub("", line)  # GDI 画不出彩色的国旗表情，会显示成两个字母
             for line in gate.status_lines({**state, "paths": []} if state else None, True, now, None)]
    if paths:
        lines += ["受管程序："] + [f"  {label}" for label in sorted(dict.fromkeys(map(program_label, paths)))]
    return View(level, _tip(level, state or {}), TITLES[level], tuple(lines), HINTS[level])


def toggle_command(level: str) -> str:
    return "resume" if level in ("paused", "down") else "pause"


def autostart_command(pythonw: str, script: Path) -> str:
    return f'"{pythonw}" -I "{script}" tray'


def gate_command_line(python: str, script: Path, command: str) -> str:
    """和桌面快捷方式一样：开一个窗口跑 gate.py，结束后按任意键关掉，好看清结果。"""
    return f'cmd.exe /c ""{python}" "{script}" {command} & pause"'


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

WM_CALLBACK = 0x8001  # 托盘图标的回调消息（WM_APP + 1）
MENU_DETAIL, MENU_LOG, MENU_TOGGLE, MENU_QUIT = 1, 2, 3, 4
DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP, CREATE_NEW_CONSOLE = 0x8, 0x200, 0x10


def close_running() -> bool:
    """让正在运行的托盘图标退出（重装、卸载时用）；管理员进程也能发给普通进程。"""
    user32 = w.user32()
    hwnd = user32.FindWindowW(CLASS_NAME, None)
    if hwnd:
        user32.PostMessageW(hwnd, w.WM_CLOSE, 0, 0)
    return bool(hwnd)


def start(pythonw: str, script: Path) -> None:
    subprocess.Popen([pythonw, "-I", str(script), "tray"], creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


class Tray:
    def __init__(self) -> None:
        self.user32, self.shell32 = w.user32(), w.shell32()
        self.user32.SetProcessDPIAware()
        self.size = self.user32.GetSystemMetrics(w.SM_CXSMICON) or 16
        self.icons: dict[str, int] = {}
        self.view = View("", "", "", (), "")
        self.flyout = tray_flyout.Flyout()
        self.added = False
        # 建窗口时就会回调 _wndproc，它用到的东西都要先准备好
        self.taskbar_created = self.user32.RegisterWindowMessageW("TaskbarCreated")
        self._proc = w.WNDPROC(self._wndproc)  # 留住引用，免得回调被回收
        w.register_class(CLASS_NAME, self._proc)
        self.hwnd = self.user32.CreateWindowExW(0, CLASS_NAME, CLASS_NAME, 0, 0, 0, 0, 0, None, None,
                                                w.module_handle(), None)
        if not self.hwnd:
            raise OSError(f"托盘图标的窗口没建成：{ctypes.get_last_error()}")

    def _icon(self, level: str) -> int:
        if level not in self.icons:
            data = tray_icon.icon_resource(self.size, level)
            self.icons[level] = self.user32.CreateIconFromResourceEx(data, len(data), True, 0x00030000,
                                                                     self.size, self.size, 0)
        return self.icons[level]

    def _notify(self, message: int) -> bool:
        nid = w.NOTIFYICONDATAW(cbSize=ctypes.sizeof(w.NOTIFYICONDATAW), hWnd=self.hwnd, uID=1,
                                uFlags=w.NIF_MESSAGE | w.NIF_ICON | w.NIF_TIP, uCallbackMessage=WM_CALLBACK)
        if message != w.NIM_DELETE:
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
            was_added, self.added = self.added, self._notify(w.NIM_MODIFY if self.added else w.NIM_ADD)
            if self.added and not was_added:
                logging.getLogger("tray").info("图标已加到任务栏")
            self.flyout.update(current)

    def _menu(self) -> None:
        menu = self.user32.CreatePopupMenu()
        toggle = "恢复闸门…" if toggle_command(self.view.level) == "resume" else "暂停闸门…"
        for item, text in ((MENU_DETAIL, "查看详情"), (MENU_LOG, "打开日志"), (0, None),
                           (MENU_TOGGLE, toggle), (0, None), (MENU_QUIT, "隐藏图标（下次登录时重新显示）")):
            self.user32.AppendMenuW(menu, w.MF_SEPARATOR if text is None else w.MF_STRING, item, text)
        point = wt.POINT()
        self.user32.GetCursorPos(ctypes.byref(point))
        self.user32.SetForegroundWindow(self.hwnd)  # 不这样做，点菜单外面时菜单不会消失
        choice = self.user32.TrackPopupMenu(menu, w.TPM_RIGHTBUTTON | w.TPM_RETURNCMD | w.TPM_NONOTIFY,
                                            point.x, point.y, 0, self.hwnd, None)
        self.user32.PostMessageW(self.hwnd, w.WM_NULL, 0, 0)
        self.user32.DestroyMenu(menu)
        self._choose(choice)

    def _choose(self, choice: int) -> None:
        if choice == MENU_DETAIL:
            self.flyout.show(self.view)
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
        if message == w.WM_TIMER:
            self.refresh()
        elif message == WM_CALLBACK:
            if lparam == w.WM_LBUTTONUP:
                self.flyout.toggle(self.view)
            elif lparam == w.WM_RBUTTONUP:
                self._menu()
        elif message == self.taskbar_created:  # 资源管理器重启后要重新加图标
            self.added = False
            self.refresh()
        elif message == w.WM_DESTROY:
            self.flyout.close()
            self._notify(w.NIM_DELETE)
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
