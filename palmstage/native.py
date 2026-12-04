"""Window actions in physical screen pixels, without cursor or focus injection."""

from __future__ import annotations

import ctypes as ct
import os
from ctypes import wintypes as wt
from dataclasses import dataclass
from math import isfinite
from typing import Any, cast

Rect = tuple[int, int, int, int]
Point = tuple[int, int]
HWND = wt.HWND
LONG_PTR = ct.c_ssize_t
HMONITOR = wt.HMONITOR
WND_CALLBACK = ct.WINFUNCTYPE(wt.BOOL, HWND, wt.LPARAM)
MONITOR_CALLBACK = ct.WINFUNCTYPE(
    wt.BOOL, HMONITOR, wt.HDC, ct.POINTER(wt.RECT), wt.LPARAM
)

SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_ASYNCWINDOWPOS = 0x4000
SW_SHOWMINNOACTIVE = 7
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_CHILD = 0x40000000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
SHELL_CLASSES = {
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow",
    "MultitaskingViewFrame",
    "ForegroundStaging",
}


class _MonitorInfo(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD),
        ("bounds", wt.RECT),
        ("work", wt.RECT),
        ("flags", wt.DWORD),
        ("device", wt.WCHAR * 32),
    ]


def _api(dll: Any, name: str, result: Any, *args: Any) -> Any:
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = args
    return function


