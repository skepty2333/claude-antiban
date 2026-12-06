"""闸门后台程序的状态变化：用假的 WFP、假的 Clash、假的时钟一步步走。"""
from __future__ import annotations

import sys
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "gate"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import watcher as wt  # noqa: E402
from verdict import Verdict  # noqa: E402

SAFE = Verdict(True, (), ("美国 主线",), "🐟 漏网之鱼")
DIRECT_MODE = Verdict(False, ("Clash 是直连模式",))
PROXY = "http://127.0.0.1:7897"
DESKTOP = r"C:\Program Files\WindowsApps\Claude_1\app\claude.exe"
CODE = r"C:\Users\u\AppData\Roaming\Claude\claude-code\2.1.334\h\claude.exe"


class FakeFilters:
    def __init__(self) -> None:
        self.blocked: dict[str, str] = {}
        self.allowed: dict[str, list[int]] = {}
        self.missing: set[str] = set()
        self.next_id = 100
        self.log: list[tuple[str, str]] = []

    def block(self, path: str) -> str | None:
        if path in self.missing:
            return None
        app = path.lower().replace("c:\\program files\\windowsapps", "\\device\\v4\\windowsapps")
        self.blocked[app] = path
        self.log.append(("block", app))
        return app

    def unblock(self, app: str) -> None:
        self.blocked.pop(app, None)
        self.log.append(("unblock", app))

    def allow(self, path: str) -> list[int]:
        self.next_id += 1
        app = self.block(path)
        self.allowed[app] = [self.next_id]
        self.log.append(("allow", app))
        return [self.next_id]

    def disallow(self, ids: list[int]) -> None:
        for app, have in list(self.allowed.items()):
            if have == ids:
                del self.allowed[app]
                self.log.append(("disallow", app))


class Deferred:
    """submit 的假实现：任务先挂着，测试里手动完成。"""

    def __init__(self) -> None:
        self.pending: list[tuple[Callable[[], Any], Future]] = []

    def __call__(self, fn: Callable[[], Any]) -> Future:
        future: Future = Future()
        self.pending.append((fn, future))
        return future

    def finish_all(self) -> None:
        while self.pending:
            fn, future = self.pending.pop(0)
            future.set_result(fn())


class World:
    def __init__(self) -> None:
        self.reading: Any = (SAFE, PROXY)
        self.country: str | None = "US"
        self.running: set[str] = {DESKTOP}
        self.installed: set[str] = {DESKTOP, CODE}
        self.existing: set[str] = {DESKTOP, CODE}
        self.filters = FakeFilters()
        self.notes: list[str] = []
        self.states: list[dict] = []
        self.submit = Deferred()
        self.exit_calls: list[str] = []

    def check(self) -> Any:
        if isinstance(self.reading, Exception):
            raise self.reading
        return self.reading

    def exit_country(self, proxy: str) -> str | None:
        self.exit_calls.append(proxy)
        return self.country

    def deps(self) -> wt.Deps:
        return wt.Deps(check=self.check, exit_country=self.exit_country, submit=self.submit,
                       running=lambda: set(self.running), installed=lambda: set(self.installed),
                       exists=lambda p: p in self.existing, filters=self.filters,
                       notify=lambda title, body: self.notes.append(f"{title}|{body}"),
                       write_state=self.states.append, wall=lambda: 1_700_000_000.0)


def started(world: World) -> wt.Watcher:
    """跑到第一次出口确认完成、已经放行的状态。"""
    watcher = wt.Watcher(world.deps())
    watcher.tick(0.0)
    world.submit.finish_all()
    watcher.tick(0.5)
    world.submit.finish_all()
    watcher.tick(1.0)
    return watcher


def test_starts_cut_until_exit_country_is_known():
    world = World()
    watcher = wt.Watcher(world.deps())
    watcher.tick(0.0)
    assert world.filters.allowed == {}
    assert set(world.filters.blocked.values()) == {DESKTOP}  # 正在运行的先拦上，安装扫描在后台
    assert world.states[-1]["safe"] is False and wt.PENDING in world.states[-1]["reasons"][0]
    world.submit.finish_all()
    watcher.tick(0.5)
    world.submit.finish_all()
    watcher.tick(1.0)
    assert set(world.filters.blocked.values()) == {DESKTOP, CODE}
    assert len(world.filters.allowed) == 2 and world.states[-1]["safe"] is True
    assert world.exit_calls == [PROXY]
    assert world.notes == []  # 开机时短暂的"正在确认"不弹通知


def test_unsafe_removes_permits_and_notifies_once():
    world = World()
    watcher = started(world)
    world.reading = (DIRECT_MODE, PROXY)
    watcher.tick(1.5)
    assert world.filters.allowed == {}
    assert len(world.notes) == 1 and "直连模式" in world.notes[0]
    watcher.tick(2.0)
    assert len(world.notes) == 1


def test_recovery_is_announced_after_a_cut():
    world = World()
    watcher = started(world)
    world.reading = (DIRECT_MODE, PROXY)
    watcher.tick(1.5)
    world.reading = (SAFE, PROXY)
    watcher.tick(2.0)
    assert len(world.filters.allowed) == 2
    assert "恢复" in world.notes[-1]


