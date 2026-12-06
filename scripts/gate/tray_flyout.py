"""左键点托盘图标弹出的状态面板，样式参照 Windows 11 的托盘面板：圆角、阴影、跟随系统深浅色，没有提示音。

不用 MessageBox：它按图标类型固定播放系统提示音，无法关闭。面板出现在点击位置附近
（任务栏在底部时在图标上方，菜单栏在顶部时在图标下方），点面板以外的地方或按 Esc 关闭。
"""
from __future__ import annotations

import ctypes
import logging
import time
from ctypes import wintypes as wt

import tray_icon
import winapi as w

CLASS_NAME = "ClaudeAntibanGateFlyout"
TITLE = "Claude 网络闸门"
GATE_PREFIX = "网络闸门："
WIDTH, PAD, GAP, ICON, MARGIN, OFFSET = 380, 18, 12, 32, 12, 24  # 96 DPI 下的像素
CLOSE, CLOSE_INSET, CLOSE_RADIUS = 28, 8, 4
CLOSE_GLYPH, GLYPH_FONT = "", "Segoe MDL2 Assets"  # Windows 10/11 自带的图标字体里的"关闭"
REOPEN_GUARD = 0.5  # 秒：点托盘图标让面板失去焦点而关闭时，同一次点击不再把它打开
LIGHT = {"bg": (0xF9, 0xF9, 0xF9), "text": (0x1B, 0x1B, 0x1B), "secondary": (0x5F, 0x5F, 0x5F),
         "separator": (0xE3, 0xE3, 0xE3), "hover": (0xE6, 0xE6, 0xE6)}
DARK = {"bg": (0x2B, 0x2B, 0x2B), "text": (0xF3, 0xF3, 0xF3), "secondary": (0xB3, 0xB3, 0xB3),
        "separator": (0x42, 0x42, 0x42), "hover": (0x3D, 0x3D, 0x3D)}
WRAP = w.DT_WORDBREAK | w.DT_EDITCONTROL | w.DT_NOPREFIX
ONE_LINE = w.DT_SINGLELINE | w.DT_VCENTER | w.DT_END_ELLIPSIS | w.DT_NOPREFIX
THEME_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
log = logging.getLogger("tray")


def rgb(colour: tuple[int, int, int]) -> int:
    red, green, blue = colour
    return red | green << 8 | blue << 16  # COLORREF


def colours(level: str, dark: bool) -> dict[str, int]:
    """面板配色；状态文字用盾牌的颜色，深色模式取亮的一端，浅色模式取暗的一端。"""
    top, bottom, _ = tray_icon.STYLES[level]
    base = DARK if dark else LIGHT
    return {**{name: rgb(value) for name, value in base.items()}, "accent": rgb(top if dark else bottom)}


