"""闸门后台程序的判断逻辑：每次 tick 看一遍 Clash 和 Claude 程序，决定放行还是断网。

只有逻辑，不碰真实的 WFP、管道和网络：这些由 service.py 组装好通过 Deps 传进来，测试里换成假的。
安全的条件：Clash 不会让 Claude 直连（verdict.py），并且出口国家已经确认、不在受限名单里。
出口查询较慢，放到后台做；结果出来之前、或者节点换了以后还没查完，一律按不安全处理。
"""
from __future__ import annotations

import os
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from findings import RESTRICTED
from verdict import Verdict

TICK = 0.5
RESCAN = 60
EXIT_RECHECK = 300
EXIT_RETRY = 15
HEARTBEAT = 5
PENDING = "正在确认出口地区"


class Filters(Protocol):
    def block(self, path: str) -> str | None: ...
    def unblock(self, app: str) -> None: ...
    def allow(self, path: str) -> list[int]: ...
    def disallow(self, ids: list[int]) -> None: ...


@dataclass(frozen=True)
class Deps:
    check: Callable[[], tuple[Verdict, str | None]]     # Clash 的判断和代理地址；出错就抛异常
    exit_country: Callable[[str], str | None]           # 经代理查到的出口国家代码
    submit: Callable[[Callable[[], Any]], Future]       # 放到后台做
    running: Callable[[], set[str]]
    installed: Callable[[], set[str]]
    exists: Callable[[str], bool]
    filters: Filters
    notify: Callable[[str, str], None]
    write_state: Callable[[dict], None]
    wall: Callable[[], float]


@dataclass
class _Exit:
    nodes: tuple[str, ...] | None = None    # 已经查过的节点
    country: str | None = None
    at: float = 0.0
    future: Future | None = None
    pending_nodes: tuple[str, ...] | None = None


