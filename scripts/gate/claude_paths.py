"""闸门：这台电脑上所有 Claude 程序的路径。

桌面端是商店版，路径里带版本号；桌面端自带的 Claude Code 在 %APPDATA%\\Claude\\claude-code\\<版本>\\<哈希>\\，
同一天能变两次。所以既扫安装位置，也看正在运行的 claude.exe 实际是哪个文件。
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable, Mapping

PROCESS = "claude.exe"
POWERSHELL = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0"
                 / "powershell.exe")
APPX_COMMAND = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
                "(Get-AppxPackage -Name Claude | Select-Object -First 1).InstallLocation")
NPM_SUFFIXES = (".cmd", ".ps1", ".bat", "")
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW：后台程序没有控制台，不加这个标志子进程会弹出窗口


def installed_paths(env: Mapping[str, str], appx: str | None, which: Callable[[str], str | None]) -> set[str]:
    """装在常见位置的 Claude 程序（文件存在才算）。"""
    found: list[Path] = []
    if env.get("APPDATA"):
        found += (Path(env["APPDATA"]) / "Claude" / "claude-code").glob(f"*/*/{PROCESS}")
    if env.get("USERPROFILE"):
        found.append(Path(env["USERPROFILE"]) / ".local" / "bin" / PROCESS)
    on_path = which("claude")
    if on_path and Path(on_path).name.lower() == PROCESS:
        found.append(Path(on_path))
    if appx:
        found.append(Path(appx) / "app" / PROCESS)
    unique = {os.path.normcase(str(path)): str(path) for path in found if path.is_file()}  # which 会把后缀写成大写
    return set(unique.values())


def npm_claude(which: Callable[[str], str | None]) -> str | None:
    """`claude` 是 npm 装的（跑在 node.exe 里，闸门管不住）时返回它的路径。"""
    on_path = which("claude")
    if on_path and Path(on_path).suffix.lower() in NPM_SUFFIXES:
        return on_path
    return None


def appx_location(run: Callable[..., Any] = subprocess.run) -> str | None:
    """桌面端（商店版）的安装目录；没装返回 None。PowerShell 较慢，别频繁调用。"""
    try:
        result = run([POWERSHELL, "-NoProfile", "-Command", APPX_COMMAND], capture_output=True,
                     encoding="utf-8", errors="replace", timeout=60, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    location = (result.stdout or "").strip()
    return location if result.returncode == 0 and location else None


# ---------------------------------------------------------------- 正在运行的 claude.exe

class _ProcessEntry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260)]


SNAPPROCESS = 0x2
QUERY_LIMITED = 0x1000
INVALID_HANDLE = ctypes.c_void_p(-1).value


def _kernel32() -> Any:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.OpenProcess.restype = wintypes.HANDLE
    return k32


def _claude_pids(k32: Any) -> list[int]:
    snap = k32.CreateToolhelp32Snapshot(SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE:
        return []
    entry, pids = _ProcessEntry(), []
    entry.dwSize = ctypes.sizeof(_ProcessEntry)
    try:
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == PROCESS:
                pids.append(entry.th32ProcessID)
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return pids


def _image(k32: Any, pid: int) -> str | None:
    handle = k32.OpenProcess(QUERY_LIMITED, False, pid)
    if not handle:
        return None
    try:
        buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        return buf.value if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)) else None
    finally:
        k32.CloseHandle(handle)


def running_images() -> set[str]:
    """正在运行的 claude.exe 实际是哪些文件（Windows 写法的完整路径）。"""
    if sys.platform != "win32":
        return set()
    k32 = _kernel32()
    return {image for image in (_image(k32, pid) for pid in _claude_pids(k32)) if image}