_user = ct.WinDLL("user32", use_last_error=True)
_dwm = ct.WinDLL("dwmapi", use_last_error=True)
_kernel = ct.WinDLL("kernel32", use_last_error=True)
_advapi = ct.WinDLL("advapi32", use_last_error=True)
_set_dpi = _api(_user, "SetProcessDpiAwarenessContext", wt.BOOL, wt.HANDLE)
_get_dpi = _api(_user, "GetThreadDpiAwarenessContext", wt.HANDLE)
_equal_dpi = _api(_user, "AreDpiAwarenessContextsEqual", wt.BOOL, wt.HANDLE, wt.HANDLE)
_enum_monitors = _api(
    _user,
    "EnumDisplayMonitors",
    wt.BOOL,
    wt.HDC,
    ct.POINTER(wt.RECT),
    MONITOR_CALLBACK,
    wt.LPARAM,
)
_monitor_info = _api(
    _user, "GetMonitorInfoW", wt.BOOL, HMONITOR, ct.POINTER(_MonitorInfo)
)
_enum_windows = _api(_user, "EnumWindows", wt.BOOL, WND_CALLBACK, wt.LPARAM)
_foreground = _api(_user, "GetForegroundWindow", HWND)
_shell = _api(_user, "GetShellWindow", HWND)
_desktop = _api(_user, "GetDesktopWindow", HWND)
_window_thread = _api(
    _user, "GetWindowThreadProcessId", wt.DWORD, HWND, ct.POINTER(wt.DWORD)
)
_class_name = _api(_user, "GetClassNameW", ct.c_int, HWND, wt.LPWSTR, ct.c_int)
_style = _api(_user, "GetWindowLongPtrW", LONG_PTR, HWND, ct.c_int)
_window_rect = _api(_user, "GetWindowRect", wt.BOOL, HWND, ct.POINTER(wt.RECT))
_visible = _api(_user, "IsWindowVisible", wt.BOOL, HWND)
_enabled = _api(_user, "IsWindowEnabled", wt.BOOL, HWND)
_iconic = _api(_user, "IsIconic", wt.BOOL, HWND)
_zoomed = _api(_user, "IsZoomed", wt.BOOL, HWND)
_owner = _api(_user, "GetWindow", HWND, HWND, wt.UINT)
_dwm_attribute = _api(
    _dwm, "DwmGetWindowAttribute", ct.c_long, HWND, wt.DWORD, wt.LPVOID, wt.DWORD
)
_set_window_pos = _api(
    _user,
    "SetWindowPos",
    wt.BOOL,
    HWND,
    HWND,
    ct.c_int,
    ct.c_int,
    ct.c_int,
    ct.c_int,
    wt.UINT,
)
_show_async = _api(_user, "ShowWindowAsync", wt.BOOL, HWND, ct.c_int)
_open_process = _api(_kernel, "OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
_close_handle = _api(_kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
_open_token = _api(
    _advapi, "OpenProcessToken", wt.BOOL, wt.HANDLE, wt.DWORD, ct.POINTER(wt.HANDLE)
)
_token_info = _api(
    _advapi,
    "GetTokenInformation",
    wt.BOOL,
    wt.HANDLE,
    ct.c_int,
    wt.LPVOID,
    wt.DWORD,
    ct.POINTER(wt.DWORD),
)
_sid_size = _api(_advapi, "GetSidSubAuthorityCount", ct.POINTER(wt.BYTE), wt.LPVOID)
_sid_part = _api(
    _advapi, "GetSidSubAuthority", ct.POINTER(wt.DWORD), wt.LPVOID, wt.DWORD
)


@dataclass(frozen=True, slots=True)
class Monitor:
    name: str
    left: int
    top: int
    right: int
    bottom: int
    work: Rect
    primary: bool

    def point(self, x: float, y: float) -> Point:
        """Map already mirrored, normalized tracking coordinates to a screen pixel."""
        x = min(1.0, max(0.0, x))
        y = min(1.0, max(0.0, y))
        return (
            self.left + round(x * (self.right - self.left - 1)),
            self.top + round(y * (self.bottom - self.top - 1)),
        )


@dataclass(frozen=True, slots=True)
class ActionResult:
    applied: bool
    message: str


@dataclass(frozen=True, slots=True)
class _Identity:
    hwnd: int
    pid: int
    tid: int
    class_name: str


@dataclass(slots=True)
class _Contact:
    kind: str
    target: _Identity
    foreground: _Identity | None
    start: Point
    rect: Rect
    last: Rect


def enable_dpi_awareness() -> bool:
    """Call before constructing QApplication or any other window."""
    per_monitor_v2 = ct.c_void_p(-4)
    if not _equal_dpi(_get_dpi(), per_monitor_v2):
        _set_dpi(per_monitor_v2)
    return bool(_equal_dpi(_get_dpi(), per_monitor_v2))


def _rect(value: wt.RECT) -> Rect:
    return value.left, value.top, value.right, value.bottom


def monitors() -> tuple[Monitor, ...]:
    found: list[Monitor] = []

    def collect(handle: int, _dc: int, _rect_pointer: int, _param: int) -> int:
        info = _MonitorInfo()
        info.size = ct.sizeof(info)
        if _monitor_info(handle, ct.byref(info)):
            found.append(
                Monitor(
                    info.device,
                    *_rect(info.bounds),
                    _rect(info.work),
                    bool(info.flags & 1),
                )
            )
        return 1

    _enum_monitors(None, None, MONITOR_CALLBACK(collect), 0)
    return tuple(sorted(found, key=lambda monitor: (not monitor.primary, monitor.name)))


def _identity(hwnd: int | None) -> _Identity | None:
    if not hwnd:
        return None
    pid = wt.DWORD()
    tid = _window_thread(hwnd, ct.byref(pid))
    class_name = ct.create_unicode_buffer(256)
    if not tid or not _class_name(hwnd, class_name, len(class_name)):
        return None
    return _Identity(hwnd, pid.value, tid, class_name.value)


def _integrity(pid: int) -> int | None:
    process = _open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return None
    try:
        token = wt.HANDLE()
        if not _open_token(process, 0x0008, ct.byref(token)):  # TOKEN_QUERY
            return None
        try:
            size = wt.DWORD()
            _token_info(token, 25, None, 0, ct.byref(size))  # TokenIntegrityLevel
            if not size.value:
                return None
            data = ct.create_string_buffer(size.value)
            if not _token_info(token, 25, data, size.value, ct.byref(size)):
                return None
            # TOKEN_MANDATORY_LABEL starts with the aligned SID pointer.
            sid = cast(int | None, ct.cast(data, ct.POINTER(ct.c_void_p))[0])
            if not sid:
                return None
            count = _sid_size(sid)[0]
            return int(_sid_part(sid, count - 1)[0]) if count else None
        finally:
            _close_handle(token)
    finally:
        _close_handle(process)


def _bounds(hwnd: int, *, visual: bool = False) -> Rect | None:
    result = wt.RECT()
    if visual and _dwm_attribute(hwnd, 9, ct.byref(result), ct.sizeof(result)) == 0:
        return _rect(result)
    return _rect(result) if _window_rect(hwnd, ct.byref(result)) else None


def _visible_window(hwnd: int) -> bool:
    if not _visible(hwnd) or _iconic(hwnd):
        return False
    cloaked = wt.DWORD()
    result = _dwm_attribute(hwnd, 14, ct.byref(cloaked), ct.sizeof(cloaked))
    return result != 0 or not cloaked.value


def _contains(rect: Rect, point: Point) -> bool:
    x, y = point
    left, top, right, bottom = rect
    return left <= x < right and top <= y < bottom


def _intersects(monitor: Monitor, bounds: Rect) -> bool:
    left, top, right, bottom = bounds
    return max(monitor.left, left) < min(monitor.right, right) and max(
        monitor.top, top
    ) < min(monitor.bottom, bottom)


def _hit(point: Point) -> _Identity | None:
    target: _Identity | None = None

    def find(hwnd: int, _param: int) -> int:
        nonlocal target
        if not _visible_window(hwnd):
            return 1
        bounds = _bounds(hwnd, visual=True)
        if bounds is None or not _contains(bounds, point):
            return 1
        candidate = _identity(hwnd)
        if candidate is None:
            target = _Identity(hwnd, 0, 0, "")
            return 0
        if candidate.pid == os.getpid() and _style(hwnd, -20) & WS_EX_TRANSPARENT:
            # Only the click-through HUD is transparent to selection.
            return 1
        target = candidate
        return 0

    _enum_windows(WND_CALLBACK(find), 0)
    return target


def _can_control(target: _Identity, kind: str) -> bool:
    hwnd = target.hwnd
    if (
        target.pid in {0, os.getpid()}
        or target.class_name in SHELL_CLASSES
        or hwnd in (_shell(), _desktop())
        or not _visible_window(hwnd)
        or not _enabled(hwnd)
        or _owner(hwnd, 4)  # GW_OWNER
    ):
        return False
    style = _style(hwnd, -16)
    ex_style = _style(hwnd, -20)
    if (
        not style
        or style & WS_CHILD
        or ex_style & (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
    ):
        return False
    if kind == "minimize":
        return bool(style & WS_MINIMIZEBOX)
    if kind in {"resize", "snap_left", "snap_right"} and not style & WS_THICKFRAME:
        return False
    return not _zoomed(hwnd)


def _position(hwnd: int, rect: Rect, move_only: bool = False) -> bool:
    left, top, right, bottom = rect
    flags = SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS
    if move_only:
        flags |= SWP_NOSIZE
    return bool(
        _set_window_pos(hwnd, None, left, top, right - left, bottom - top, flags)
    )


class NativeController:
    """Own one gesture target at a time. Invoke on the DPI-aware GUI thread."""

    def __init__(self, monitor: Monitor | None = None) -> None:
        available = monitors() if monitor is None else ()
        self._monitor = (
            monitor if monitor is not None else (available[0] if available else None)
        )
        self._contact: _Contact | None = None
        self._own_integrity = _integrity(os.getpid())

    @property
    def active_hwnd(self) -> int | None:
        """Window locked by the current drag or resize, if its identity is still valid."""
        contact = self._contact
        if contact is not None and self._same_context(
            contact.target, contact.foreground
        ):
            return contact.target.hwnd
        return None

    @property
    def monitor(self) -> Monitor | None:
        return self._monitor

    @monitor.setter
    def monitor(self, monitor: Monitor | None) -> None:
        self.reset()
        self._monitor = monitor

    def reset(self) -> None:
        self._contact = None

    def handle(self, kind: str, x: float, y: float, value: float = 0) -> ActionResult:
        action = kind.removesuffix("_start").removesuffix("_move").removesuffix("_end")
        if kind in {"drag_end", "resize_end"}:
            self.reset()
            return ActionResult(False, "已結束視窗操作")
        monitor = self._monitor
        if monitor is None or not isfinite(x) or not isfinite(y):
            self.reset()
            return ActionResult(False, "無法取得有效的螢幕座標")
        point = monitor.point(x, y)
        if kind in {"drag_move", "resize_move"}:
            return self._update(action, point, value, monitor.work)
        self.reset()
        if kind not in {
            "drag_start",
            "resize_start",
            "snap_left",
            "snap_right",
            "minimize",
        }:
            return ActionResult(False, "未支援的視窗操作")

        foreground = _identity(_foreground())
        if foreground is not None and foreground.pid == os.getpid():
            return ActionResult(False, "請先切換到要操作的應用程式")
        target = _hit(point)
        if target is None or target.class_name in {"Progman", "WorkerW"}:
            target = foreground
            if target is not None:
                bounds = _bounds(target.hwnd, visual=True)
                if bounds is None or not _intersects(monitor, bounds):
                    target = None
        if target is None or not _can_control(target, action):
            return ActionResult(False, "此處沒有可操作的視窗")
        target_integrity = _integrity(target.pid)
        if (
            self._own_integrity is None
            or target_integrity is None
            or target_integrity > self._own_integrity
        ):
            return ActionResult(False, "視窗權限不允許這項操作")
        bounds = _bounds(target.hwnd)
        if bounds is None or not self._same_context(target, foreground):
            return ActionResult(False, "視窗已切換")
        if kind in {"drag_start", "resize_start"}:
            self._contact = _Contact(action, target, foreground, point, bounds, bounds)
            return ActionResult(True, "已選取視窗")
        if kind == "minimize":
            applied = bool(_show_async(target.hwnd, SW_SHOWMINNOACTIVE))
        else:
            applied = self._snap(target, monitor, bounds, left_half=kind == "snap_left")
        return ActionResult(
            applied, "已送出視窗操作" if applied else "Windows 拒絕視窗操作"
        )

    @staticmethod
    def _same_context(target: _Identity, foreground: _Identity | None) -> bool:
        return (
            _identity(_foreground()) == foreground and _identity(target.hwnd) == target
        )

    def _update(
        self, kind: str, point: Point, value: float, work: Rect
    ) -> ActionResult:
        contact = self._contact
        if contact is None or contact.kind != kind:
            self.reset()
            return ActionResult(False, "尚未選取視窗")
        if not self._same_context(
            contact.target, contact.foreground
        ) or not _can_control(contact.target, kind):
            self.reset()
            return ActionResult(False, "視窗已切換或目前無法操作")
        x, y = point
        start_x, start_y = contact.start
        dx, dy = x - start_x, y - start_y
        left, top, right, bottom = contact.rect
        if kind == "drag":
            if dx == dy == 0 and contact.last == contact.rect:
                return ActionResult(False, "")
            work_left, work_top, work_right, work_bottom = work
            width, height = right - left, bottom - top
            left = max(work_left - width + 64, min(left + dx, work_right - 64))
            top = max(work_top, min(top + dy, work_bottom - 32))
            rect = left, top, left + width, top + height
        else:
            if not isfinite(value) or not 0.4 <= value <= 2.5:
                self.reset()
                return ActionResult(False, "無法取得有效的縮放比例")
            width = max(160, round((right - left) * value))
            height = max(120, round((bottom - top) * value))
            rect = left, top, left + width, top + height
        if rect == contact.last:
            return ActionResult(False, "")
        applied = _position(contact.target.hwnd, rect, move_only=kind == "drag")
        if applied:
            contact.last = rect
        else:
            self.reset()
        return ActionResult(applied, "" if applied else "Windows 拒絕視窗操作")

    @staticmethod
    def _snap(
        target: _Identity, monitor: Monitor, original: Rect, *, left_half: bool
    ) -> bool:
        left, top, right, bottom = monitor.work
        middle = left + (right - left) // 2
        if left_half:
            right = middle
        else:
            left = middle
        visual = _bounds(target.hwnd, visual=True)
        if visual is not None:
            # The invisible resize border is included in SetWindowPos dimensions.
            left += original[0] - visual[0]
            top += original[1] - visual[1]
            right += original[2] - visual[2]
            bottom += original[3] - visual[3]
        return _position(target.hwnd, (left, top, right, bottom))
