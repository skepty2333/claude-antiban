"""闸门后台程序的真实组装：WFP、Clash 管道、出口查询、通知、状态文件，加上主循环。

由计划任务以最高权限启动（gate.py run）。判断逻辑在 watcher.py。
"""
from __future__ import annotations

import ctypes
import ipaddress
import json
import logging
import logging.handlers
import os
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import clash_api as ca
import claude_paths as cp
import netchecks as nc
import verdict as vd
import wfp
from watcher import TICK, Deps, Watcher, safe_tick

STATE_DIR = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "claude-antiban-gate"
STATE_FILE = STATE_DIR / "state.json"
LOG_FILE = STATE_DIR / "gate.log"
MUTEX_NAME = "Local\\claude-antiban-gate"
CHECK_TIMEOUT = 2.0
PREVIOUS_EXIT_WAIT = 20.0  # 秒：等上一个后台程序退干净；gate.py install 最多等 30 秒出结论
WAIT_OBJECT_0, WAIT_ABANDONED = 0x0, 0x80
POWERSHELL = cp.POWERSHELL
TOAST_APP = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"
TOAST_SCRIPT = (
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] "
    "> $null; "
    "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
    "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
    "$x = $t.GetElementsByTagName('text'); "
    "$x.Item(0).AppendChild($t.CreateTextNode($env:GATE_TITLE)) > $null; "
    "$x.Item(1).AppendChild($t.CreateTextNode($env:GATE_BODY)) > $null; "
    f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{TOAST_APP}')"
    ".Show([Windows.UI.Notifications.ToastNotification]::new($t))"
)
log = logging.getLogger("gate")


def with_timeout(fn: Callable[[], Any], seconds: float) -> Any:
    """在线程里跑 fn，超时就抛 TimeoutError（管道读写本身没有超时）。"""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - 原样交给调用方
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise TimeoutError(f"Clash 的控制接口 {seconds:g} 秒没有回应")
    if "error" in box:
        raise box["error"]
    return box["value"]


class ClashReader:
    """每次调用读一遍 Clash；控制接口出错时下次重新找（Clash 重启后管道名会变）。"""

    def __init__(self) -> None:
        self.ctrl: ca.Controller | None = None
        self.fake: ipaddress.IPv4Network = ca.DEFAULT_FAKE_IP

    def _read(self) -> tuple[vd.Verdict, str | None]:
        if self.ctrl is None:
            self.ctrl, runtime = ca.current_controller()
            self.fake = ca.fake_ip_net(runtime)
        try:
            configs, rules, proxies = ca.snapshot(self.ctrl)
        except ca.ClashError:
            self.ctrl = None
            raise
        return vd.evaluate(configs, rules, proxies), ca.proxy_url(configs)

    def __call__(self) -> tuple[vd.Verdict, str | None]:
        return with_timeout(self._read, CHECK_TIMEOUT)


class WfpFilters:
    """watcher.Filters 的真实实现：阻止过滤器持久，放行过滤器挂在本进程的动态会话上。"""

    def __init__(self, fake: Callable[[], ipaddress.IPv4Network]):
        self.fake = fake
        self.persistent = wfp.Engine()
        self.persistent.ensure_base()
        self.session = wfp.Engine(dynamic=True)

    def block(self, path: str) -> str | None:
        return self.persistent.add_block(path)

    def unblock(self, app: str) -> None:
        self.persistent.remove_app(app)

    def allow(self, path: str) -> list[int]:
        return self.session.add_permits(path, self.fake())

    def disallow(self, ids: list[int]) -> None:
        self.session.delete_ids(ids)

    def close(self) -> None:
        self.session.close()
        self.persistent.close()


def exit_country(proxy: str) -> str | None:
    """经代理查出口国家：先问 Cloudflare，再问 ipinfo.io。不碰 Claude 的域名。"""
    loc = nc.cloudflare_colo(proxy).get("loc")
    if loc:
        return str(loc).upper()
    try:
        country = nc.GEO_SOURCES["ipinfo.io"](proxy).get("country")
    except Exception:  # noqa: BLE001 - 查不到就是 None
        return None
    return str(country).upper() if country else None


def write_state(state: dict, path: Path = STATE_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, path)


def read_state(path: Path = STATE_FILE) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def toast_command(title: str, body: str) -> tuple[list[str], dict[str, str]]:
    """弹 Windows 通知的命令；文字经环境变量传，免得引号出问题。"""
    env = {**os.environ, "GATE_TITLE": title, "GATE_BODY": body}
    return [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", TOAST_SCRIPT], env


def notify(title: str, body: str) -> None:
    log.info("通知：%s %s", title, body)
    args, env = toast_command(title, body)
    try:
        subprocess.Popen(args, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        log.warning("通知没弹出来：%s", exc)


def _logged_state(state: dict) -> None:
    write_state(state)
    if state.get("reasons"):
        log.info("状态：%s", "；".join(state["reasons"]))


def _kernel32() -> Any:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    kernel32.ReleaseMutex.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    return kernel32


def single_instance(name: str = MUTEX_NAME, wait: float = PREVIOUS_EXIT_WAIT) -> Any:
    """同一用户只跑一个后台程序：拿到互斥体返回句柄，另一个在跑就返回 None。

    计划任务的 /End 返回时旧进程可能还没退干净，紧接着 /Run 起来的新进程要等它，
    不能看到互斥体还在就退出（那样 Claude 会一直断网，直到 5 分钟后计划任务再拉起来）。
    旧进程被强行结束时互斥体变成"被遗弃"，等待方照样能拿到。
    gate.py 暂停、卸载前也用它确认后台程序真的退出了。
    """
    kernel32 = _kernel32()
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return None
    if kernel32.WaitForSingleObject(handle, int(wait * 1000)) in (WAIT_OBJECT_0, WAIT_ABANDONED):
        return handle
    kernel32.CloseHandle(handle)
    return None


def release_instance(handle: Any) -> None:
    kernel32 = _kernel32()
    kernel32.ReleaseMutex(handle)
    kernel32.CloseHandle(handle)


def _setup_logging() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def build_deps(reader: ClashReader, filters: WfpFilters, pool: ThreadPoolExecutor) -> Deps:
    return Deps(check=reader, exit_country=exit_country, submit=pool.submit, running=cp.running_images,
                installed=lambda: cp.installed_paths(os.environ, cp.appx_location(), shutil.which),
                exists=os.path.exists, filters=filters, notify=notify, write_state=_logged_state, wall=time.time)


def main(stop: threading.Event | None = None) -> int:
    mutex = single_instance()
    _setup_logging()
    if mutex is None:
        log.info("已经有一个后台程序在运行，pid %s 退出", os.getpid())
        return 0
    stop = stop or threading.Event()
    reader = ClashReader()
    try:
        filters = WfpFilters(lambda: reader.fake)
    except OSError as exc:
        log.error("打不开 WFP：%s", exc)
        write_state({"safe": False, "reasons": [f"闸门打不开 WFP（需要管理员权限）：{exc}"], "updated": time.time()})
        return 1
    log.info("后台程序启动，pid %s", os.getpid())
    pool = ThreadPoolExecutor(max_workers=2)
    watcher = Watcher(build_deps(reader, filters, pool))
    try:
        while not stop.is_set():
            started = time.monotonic()
            safe_tick(watcher, started)
            stop.wait(max(0.05, TICK - (time.monotonic() - started)))
    finally:
        filters.close()
        pool.shutdown(wait=False, cancel_futures=True)
        write_state({"safe": False, "reasons": ["后台程序已退出"], "updated": time.time(), "stopped": True})
        log.info("后台程序退出")
    return 0
