"""网络闸门的命令：计划任务、复制清单、状态文字。"""
from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "gate"))
import gate  # noqa: E402

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
NOW = 1_700_000_100.0


def parsed_task() -> ET.Element:
    text = gate.task_xml("PC\\me & you", r"C:\Py\pythonw.exe", Path(r"C:\Program Files\claude-antiban-gate\gate.py"))
    return ET.fromstring(text.split("\n", 1)[1])


def test_task_runs_elevated_at_logon_and_restarts_every_five_minutes():
    task = parsed_task()
    assert task.find("t:Principals/t:Principal/t:RunLevel", NS).text == "HighestAvailable"
    assert task.find("t:Triggers/t:LogonTrigger/t:UserId", NS).text == "PC\\me & you"
    assert task.find("t:Triggers/t:TimeTrigger/t:Repetition/t:Interval", NS).text == "PT5M"
    assert task.find("t:Settings/t:MultipleInstancesPolicy", NS).text == "IgnoreNew"
    assert task.find("t:Settings/t:ExecutionTimeLimit", NS).text == "PT0S"


def test_task_runs_the_installed_copy_isolated():
    task = parsed_task()
    assert task.find("t:Actions/t:Exec/t:Command", NS).text == r"C:\Py\pythonw.exe"
    assert task.find("t:Actions/t:Exec/t:Arguments", NS).text == \
        r'-I "C:\Program Files\claude-antiban-gate\gate.py" run'


def test_copy_plan_takes_shared_modules_from_scripts(tmp_path):
    scripts = tmp_path / "scripts"
    (scripts / "gate").mkdir(parents=True)
    plan = gate.copy_plan(scripts / "gate")
    names = [name for _, name in plan]
    assert names == [*gate.GATE_MODULES, *gate.SHARED_MODULES]
    assert dict((name, src) for src, name in plan)["netchecks.py"] == scripts / "netchecks.py"
    assert dict((name, src) for src, name in plan)["wfp.py"] == scripts / "gate" / "wfp.py"


def test_copy_plan_from_an_installed_copy(tmp_path):
    (tmp_path / "netchecks.py").write_text("", encoding="utf-8")
    plan = dict((name, src) for src, name in gate.copy_plan(tmp_path))
    assert plan["netchecks.py"] == tmp_path / "netchecks.py"


def test_every_listed_module_exists_in_the_repo():
    for source, _ in gate.copy_plan(Path(gate.__file__).resolve().parent):
        assert source.is_file(), source


def state(**changes) -> dict:
    base = {"safe": True, "reasons": [], "nodes": ["美国 主线"], "exit_country": "US",
            "paths": [r"C:\a\claude.exe"], "updated": NOW - 2}
    return {**base, **changes}


def test_status_not_installed():
    lines = gate.status_lines(None, False, NOW, None)
    assert lines == ["网络闸门：没装。这是可选的 Windows 加固，见 README 的「网络闸门」一节。"]


def test_status_safe_lists_paths():
    text = "\n".join(gate.status_lines(state(), True, NOW, None))
    assert "现在安全" in text and "美国 主线" in text and "US" in text and r"C:\a\claude.exe" in text


def test_status_unsafe_shows_reasons():
    text = "\n".join(gate.status_lines(state(safe=False, reasons=["Clash 是直连模式"]), True, NOW, None))
    assert "断网：Clash 是直连模式" in text


def test_status_stale_or_stopped_means_watcher_is_down():
    for broken in (state(updated=NOW - 60), state(stopped=True), None, {"safe": True}):
        text = "\n".join(gate.status_lines(broken, True, NOW, None))
        assert "没在运行" in text and "一直断网" in text


def test_status_paused_is_not_reported_as_broken():
    paused = {"safe": False, "paused": True, "reasons": [], "updated": NOW - 86400}
    text = "\n".join(gate.status_lines(paused, True, NOW, None))
    assert "已暂停" in text and "resume" in text
    assert "一直断网" not in text


class FakeEngine:
    def __init__(self, events):
        self.events = events

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def delete_all(self):
        self.events.append("delete_all")


@pytest.fixture
def recorded(monkeypatch):
    import service
    import tray
    import wfp

    events, states = [], []
    # 不能碰真的：会删掉本机的开机启动、关掉正在用的托盘图标
    monkeypatch.setattr(tray, "set_autostart", lambda command: events.append(f"autostart {command}"))
    monkeypatch.setattr(tray, "close_running", lambda: events.append("close tray"))
    monkeypatch.setattr(gate, "_run", lambda args: events.append(" ".join(args[1:2] + args[-1:])) or
                        subprocess.CompletedProcess(args, 0, "", ""))
    monkeypatch.setattr(wfp, "Engine", lambda: FakeEngine(events))
    monkeypatch.setattr(service, "single_instance", lambda: events.append("wait for watcher") or 7)
    monkeypatch.setattr(service, "release_instance", lambda handle: events.append(f"release {handle}"))
    monkeypatch.setattr(service, "write_state", lambda state, *a: states.append(state))
    monkeypatch.setattr(gate.shutil, "rmtree", lambda *a, **k: events.append("rmtree"))
    return events, states


