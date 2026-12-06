"""托盘图标和弹出面板共用的 Win32 声明（ctypes）。

每个用到的函数都写明参数和返回类型：不写的话 ctypes 按 32 位 int 处理，64 位句柄会被截断。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

WM_DESTROY, WM_ACTIVATE, WM_PAINT, WM_CLOSE, WM_NULL = 0x0002, 0x0006, 0x000F, 0x0010, 0x0000
WM_KEYDOWN, WM_TIMER, WM_LBUTTONUP, WM_RBUTTONUP = 0x0100, 0x0113, 0x0202, 0x0205
WM_MOUSEMOVE, WM_MOUSELEAVE, TME_LEAVE, IDC_ARROW = 0x0200, 0x02A3, 0x2, 32512
NULL_PEN = 8
WA_INACTIVE, VK_ESCAPE = 0, 0x1B
WS_POPUP, WS_EX_TOPMOST, WS_EX_TOOLWINDOW = 0x80000000, 0x8, 0x80
CS_DROPSHADOW = 0x00020000
SW_SHOW = 5
SM_CXSMICON = 49
SPI_GETNONCLIENTMETRICS, SPI_GETWORKAREA = 0x0029, 0x0030
LOGPIXELSY = 90
TRANSPARENT = 1
DT_CENTER, DT_VCENTER, DT_WORDBREAK, DT_SINGLELINE, DT_CALCRECT, DT_NOPREFIX = 0x1, 0x4, 0x10, 0x20, 0x400, 0x800
DT_EDITCONTROL, DT_END_ELLIPSIS = 0x2000, 0x8000
SWP_NOZORDER, SWP_NOACTIVATE = 0x4, 0x10
MONITOR_DEFAULTTONEAREST = 2
DI_NORMAL = 3
DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND = 20, 33, 2
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
MF_STRING, MF_SEPARATOR = 0x0, 0x800
TPM_RIGHTBUTTON, TPM_NONOTIFY, TPM_RETURNCMD = 0x2, 0x80, 0x100


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HANDLE), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", wt.HICON)]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", wt.HDC), ("fErase", wt.BOOL), ("rcPaint", wt.RECT), ("fRestore", wt.BOOL),
                ("fIncUpdate", wt.BOOL), ("rgbReserved", ctypes.c_byte * 32)]


class LOGFONTW(ctypes.Structure):
    _fields_ = [("lfHeight", wt.LONG), ("lfWidth", wt.LONG), ("lfEscapement", wt.LONG),
                ("lfOrientation", wt.LONG), ("lfWeight", wt.LONG), ("lfItalic", wt.BYTE),
                ("lfUnderline", wt.BYTE), ("lfStrikeOut", wt.BYTE), ("lfCharSet", wt.BYTE),
                ("lfOutPrecision", wt.BYTE), ("lfClipPrecision", wt.BYTE), ("lfQuality", wt.BYTE),
                ("lfPitchAndFamily", wt.BYTE), ("lfFaceName", wt.WCHAR * 32)]


class NONCLIENTMETRICSW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("iBorderWidth", ctypes.c_int), ("iScrollWidth", ctypes.c_int),
                ("iScrollHeight", ctypes.c_int), ("iCaptionWidth", ctypes.c_int), ("iCaptionHeight", ctypes.c_int),
                ("lfCaptionFont", LOGFONTW), ("iSmCaptionWidth", ctypes.c_int), ("iSmCaptionHeight", ctypes.c_int),
                ("lfSmCaptionFont", LOGFONTW), ("iMenuWidth", ctypes.c_int), ("iMenuHeight", ctypes.c_int),
                ("lfMenuFont", LOGFONTW), ("lfStatusFont", LOGFONTW), ("lfMessageFont", LOGFONTW),
                ("iPaddedBorderWidth", ctypes.c_int)]


class TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("dwFlags", wt.DWORD), ("hwndTrack", wt.HWND), ("dwHoverTime", wt.DWORD)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


def _declare(dll: ctypes.WinDLL, signatures: dict[str, tuple[list, object]]) -> ctypes.WinDLL:
    for name, (args, result) in signatures.items():
        function = getattr(dll, name)
        function.argtypes = args
        if result is not None:
            function.restype = result
    return dll


def user32() -> ctypes.WinDLL:
    P = ctypes.POINTER
    return _declare(ctypes.WinDLL("user32", use_last_error=True), {
        "DefWindowProcW": ([wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], LRESULT),
        "RegisterClassExW": ([P(WNDCLASSEXW)], wt.ATOM),
        "CreateWindowExW": ([wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID], wt.HWND),
        "CreateIconFromResourceEx": ([ctypes.c_char_p, wt.DWORD, wt.BOOL, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                      wt.UINT], wt.HICON),
        "SetTimer": ([wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID], ctypes.c_size_t),
        "GetMessageW": ([P(wt.MSG), wt.HWND, wt.UINT, wt.UINT], wt.BOOL),
        "TranslateMessage": ([P(wt.MSG)], wt.BOOL),
        "DispatchMessageW": ([P(wt.MSG)], LRESULT),
        "PostQuitMessage": ([ctypes.c_int], None),
        "GetSystemMetrics": ([ctypes.c_int], ctypes.c_int),
        "CreatePopupMenu": ([], wt.HMENU),
        "AppendMenuW": ([wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR], wt.BOOL),
        "TrackPopupMenu": ([wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID],
                           wt.BOOL),
        "DestroyMenu": ([wt.HMENU], wt.BOOL),
        "PostMessageW": ([wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], wt.BOOL),
        "FindWindowW": ([wt.LPCWSTR, wt.LPCWSTR], wt.HWND),
        "RegisterWindowMessageW": ([wt.LPCWSTR], wt.UINT),
        "DestroyWindow": ([wt.HWND], wt.BOOL),
        "SetForegroundWindow": ([wt.HWND], wt.BOOL),
        "GetCursorPos": ([P(wt.POINT)], wt.BOOL),
        "SetProcessDPIAware": ([], wt.BOOL),
        "ShowWindow": ([wt.HWND, ctypes.c_int], wt.BOOL),
        "SetWindowPos": ([wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT],
                         wt.BOOL),
        "InvalidateRect": ([wt.HWND, wt.LPVOID, wt.BOOL], wt.BOOL),
        "GetClientRect": ([wt.HWND, P(wt.RECT)], wt.BOOL),
        "BeginPaint": ([wt.HWND, P(PAINTSTRUCT)], wt.HDC),
        "EndPaint": ([wt.HWND, P(PAINTSTRUCT)], wt.BOOL),
        "GetDC": ([wt.HWND], wt.HDC),
        "ReleaseDC": ([wt.HWND, wt.HDC], ctypes.c_int),
        "FillRect": ([wt.HDC, P(wt.RECT), wt.HBRUSH], ctypes.c_int),
        "DrawTextW": ([wt.HDC, wt.LPCWSTR, ctypes.c_int, P(wt.RECT), wt.UINT], ctypes.c_int),
        "DrawIconEx": ([wt.HDC, ctypes.c_int, ctypes.c_int, wt.HICON, ctypes.c_int, ctypes.c_int, wt.UINT,
                        wt.HBRUSH, wt.UINT], wt.BOOL),
        "DestroyIcon": ([wt.HICON], wt.BOOL),
        "SystemParametersInfoW": ([wt.UINT, wt.UINT, wt.LPVOID, wt.UINT], wt.BOOL),
        "TrackMouseEvent": ([P(TRACKMOUSEEVENT)], wt.BOOL),
        "LoadCursorW": ([wt.HINSTANCE, wt.LPVOID], wt.HANDLE),
        "MonitorFromPoint": ([wt.POINT, wt.DWORD], wt.HMONITOR),
        "GetMonitorInfoW": ([wt.HMONITOR, P(MONITORINFO)], wt.BOOL),
    })


def shell32() -> ctypes.WinDLL:
    return _declare(ctypes.WinDLL("shell32", use_last_error=True), {
        "Shell_NotifyIconW": ([wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)], wt.BOOL),
    })


def gdi32() -> ctypes.WinDLL:
    return _declare(ctypes.WinDLL("gdi32", use_last_error=True), {
        "CreateFontIndirectW": ([ctypes.POINTER(LOGFONTW)], wt.HFONT),
        "SelectObject": ([wt.HDC, wt.HGDIOBJ], wt.HGDIOBJ),
        "DeleteObject": ([wt.HGDIOBJ], wt.BOOL),
        "SetTextColor": ([wt.HDC, wt.COLORREF], wt.COLORREF),
        "SetBkMode": ([wt.HDC, ctypes.c_int], ctypes.c_int),
        "CreateSolidBrush": ([wt.COLORREF], wt.HBRUSH),
        "GetDeviceCaps": ([wt.HDC, ctypes.c_int], ctypes.c_int),
        "GetStockObject": ([ctypes.c_int], wt.HGDIOBJ),
        "RoundRect": ([wt.HDC] + [ctypes.c_int] * 6, wt.BOOL),
    })


def dwmapi() -> ctypes.WinDLL:
    return _declare(ctypes.WinDLL("dwmapi"), {
        "DwmSetWindowAttribute": ([wt.HWND, wt.DWORD, wt.LPCVOID, wt.DWORD], ctypes.c_long),
    })


def module_handle() -> int:
    kernel32 = _declare(ctypes.WinDLL("kernel32", use_last_error=True), {
        "GetModuleHandleW": ([wt.LPCWSTR], wt.HMODULE),
    })
    return kernel32.GetModuleHandleW(None)


def register_class(name: str, proc: WNDPROC, style: int = 0, arrow_cursor: bool = False) -> int:
    u = user32()
    cursor = u.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW)) if arrow_cursor else None
    wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), style=style, lpfnWndProc=proc, hInstance=module_handle(),
                     hCursor=cursor, lpszClassName=name)
    return u.RegisterClassExW(ctypes.byref(wc))
