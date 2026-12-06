"""托盘图标：状态文件 → 颜色、悬停文字、详情；图标像素；开机自启的命令。"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "gate"))
import tray  # noqa: E402
import tray_flyout  # noqa: E402
import tray_icon  # noqa: E402

NOW = 1_700_000_100.0


def state(**overrides):
    base = {"safe": True, "reasons": [], "nodes": ["美国 01"], "exit_country": "US",
            "paths": [r"C:\x\claude.exe"], "updated": NOW - 1}
    return {**base, **overrides}


def test_safe_is_green_and_says_the_gate_is_not_what_blocks_claude():
    v = tray.view(state(), NOW)
    assert v.level == "ok"
    assert "放行" in v.tip and "US" in v.tip
    assert "未拦截" in v.detail


def test_unsafe_is_red_and_names_the_reason():
    v = tray.view(state(safe=False, reasons=["Clash 是直连模式"]), NOW)
    assert v.level == "cut"
    assert "Clash 是直连模式" in v.tip
    assert "已阻断" in v.detail and "其他程序不受影响" in v.detail


def test_checking_exit_country_is_its_own_state():
    v = tray.view(state(safe=False, reasons=["正在确认出口地区"]), NOW)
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


def bgra_rows(data: bytes, size: int) -> list[list[tuple[int, int, int, int]]]:
    """图标资源里的像素，按存储顺序（从下往上）一行一行。"""
    pixels = data[40:40 + size * size * 4]
    return [[tuple(pixels[(y * size + x) * 4:][:4]) for x in range(size)] for y in range(size)]


@pytest.mark.parametrize("size", [16, 20, 24, 32])
def test_icon_resource_layout(size):
    data = tray_icon.icon_resource(size, "ok")
    header_size, width, height, planes, bits = struct.unpack_from("<IiiHH", data)
    assert (header_size, width, height, planes, bits) == (40, size, size * 2, 1, 32)  # 高度是 XOR + AND 两张图
    assert len(data) == 40 + size * size * 4 + ((size + 31) // 32) * 4 * size  # AND 掩码每行 4 字节对齐


@pytest.mark.parametrize("level", sorted(tray_icon.STYLES))
def test_each_state_is_a_shield_with_a_white_symbol_in_its_own_colour(level):
    size = 24
    rows = bgra_rows(tray_icon.icon_resource(size, level), size)
    assert all(rows[y][x][3] == 0 for y in (0, size - 1) for x in (0, size - 1))  # 四个角透明
    opaque = [p for row in rows for p in row if p[3] == 255]
    white = [p for p in opaque if min(p[:3]) > 230]
    fill = [p for p in opaque if min(p[:3]) < 200]
    assert white and fill
    blue, green, red = (sum(p[i] for p in fill) / len(fill) for i in range(3))
    expected = {"ok": green > red and green > blue, "pending": red > blue and green > blue,
                "cut": red > green and red > blue, "down": red > green and red > blue,
                "paused": max(red, green, blue) - min(red, green, blue) < 30}
    assert expected[level]


def test_states_sharing_a_colour_have_different_symbols():
    assert tray_icon.icon_resource(24, "cut") != tray_icon.icon_resource(24, "down")


def test_icon_is_stored_bottom_up_so_the_shield_point_is_at_the_bottom():
    size = 32
    rows = bgra_rows(tray_icon.icon_resource(size, "paused"), size)
    width = [sum(p[3] > 0 for p in row) for row in rows]
    assert width[2] < width[size * 3 // 4]  # 存储的第 3 行是图的底部：盾尖，窄


def test_autostart_runs_the_installed_tray_without_a_console():
    command = tray.autostart_command(r"C:\Py\pythonw.exe", Path(r"C:\Program Files\claude-antiban-gate\gate.py"))
    assert command == r'"C:\Py\pythonw.exe" -I "C:\Program Files\claude-antiban-gate\gate.py" tray'


def test_toggle_runs_gate_in_a_visible_window_that_waits_for_a_key():
    line = tray.gate_command_line(r"C:\Py\python.exe", Path(r"C:\Program Files\claude-antiban-gate\gate.py"), "pause")
    assert line == r'cmd.exe /c ""C:\Py\python.exe" "C:\Program Files\claude-antiban-gate\gate.py" pause & pause"'


def test_view_splits_into_title_lines_and_hint_for_the_panel():
    v = tray.view(state(), NOW)
    assert v.title == "已放行"
    assert v.lines[0].startswith("网络闸门：") and v.hint.startswith("说明：")
    assert v.detail == "\n".join(v.lines) + "\n\n" + v.hint


def test_panel_opens_above_a_bottom_taskbar_near_the_icon():
    # 2560x1600 的屏幕，底部任务栏 72 像素；点在右下角的托盘图标上
    x, y = tray_flyout.position(cursor=(2400, 1560), size=(700, 400), work=(0, 0, 2560, 1528), margin=21, offset=42)
    assert x == 2560 - 21 - 700  # 靠右，但不出屏幕
    assert y + 400 <= 1528 - 21  # 在任务栏上面


def test_panel_opens_below_a_top_menu_bar():
    # 托盘图标在屏幕顶部的菜单栏里（比如仿 Mac 的桌面）
    x, y = tray_flyout.position(cursor=(1200, 15), size=(700, 400), work=(0, 0, 2560, 1600), margin=21, offset=42)
    assert y == 15 + 42 + 21
    assert x == 1200 - 350  # 以点击位置为中心


def test_panel_taller_than_the_screen_starts_at_the_top_margin():
    assert tray_flyout.position(cursor=(1200, 690), size=(400, 900), work=(0, 0, 1280, 700),
                                margin=10, offset=20)[1] == 10


def test_panel_body_does_not_repeat_the_gate_name():
    body = tray_flyout.body_text(tray.view(state(), NOW))
    assert not body.startswith("网络闸门") and body.startswith("运行中，已放行")


@pytest.mark.parametrize("level", sorted(tray_icon.STYLES))
def test_panel_colours_follow_the_system_theme(level):
    light, dark = tray_flyout.colours(level, False), tray_flyout.colours(level, True)
    brightness = [sum((c >> s) & 0xFF for s in (0, 8, 16)) for c in (light["bg"], dark["bg"])]
    assert brightness[0] > 600 and brightness[1] < 200
    assert light["accent"] != dark["accent"]


def test_click_that_closed_the_panel_does_not_reopen_it():
    assert tray_flyout.suppressed(now=10.2, closed_at=10.0)
    assert not tray_flyout.suppressed(now=11.0, closed_at=10.0)


@pytest.mark.parametrize(("path", "label"), [
    (r"D:\WindowsApps\Claude_18.35363.2.0_x64__pzs8sxrjxfjjc\app\claude.exe", "Claude 桌面端 18.35363.2.0"),
    (r"C:\Program Files\WindowsApps\Claude_1.2.3.0_x64__abc\app\claude.exe", "Claude 桌面端 1.2.3.0"),
    (r"C:\Users\u\AppData\Roaming\Claude\claude-code\2.1.335\b4d854cb6e07\claude.exe",
     "桌面端内置 Claude Code 2.1.335"),
    (r"C:\Users\u\.local\bin\claude.EXE", "Claude Code 命令行"),
    (r"E:\tools\claude.exe", r"E:\tools\claude.exe"),
])
def test_panel_names_programs_instead_of_long_paths(path, label):
    assert tray.program_label(path) == label


def test_panel_lines_use_program_names_and_drop_flag_emoji():
    v = tray.view(state(nodes=["\U0001F1FA\U0001F1F8 美国 Verizon · 主线"],
                        paths=[r"C:\Users\u\.local\bin\claude.EXE"]), NOW)
    text = "\n".join(v.lines)
    assert "Claude Code 命令行" in text and ".local" not in text
    assert "当前节点：美国 Verizon · 主线" in text


def test_close_button_sits_in_the_top_right_corner():
    left, top, right, bottom = tray_flyout.close_button(width=665, size=49, inset=14)
    assert (right, top) == (665 - 14, 14)
    assert right - left == bottom - top == 49


def test_mouse_position_is_read_as_signed_16_bit_values():
    assert tray_flyout.mouse_xy((20 << 16) | 30) == (30, 20)
    assert tray_flyout.mouse_xy((0xFFFF << 16) | 0xFFFE) == (-2, -1)  # 多显示器时可能是负数


def test_click_inside_the_close_button_only():
    rect = (10, 10, 20, 20)
    assert tray_flyout.inside(rect, 15, 15)
    assert not tray_flyout.inside(rect, 20, 15) and not tray_flyout.inside(rect, 9, 15)