@dataclass
class Watcher:
    deps: Deps
    covered: dict[str, str] = field(default_factory=dict)       # 程序标识 -> 路径（已加阻止）
    allowed: dict[str, list[int]] = field(default_factory=dict)  # 程序标识 -> 放行过滤器编号
    _seen: set[str] = field(default_factory=set)
    _next_scan: float = 0.0
    _scan: Future | None = None
    _exit: _Exit = field(default_factory=_Exit)
    _last: tuple[bool, tuple[str, ...]] | None = None
    _last_write: float = float("-inf")
    _announced_cut: bool = False

    # -------------------------------------------------------------- 程序路径

    def _cover(self, path: str) -> None:
        key = os.path.normcase(path)
        if key in self._seen:
            return
        app = self.deps.filters.block(path)
        if app is None:
            return
        self._seen.add(key)
        self.covered.setdefault(app, path)

    def _drop(self, app: str) -> None:
        ids = self.allowed.pop(app, None)
        if ids:
            self.deps.filters.disallow(ids)
        self.deps.filters.unblock(app)
        path = self.covered.pop(app)
        self._seen.discard(os.path.normcase(path))

    def _collect_scan(self, running: set[str]) -> None:
        if not (self._scan and self._scan.done()):
            return
        installed, self._scan = self._scan.result(), None
        present = {os.path.normcase(p) for p in installed | running}
        for app, path in list(self.covered.items()):
            if os.path.normcase(path) not in present and not self.deps.exists(path):
                self._drop(app)
        for path in installed:
            self._cover(path)

    def _refresh_paths(self, now: float) -> None:
        running = self.deps.running()
        for path in running:
            self._cover(path)
        self._collect_scan(running)
        if now >= self._next_scan and self._scan is None:
            self._scan = self.deps.submit(self.deps.installed)
            self._next_scan = now + RESCAN

    # -------------------------------------------------------------- 出口国家

    def _start_exit_check(self, nodes: tuple[str, ...], proxy: str) -> None:
        self._exit.pending_nodes = nodes
        self._exit.future = self.deps.submit(lambda: self.deps.exit_country(proxy))

    def _collect_exit(self, now: float) -> None:
        ex = self._exit
        if not (ex.future and ex.future.done()):
            return
        try:
            country = ex.future.result()
        except Exception:  # noqa: BLE001 - 查询失败按"查不到"处理
            country = None
        ex.nodes, ex.country, ex.at, ex.future = ex.pending_nodes, (country or None), now, None

    def _exit_problem(self, nodes: tuple[str, ...], proxy: str, now: float) -> str | None:
        ex = self._exit
        self._collect_exit(now)
        if ex.nodes != nodes:
            if ex.future is None or ex.pending_nodes != nodes:
                self._start_exit_check(nodes, proxy)
            return PENDING
        idle = ex.future is None
        if ex.country is None:
            if idle and now - ex.at >= EXIT_RETRY:
                self._start_exit_check(nodes, proxy)
            return f"无法确认出口地区，{EXIT_RETRY} 秒后重试"
        if idle and now - ex.at >= EXIT_RECHECK:
            self._start_exit_check(nodes, proxy)  # 复查期间沿用上次的结果
        if ex.country.upper() in RESTRICTED:
            return f"出口地区为 {ex.country.upper()}，不在 Claude 的服务范围内"
        return None

    # -------------------------------------------------------------- 判断和执行

    def _decide(self, now: float) -> tuple[bool, tuple[str, ...]]:
        try:
            verdict, proxy = self.deps.check()
        except Exception as exc:  # noqa: BLE001 - 读不到就是不安全
            return False, (f"无法读取 Clash 状态：{exc}",)
        if not verdict.safe:
            return False, verdict.reasons or ("Clash 状态不满足安全条件",)
        if not proxy:
            return False, ("Clash 未开启代理端口",)
        problem = self._exit_problem(verdict.nodes, proxy, now)
        return (False, (problem,)) if problem else (True, ())

    def _apply(self, safe: bool) -> None:
        if not safe:
            for app in list(self.allowed):
                self.deps.filters.disallow(self.allowed.pop(app))
            return
        for app, path in self.covered.items():
            if app not in self.allowed:
                self.allowed[app] = self.deps.filters.allow(path)

    def _announce(self, safe: bool, reasons: tuple[str, ...]) -> None:
        if safe:
            if self._announced_cut:
                self.deps.notify("Claude 网络已恢复", "Clash 状态已恢复正常，Claude 可经由代理联网。")
            self._announced_cut = False
            return
        if reasons and not reasons[0].startswith(PENDING):
            self.deps.notify("Claude 网络已阻断", reasons[0])
            self._announced_cut = True

    def _report(self, safe: bool, reasons: tuple[str, ...], nodes: tuple[str, ...], now: float) -> None:
        changed = (safe, reasons) != self._last
        if changed:
            self._announce(safe, reasons)
        if changed or now - self._last_write >= HEARTBEAT:
            self._last, self._last_write = (safe, reasons), now
            self.deps.write_state({
                "safe": safe, "reasons": list(reasons), "nodes": list(nodes),
                "exit_country": self._exit.country, "paths": sorted(self.covered.values()),
                "updated": self.deps.wall(), "pid": os.getpid(),
            })

    def tick(self, now: float) -> None:
        self._refresh_paths(now)
        safe, reasons = self._decide(now)
        self._apply(safe)
        self._report(safe, reasons, self._exit.nodes or (), now)

    def fail_closed(self, reason: str, now: float = 0.0) -> None:
        """出错时撤掉全部放行。"""
        for app in list(self.allowed):
            try:
                self.deps.filters.disallow(self.allowed.pop(app))
            except Exception:  # noqa: BLE001 - 删不掉的放行会在后台程序退出时由 Windows 删掉
                pass
        self._report(False, (reason,), (), now)


def safe_tick(watcher: Watcher, now: float) -> None:
    """后台循环用：tick 出任何错都按断网处理，循环继续。"""
    try:
        watcher.tick(now)
    except Exception as exc:  # noqa: BLE001
        watcher.fail_closed(f"闸门内部错误，已阻断 Claude 的网络连接：{exc}", now)