def position(cursor: tuple[int, int], size: tuple[int, int], work: tuple[int, int, int, int],
             margin: int, offset: int) -> tuple[int, int]:
    """面板左上角坐标：水平以点击位置为中心，上下看图标在屏幕哪一半，整体不出工作区。"""
    (cx, cy), (width, height), (left, top, right, bottom) = cursor, size, work
    x = min(max(cx - width // 2, left + margin), right - margin - width)
    if cy >= (top + bottom) / 2:  # 图标在下方（Windows 任务栏）：面板放在上面
        y = min(bottom, cy - offset) - margin - height
    else:  # 图标在上方（顶部菜单栏）：面板放在下面
        y = max(top, cy + offset) + margin
    return x, max(top + margin, min(y, bottom - margin - height))


def body_text(view) -> str:
    lines = list(view.lines)
    if lines and lines[0].startswith(GATE_PREFIX):  # 标题已经写了"Claude 网络闸门"
        lines[0] = lines[0][len(GATE_PREFIX):]
    return "\n".join(lines)


def close_button(width: int, size: int, inset: int) -> tuple[int, int, int, int]:
    """右上角关闭按钮的矩形（客户区坐标）。"""
    return width - inset - size, inset, width - inset, inset + size


def mouse_xy(lparam: int) -> tuple[int, int]:
    """鼠标消息 lParam 里的坐标，低 16 位是 x、高 16 位是 y，都是有符号数。"""
    x, y = lparam & 0xFFFF, (lparam >> 16) & 0xFFFF
    return x - 0x10000 if x & 0x8000 else x, y - 0x10000 if y & 0x8000 else y


def inside(rect: tuple[int, int, int, int], x: int, y: int) -> bool:
    left, top, right, bottom = rect
    return left <= x < right and top <= y < bottom


def suppressed(now: float, closed_at: float) -> bool:
    return now - closed_at < REOPEN_GUARD


def is_dark() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, THEME_KEY) as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


class Flyout:
    def __init__(self) -> None:
        self.user32, self.gdi32, self.dwm = w.user32(), w.gdi32(), w.dwmapi()
        self.hwnd: int | None = None
        self.view = None
        self.dark = False
        self.palette: dict[str, int] = {}
        self.heights = (0, 0)
        self.hover = False  # 鼠标在关闭按钮上
        self.closed_at = float("-inf")
        self.icons: dict[tuple[str, int], int] = {}
        hdc = self.user32.GetDC(None)
        self.scale = (self.gdi32.GetDeviceCaps(hdc, w.LOGPIXELSY) or 96) / 96
        self.user32.ReleaseDC(None, hdc)
        self.fonts = self._fonts()
        self._proc = w.WNDPROC(self._wndproc)  # 留住引用，免得回调被回收
        w.register_class(CLASS_NAME, self._proc, w.CS_DROPSHADOW, arrow_cursor=True)

    def px(self, value: float) -> int:
        return round(value * self.scale)

    def _fonts(self) -> dict[str, int]:
        metrics = w.NONCLIENTMETRICSW(cbSize=ctypes.sizeof(w.NONCLIENTMETRICSW))
        self.user32.SystemParametersInfoW(w.SPI_GETNONCLIENTMETRICS, metrics.cbSize, ctypes.byref(metrics), 0)
        base = metrics.lfMessageFont  # 系统消息字体，中文系统上是微软雅黑

        def make(size: float, weight: int) -> int:
            font = w.LOGFONTW.from_buffer_copy(base)
            font.lfHeight, font.lfWeight = round(base.lfHeight * size), weight
            return self.gdi32.CreateFontIndirectW(ctypes.byref(font))

        glyph = w.LOGFONTW(lfHeight=-self.px(10), lfWeight=400, lfCharSet=1, lfQuality=5, lfFaceName=GLYPH_FONT)
        return {"title": make(1.2, 600), "status": make(1.0, 600), "body": make(1.0, 400),
                "glyph": self.gdi32.CreateFontIndirectW(ctypes.byref(glyph))}

    # ------------------------------------------------------------ 打开、更新、关闭

    def toggle(self, view) -> None:
        """左键点托盘图标：开着就关，关着就开。"""
        if self.hwnd:
            self.close()
        elif not suppressed(time.monotonic(), self.closed_at):
            self.show(view)

    def show(self, view) -> None:
        self.view, self.dark, self.hover = view, is_dark(), False
        self.palette = colours(view.level, self.dark)
        if not self.hwnd:
            self.hwnd = self.user32.CreateWindowExW(w.WS_EX_TOPMOST | w.WS_EX_TOOLWINDOW, CLASS_NAME, TITLE,
                                                    w.WS_POPUP, 0, 0, 0, 0, None, None, w.module_handle(), None)
            if not self.hwnd:
                raise OSError(f"状态面板创建失败：{ctypes.get_last_error()}")
            for attribute, value in ((w.DWMWA_WINDOW_CORNER_PREFERENCE, w.DWMWCP_ROUND),
                                     (w.DWMWA_USE_IMMERSIVE_DARK_MODE, int(self.dark))):
                flag = ctypes.c_int(value)
                self.dwm.DwmSetWindowAttribute(self.hwnd, attribute, ctypes.byref(flag), ctypes.sizeof(flag))
        self._place()
        self.user32.ShowWindow(self.hwnd, w.SW_SHOW)
        self.user32.SetForegroundWindow(self.hwnd)  # 拿到焦点，点别处时才会失去焦点而关闭

    def update(self, view) -> None:
        """状态变了：面板开着就按新状态重画。"""
        if self.hwnd and view != self.view:
            self.view, self.palette = view, colours(view.level, self.dark)
            self._place(keep_position=True)
            self.user32.InvalidateRect(self.hwnd, None, True)

    def close(self) -> None:
        if self.hwnd:
            self.user32.DestroyWindow(self.hwnd)

    # ------------------------------------------------------------ 布局和绘制

    def _measure(self, hdc: int, font: str, text: str, width: int) -> int:
        self.gdi32.SelectObject(hdc, self.fonts[font])
        rect = wt.RECT(0, 0, width, 0)
        self.user32.DrawTextW(hdc, text, -1, ctypes.byref(rect), WRAP | w.DT_CALCRECT)
        return rect.bottom

    def _place(self, keep_position: bool = False) -> None:
        width, inner = self.px(WIDTH), self.px(WIDTH) - 2 * self.px(PAD)
        hdc = self.user32.GetDC(self.hwnd)
        try:
            self.heights = (self._measure(hdc, "body", body_text(self.view), inner),
                            self._measure(hdc, "body", self.view.hint, inner))
        finally:
            self.user32.ReleaseDC(self.hwnd, hdc)
        pad, gap = self.px(PAD), self.px(GAP)
        height = pad + self.px(ICON) + gap + self.heights[0] + gap + 1 + gap + self.heights[1] + pad
        if keep_position:
            rect = wt.RECT()
            self.user32.GetClientRect(self.hwnd, ctypes.byref(rect))
            if rect.bottom == height:
                return
        cursor = wt.POINT()
        self.user32.GetCursorPos(ctypes.byref(cursor))
        monitor = w.MONITORINFO(cbSize=ctypes.sizeof(w.MONITORINFO))
        self.user32.GetMonitorInfoW(self.user32.MonitorFromPoint(cursor, w.MONITOR_DEFAULTTONEAREST),
                                    ctypes.byref(monitor))
        work = monitor.rcWork
        x, y = position((cursor.x, cursor.y), (width, height), (work.left, work.top, work.right, work.bottom),
                        self.px(MARGIN), self.px(OFFSET))
        self.user32.SetWindowPos(self.hwnd, None, x, y, width, height, w.SWP_NOZORDER | w.SWP_NOACTIVATE)

    def _icon(self, level: str, size: int) -> int:
        if (level, size) not in self.icons:
            data = tray_icon.icon_resource(size, level)
            self.icons[level, size] = self.user32.CreateIconFromResourceEx(data, len(data), True, 0x00030000,
                                                                           size, size, 0)
        return self.icons[level, size]

    def _fill(self, hdc: int, rect: wt.RECT, colour: int) -> None:
        brush = self.gdi32.CreateSolidBrush(colour)
        self.user32.FillRect(hdc, ctypes.byref(rect), brush)
        self.gdi32.DeleteObject(brush)

    def _text(self, hdc: int, text: str, font: str, colour: int, rect: wt.RECT, flags: int) -> None:
        self.gdi32.SelectObject(hdc, self.fonts[font])
        self.gdi32.SetTextColor(hdc, colour)
        self.user32.DrawTextW(hdc, text, -1, ctypes.byref(rect), flags)

    def _close_rect(self) -> tuple[int, int, int, int]:
        client = wt.RECT()
        self.user32.GetClientRect(self.hwnd, ctypes.byref(client))
        return close_button(client.right, self.px(CLOSE), self.px(CLOSE_INSET))

    def _draw_close(self, hdc: int) -> None:
        rect = self._close_rect()
        if self.hover:  # 鼠标移上去：浅色圆角底
            brush = self.gdi32.CreateSolidBrush(self.palette["hover"])
            old_brush = self.gdi32.SelectObject(hdc, brush)
            old_pen = self.gdi32.SelectObject(hdc, self.gdi32.GetStockObject(w.NULL_PEN))
            radius = self.px(CLOSE_RADIUS) * 2
            self.gdi32.RoundRect(hdc, *rect, radius, radius)
            self.gdi32.SelectObject(hdc, old_pen)
            self.gdi32.SelectObject(hdc, old_brush)
            self.gdi32.DeleteObject(brush)
        colour = self.palette["text"] if self.hover else self.palette["secondary"]
        self._text(hdc, CLOSE_GLYPH, "glyph", colour, wt.RECT(*rect),
                   w.DT_SINGLELINE | w.DT_CENTER | w.DT_VCENTER | w.DT_NOPREFIX)

    def _draw(self, hdc: int) -> None:
        palette, pad, gap, icon = self.palette, self.px(PAD), self.px(GAP), self.px(ICON)
        client = wt.RECT()
        self.user32.GetClientRect(self.hwnd, ctypes.byref(client))
        right = client.right - pad
        self._fill(hdc, client, palette["bg"])
        self.gdi32.SetBkMode(hdc, w.TRANSPARENT)
        self._draw_close(hdc)
        self.user32.DrawIconEx(hdc, pad, pad, self._icon(self.view.level, icon), icon, icon, 0, None, w.DI_NORMAL)
        left, middle, title_right = pad + icon + gap, pad + icon // 2, self._close_rect()[0] - gap
        self._text(hdc, TITLE, "title", palette["text"], wt.RECT(left, pad - self.px(2), title_right, middle),
                   ONE_LINE)
        self._text(hdc, self.view.title, "status", palette["accent"],
                   wt.RECT(left, middle, title_right, pad + icon + self.px(2)), ONE_LINE)
        y = pad + icon + gap
        self._text(hdc, body_text(self.view), "body", palette["text"], wt.RECT(pad, y, right, y + self.heights[0]),
                   WRAP)
        y += self.heights[0] + gap
        self._fill(hdc, wt.RECT(pad, y, right, y + 1), palette["separator"])
        y += 1 + gap
        self._text(hdc, self.view.hint, "body", palette["secondary"], wt.RECT(pad, y, right, y + self.heights[1]),
                   WRAP)

    def _set_hover(self, hover: bool) -> None:
        if hover != self.hover:
            self.hover = hover
            self.user32.InvalidateRect(self.hwnd, None, False)
        if hover:  # 鼠标离开窗口时要收到 WM_MOUSELEAVE，才能取消高亮
            track = w.TRACKMOUSEEVENT(cbSize=ctypes.sizeof(w.TRACKMOUSEEVENT), dwFlags=w.TME_LEAVE,
                                      hwndTrack=self.hwnd)
            self.user32.TrackMouseEvent(ctypes.byref(track))

    def _mouse(self, hwnd: int, message: int, lparam: int) -> bool:
        if message == w.WM_MOUSEMOVE:
            self._set_hover(inside(self._close_rect(), *mouse_xy(lparam)))
        elif message == w.WM_MOUSELEAVE:
            self._set_hover(False)
        elif message == w.WM_LBUTTONUP:
            if inside(self._close_rect(), *mouse_xy(lparam)):
                self.user32.PostMessageW(hwnd, w.WM_CLOSE, 0, 0)
        else:
            return False
        return True

    def _handle(self, hwnd: int, message: int, wparam: int, lparam: int) -> bool:
        if self._mouse(hwnd, message, lparam):
            return True
        if message == w.WM_PAINT:
            paint = w.PAINTSTRUCT()
            hdc = self.user32.BeginPaint(hwnd, ctypes.byref(paint))
            try:
                self._draw(hdc)
            finally:
                self.user32.EndPaint(hwnd, ctypes.byref(paint))
        elif (message == w.WM_ACTIVATE and wparam & 0xFFFF == w.WA_INACTIVE) or (
                message == w.WM_KEYDOWN and wparam == w.VK_ESCAPE):
            self.user32.PostMessageW(hwnd, w.WM_CLOSE, 0, 0)
        elif message == w.WM_DESTROY:
            self.hwnd, self.closed_at = None, time.monotonic()
        else:
            return False
        return True

    def _wndproc(self, hwnd: int, message: int, wparam: int, lparam: int) -> int:
        try:
            if self._handle(hwnd, message, wparam, lparam):
                return 0
        except Exception:  # noqa: BLE001 - 回调里的异常 ctypes 会吞掉，记下来
            log.exception("状态面板处理消息 %#x 出错", message)
            return 0
        return self.user32.DefWindowProcW(hwnd, message, wparam, lparam)