def test_pause_waits_for_the_watcher_to_exit_before_deleting_filters(recorded):
    events, states = recorded
    assert gate.pause() == 0
    assert events == ["/End claude-antiban-gate", "/Change /DISABLE", "wait for watcher", "delete_all", "release 7"]
    assert states[-1]["paused"] is True and states[-1]["safe"] is False


def test_uninstall_waits_for_the_watcher_to_exit_before_deleting_filters(recorded):
    events, _ = recorded
    assert gate.uninstall() == 0
    assert events[:5] == ["/End claude-antiban-gate", "/Delete /F", "wait for watcher", "delete_all", "release 7"]


def test_pause_and_resume_need_admin_and_resume_does_not_copy(monkeypatch):
    import wfp

    calls = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(wfp, "is_admin", lambda: True)
    monkeypatch.setattr(gate, "install", lambda copy=True: calls.append(("install", copy)) or 0)
    monkeypatch.setattr(gate, "pause", lambda: calls.append(("pause",)) or 0)
    assert gate.main(["pause"]) == 0 and gate.main(["resume"]) == 0
    assert calls == [("pause",), ("install", False)]


def test_tray_is_installed_with_the_gate():
    assert "tray.py" in [name for _, name in gate.copy_plan(Path(gate.__file__).parent)]


@pytest.mark.parametrize(("command", "code", "restarted"), [
    ("install", 0, True), ("resume", 0, True), ("install", 1223, False), ("pause", 0, False), ("uninstall", 0, False),
])
def test_tray_restarts_as_normal_user_after_install_or_resume(monkeypatch, command, code, restarted):
    import wfp

    calls = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(wfp, "is_admin", lambda: False)
    monkeypatch.setattr(gate, "_relaunch_elevated", lambda c: code)
    monkeypatch.setattr(gate, "_restart_tray", lambda: calls.append("tray"))
    assert gate.main([command]) == code
    assert calls == (["tray"] if restarted else [])


def test_tray_refuses_to_run_as_admin(monkeypatch, capsys):
    import wfp

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(wfp, "is_admin", lambda: True)
    assert gate.main(["tray"]) == 2
    assert "普通" in capsys.readouterr().out


def test_uninstall_removes_tray_autostart_and_closes_it(recorded):
    events, _ = recorded
    gate.uninstall()
    assert "autostart None" in events and "close tray" in events


def test_block_all_counts_programs_not_path_spellings():
    # 商店版应用的 C:\Program Files\WindowsApps 和 D:\WindowsApps 两种写法算出同一个程序标识
    same_app = {r"C:\Program Files\WindowsApps\Claude\claude.exe": "app-desktop",
                r"D:\WindowsApps\Claude\claude.exe": "app-desktop",
                r"C:\Users\u\.local\bin\claude.exe": "app-cli",
                r"C:\gone\claude.exe": None}

    class Engine:
        def add_block(self, path):
            return same_app[path]

    assert gate.block_all(Engine(), same_app) == {"app-desktop", "app-cli"}


def test_status_warns_about_npm_install():
    text = "\n".join(gate.status_lines(None, False, NOW, r"C:\npm\claude.cmd"))
    assert "npm" in text and "node.exe" in text


def test_settled_waits_for_a_fresh_definite_answer():
    started = NOW - 5
    assert not gate.settled(None, started)
    assert not gate.settled(state(updated=started - 1), started)
    assert not gate.settled(state(safe=False, reasons=["正在确认出口国家"]), started)
    assert gate.settled(state(safe=False, reasons=["Clash 是直连模式"]), started)
    assert gate.settled(state(), started)


def test_run_under_pythonw_has_no_stdout(monkeypatch):
    import service

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(service, "main", lambda: 0)
    assert gate.main(["run"]) == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_elevation_failure_is_not_reported_as_success():
    # 程序不存在时 Start-Process 直接报错，不会弹 UAC；和 UAC 被取消走的是同一条路
    env = {**os.environ, "GATE_PY": r"C:\nonexistent\gate-test.exe", "GATE_ARGS": "status"}
    result = subprocess.run([gate.POWERSHELL, "-NoProfile", "-Command", gate.ELEVATE_SCRIPT], env=env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode != 0
    assert result.stderr.strip() == ""


def test_non_windows_is_refused(monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "linux")
    assert gate.main(["status"]) == 2
    assert "只支持 Windows" in capsys.readouterr().out
