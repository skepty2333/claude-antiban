"""闸门：找出 Claude 程序的路径。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "gate"))
import claude_paths as cp  # noqa: E402


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    return path


def test_installed_paths_covers_every_known_place(tmp_path):
    appdata, home, appx = tmp_path / "Roaming", tmp_path / "home", tmp_path / "WindowsApps" / "Claude_1.0_x64__x"
    code_a = touch(appdata / "Claude" / "claude-code" / "2.1.330" / "aaa" / "claude.exe")
    code_b = touch(appdata / "Claude" / "claude-code" / "2.1.334" / "bbb" / "claude.exe")
    touch(appdata / "Claude" / "claude-code" / "2.1.334" / "bbb" / "other.exe")
    cli = touch(home / ".local" / "bin" / "claude.exe")
    desktop = touch(appx / "app" / "claude.exe")
    elsewhere = touch(tmp_path / "tools" / "claude.exe")
    env = {"APPDATA": str(appdata), "USERPROFILE": str(home)}
    found = cp.installed_paths(env, str(appx), lambda name: str(elsewhere))
    assert found == {str(code_a), str(code_b), str(cli), str(desktop), str(elsewhere)}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths ignore case")
def test_installed_paths_drops_case_duplicates(tmp_path):
    cli = touch(tmp_path / "home" / ".local" / "bin" / "claude.exe")
    found = cp.installed_paths({"USERPROFILE": str(tmp_path / "home")}, None, lambda name: str(cli)[:-3] + "EXE")
    assert len(found) == 1


def test_installed_paths_skips_missing_places(tmp_path):
    assert cp.installed_paths({}, None, lambda name: None) == set()
    assert cp.installed_paths({"APPDATA": str(tmp_path)}, str(tmp_path / "nope"), lambda name: None) == set()


def test_which_result_counts_only_when_it_is_claude_exe(tmp_path):
    shim = touch(tmp_path / "npm" / "claude.cmd")
    assert cp.installed_paths({}, None, lambda name: str(shim)) == set()


def test_npm_install_is_detected(tmp_path):
    assert cp.npm_claude(lambda name: str(tmp_path / "npm" / "claude.CMD")) == str(tmp_path / "npm" / "claude.CMD")
    assert cp.npm_claude(lambda name: str(tmp_path / "bin" / "claude.exe")) is None
    assert cp.npm_claude(lambda name: None) is None


def test_appx_location_reads_powershell_output():
    def run(args, **kwargs):
        assert "Get-AppxPackage" in args[-1]
        return subprocess.CompletedProcess(args, 0, stdout="C:\\Program Files\\WindowsApps\\Claude_1\r\n", stderr="")

    assert cp.appx_location(run) == "C:\\Program Files\\WindowsApps\\Claude_1"


@pytest.mark.parametrize("result", [
    subprocess.CompletedProcess([], 0, stdout="\r\n", stderr=""),
    subprocess.CompletedProcess([], 1, stdout="x", stderr="boom"),
])
def test_appx_location_missing(result):
    assert cp.appx_location(lambda args, **kwargs: result) is None


def test_appx_location_opens_no_console_window():
    # 后台程序用 pythonw 运行、没有控制台，子进程不带这个标志就会弹出一个 PowerShell 窗口
    seen = {}

    def run(args, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    cp.appx_location(run)
    assert seen.get("creationflags", 0) & cp.NO_WINDOW == cp.NO_WINDOW != 0


def test_appx_location_survives_powershell_failure():
    def run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 1)

    assert cp.appx_location(run) is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_running_images_returns_existing_claude_paths():
    images = cp.running_images()
    assert all(Path(p).name.lower() == "claude.exe" for p in images)