def test_new_running_path_is_blocked_at_once_and_allowed_when_safe():
    world = World()
    watcher = started(world)
    newer = CODE.replace("2.1.334", "2.1.340")
    world.running.add(newer)
    watcher.tick(1.5)
    app = newer.lower()
    assert world.filters.blocked[app] == newer and app in world.filters.allowed


def test_new_path_while_unsafe_is_blocked_but_not_allowed():
    world = World()
    watcher = started(world)
    world.reading = (DIRECT_MODE, PROXY)
    newer = CODE.replace("2.1.334", "2.1.340")
    world.running.add(newer)
    watcher.tick(1.5)
    assert newer.lower() in world.filters.blocked and world.filters.allowed == {}


def test_node_change_rechecks_exit_and_cuts_meanwhile():
    world = World()
    watcher = started(world)
    world.reading = (Verdict(True, (), ("香港 01",), "🐟 漏网之鱼"), PROXY)
    world.country = "HK"
    watcher.tick(1.5)
    assert world.filters.allowed == {} and wt.PENDING in world.states[-1]["reasons"][0]
    world.submit.finish_all()
    watcher.tick(2.0)
    assert world.filters.allowed == {} and "HK" in world.states[-1]["reasons"][0]
    assert "HK" in world.notes[-1]


def test_exit_lookup_failure_cuts_and_retries_later():
    world = World()
    world.country = None
    watcher = wt.Watcher(world.deps())
    watcher.tick(0.0)
    world.submit.finish_all()
    watcher.tick(0.5)
    assert world.filters.allowed == {} and "无法确认出口地区" in world.states[-1]["reasons"][0]
    watcher.tick(5.0)
    assert world.submit.pending == []  # 15 秒内不重试
    world.country = "US"
    watcher.tick(0.5 + wt.EXIT_RETRY)
    world.submit.finish_all()
    watcher.tick(1.0 + wt.EXIT_RETRY)
    assert world.filters.allowed


def test_periodic_recheck_keeps_the_old_answer_meanwhile():
    world = World()
    watcher = started(world)
    later = 1.0 + wt.EXIT_RECHECK
    watcher.tick(later)
    assert world.submit.pending and world.filters.allowed  # 复查期间照常放行
    world.country = "CN"
    world.submit.finish_all()
    watcher.tick(later + 0.5)
    assert len(world.exit_calls) == 2
    assert world.filters.allowed == {} and "CN" in world.states[-1]["reasons"][0]


def test_stale_path_is_unblocked_on_rescan():
    world = World()
    watcher = started(world)
    world.running.clear()
    world.installed = {DESKTOP}
    world.existing = {DESKTOP}
    watcher.tick(1.0 + wt.RESCAN)
    world.submit.finish_all()
    watcher.tick(1.5 + wt.RESCAN)
    assert CODE.lower() not in world.filters.blocked and CODE.lower() not in world.filters.allowed
    assert ("unblock", CODE.lower()) in world.filters.log


def test_missing_file_is_skipped():
    world = World()
    world.filters.missing.add(CODE)
    watcher = started(world)
    assert set(world.filters.blocked.values()) == {DESKTOP}
    watcher.tick(1.5)


def test_clash_read_failure_is_unsafe():
    world = World()
    watcher = started(world)
    world.reading = TimeoutError("控制接口 2 秒没回应")
    watcher.tick(1.5)
    assert world.filters.allowed == {} and "无法读取 Clash" in world.states[-1]["reasons"][0]


def test_no_proxy_port_is_unsafe():
    world = World()
    world.reading = (SAFE, None)
    watcher = wt.Watcher(world.deps())
    watcher.tick(0.0)
    assert world.filters.allowed == {} and "代理端口" in world.states[-1]["reasons"][0]


def test_state_is_written_on_change_and_as_heartbeat():
    world = World()
    watcher = started(world)
    count = len(world.states)
    watcher.tick(1.5)
    assert len(world.states) == count
    watcher.tick(1.0 + wt.HEARTBEAT)
    assert len(world.states) == count + 1
    state = world.states[-1]
    assert state["paths"] == sorted([DESKTOP, CODE]) and state["exit_country"] == "US"
    assert state["nodes"] == ["美国 主线"] and state["updated"] == 1_700_000_000.0


def test_fail_closed_drops_every_permit():
    world = World()
    watcher = started(world)
    watcher.fail_closed("出错了")
    assert world.filters.allowed == {} and world.states[-1]["safe"] is False


def test_tick_errors_fail_closed_in_the_loop():
    world = World()
    watcher = started(world)

    def broken() -> set[str]:
        raise OSError("snapshot failed")

    watcher.deps = wt.Deps(**{**watcher.deps.__dict__, "running": broken})
    wt.safe_tick(watcher, 1.5)
    assert world.filters.allowed == {} and "snapshot failed" in world.states[-1]["reasons"][0]
