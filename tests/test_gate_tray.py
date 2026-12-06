"""托盘图标：状态文件 → 颜色、悬停文字、详情；图标像素；开机自启的命令。"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "gate"))
import tray  # noqa: E402

NOW = 1_700_000_100.0


def state(**overrides):
    base = {"safe": True, "reasons": [], "nodes": ["美国 01"], "exit_country": "US",
            "paths": [r"C:\x\claude.exe"], "updated": NOW - 1}
    return {**base, **overrides}


def test_safe_is_green_and_says_the_gate_is_not_what_blocks_claude():
    v = tray.view(state(), NOW)
    assert v.level == "ok"
    assert "放行" in v.tip and "US" in v.tip
    assert "不在闸门" in v.detail


def test_unsafe_is_red_and_names_the_reason():
    v = tray.view(state(safe=False, reasons=["Clash 是直连模式"]), NOW)
    assert v.level == "cut"
    assert "Clash 是直连模式" in v.tip
    assert "是闸门拦的" in v.detail and "别的程序不受影响" in v.detail


def test_checking_exit_country_is_its_own_state():
    v = tray.view(state(safe=False, reasons=["正在确认出口国家"]), NOW)
    assert v.level == "pending"


def test_paused_is_grey():
    v = tray.view({"safe": False, "paused": True, "reasons": [], "updated": NOW - 3600}, NOW)
    assert v.level == "paused"
    assert "暂停" in v.tip


@pytest.mark.parametrize("s", [None, state(updated=NOW - 60), state(stopped=True), {"safe": True}])
def test_watcher_not_running_means_claude_stays_offline(s):
    v = tray.view(s, NOW)
    assert v.level == "down"
    assert "恢复闸门" in v.detail


def test_tooltip_fits_the_windows_limit_even_with_long_reasons():
    v = tray.view(state(safe=False, reasons=["很长的原因" * 60]), NOW)
    assert len(v.tip) <= tray.TIP_MAX


def test_menu_offers_resume_only_when_the_gate_is_not_running():
    assert tray.toggle_command("ok") == "pause"
    assert tray.toggle_command("cut") == "pause"
    assert tray.toggle_command("paused") == "resume"
    assert tray.toggle_command("down") == "resume"


def test_icon_is_a_filled_circle_with_transparent_corners():
    size = 16
    data = tray.icon_resource(size, (0x20, 0xA0, 0x40))
    header_size, width, height = struct.unpack_from("<IiI", data)
    assert (header_size, width, height) == (40, size, size * 2)  # 图标资源的高度是 XOR + AND 两张图
    pixels = data[40:40 + size * size * 4]
    corner = pixels[0:4]
    centre = pixels[(size // 2 * size + size // 2) * 4:][:4]
    assert corner[3] == 0
    assert centre == bytes((0x40, 0xA0, 0x20, 0xFF))  # BGRA
    assert len(data) == 40 + size * size * 4 + size * 4  # AND 掩码每行 4 字节对齐


def test_autostart_runs_the_installed_tray_without_a_console():
    command = tray.autostart_command(r"C:\Py\pythonw.exe", Path(r"C:\Program Files\claude-antiban-gate\gate.py"))
    assert command == r'"C:\Py\pythonw.exe" -I "C:\Program Files\claude-antiban-gate\gate.py" tray'


def test_toggle_runs_gate_in_a_visible_window_that_waits_for_a_key():
    line = tray.gate_command_line(r"C:\Py\python.exe", Path(r"C:\Program Files\claude-antiban-gate\gate.py"), "pause")
    assert line == r'cmd.exe /c ""C:\Py\python.exe" "C:\Program Files\claude-antiban-gate\gate.py" pause & pause"'
