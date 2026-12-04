"""Optional discrete gesture bindings and foreground-only keyboard shortcuts."""

from __future__ import annotations

import ctypes as ct
import os
import re
from collections.abc import Mapping
from ctypes import wintypes as wt
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from . import native

Effect = Literal["amber", "ice", "none"]
GESTURES = frozenset({"snap_left", "snap_right", "minimize", "cast"})
MODIFIERS = {"Ctrl": 0xA2, "Shift": 0xA0, "Alt": 0xA4}
KEY_PATTERN = re.compile(r"[A-Z0-9]|F(?:[1-9]|1[0-2])", flags=re.ASCII)
KEYBOARD_INPUT = 1
KEY_UP = 0x0002


@dataclass(frozen=True, slots=True)
class Shortcut:
    modifiers: tuple[str, ...]
    key: str

    def __post_init__(self) -> None:
        if (
            any(modifier not in MODIFIERS for modifier in self.modifiers)
            or len(set(self.modifiers)) != len(self.modifiers)
            or not KEY_PATTERN.fullmatch(self.key)
        ):
            raise ValueError(
                "快捷鍵支援 Ctrl、Shift、Alt，加上一個英文字母、數字或 F1–F12"
            )

    @property
    def label(self) -> str:
        return "+".join((*self.modifiers, self.key))

    def virtual_keys(self) -> tuple[int, ...]:
        key = ord(self.key) if len(self.key) == 1 else 0x6F + int(self.key[1:])
        return (*[MODIFIERS[modifier] for modifier in self.modifiers], key)


@dataclass(frozen=True, slots=True)
class SkillBinding:
    shortcut: Shortcut | None = None
    effect: Effect | None = None
    sound: bool | None = None


def _parse_shortcut(raw: object) -> Shortcut | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or len(raw) > 32 or not raw.isascii():
        raise ValueError("shortcut 必須是快捷鍵字串或 null")
    parts = raw.split("+")
    modifiers = tuple(part.strip().capitalize() for part in parts[:-1])
    return Shortcut(modifiers, parts[-1].strip().upper())


def parse_bindings(raw: object) -> Mapping[str, SkillBinding]:
    """Validate and freeze the JSON skills object. Missing options inherit defaults."""
    if raw is None:
        return MappingProxyType({})
    if not isinstance(raw, dict):
        raise ValueError("skills 必須是 JSON 物件")  # noqa: TRY004

    result: dict[str, SkillBinding] = {}
    for gesture, options in raw.items():
        if not isinstance(gesture, str) or gesture not in GESTURES:
            raise ValueError(f"skills 中有未知手勢 {gesture!r}")
        if not isinstance(options, dict) or options.keys() - {
            "shortcut",
            "effect",
            "sound",
        }:
            raise ValueError(f"skills.{gesture} 只支援 shortcut、effect、sound")
        effect: Effect | None = None
        match options.get("effect"):
            case None:
                pass
            case "amber":
                effect = "amber"
            case "ice":
                effect = "ice"
            case "none":
                effect = "none"
            case _:
                raise ValueError(
                    f"skills.{gesture}.effect 必須是 amber、ice、none 或 null"
                )
        sound = options.get("sound")
        if sound is not None and not isinstance(sound, bool):
            raise ValueError(f"skills.{gesture}.sound 必須是布林值或 null")
        try:
            shortcut = _parse_shortcut(options.get("shortcut"))
        except ValueError as error:
            raise ValueError(f"skills.{gesture}.shortcut 設定錯誤。{error}") from error
        result[gesture] = SkillBinding(shortcut, effect, sound)
    return MappingProxyType(result)


class _KeyboardInput(ct.Structure):
    _fields_ = [
        ("key", wt.WORD),
        ("scan", wt.WORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("extra_info", ct.c_size_t),
    ]


class _MouseInput(ct.Structure):
    # The union includes the larger MOUSEINPUT even in a keyboard-only batch.
    _fields_ = [
        ("x", wt.LONG),
        ("y", wt.LONG),
        ("data", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("extra_info", ct.c_size_t),
    ]


class _HardwareInput(ct.Structure):
    _fields_ = [("message", wt.DWORD), ("low", wt.WORD), ("high", wt.WORD)]


class _InputData(ct.Union):
    _fields_ = [
        ("keyboard", _KeyboardInput),
        ("mouse", _MouseInput),
        ("hardware", _HardwareInput),
    ]


class _Input(ct.Structure):
    _fields_ = [("kind", wt.DWORD), ("data", _InputData)]


_send_input = native._api(
    native._user, "SendInput", wt.UINT, wt.UINT, ct.POINTER(_Input), ct.c_int
)
_async_key_state = native._api(native._user, "GetAsyncKeyState", ct.c_short, ct.c_int)


def _send(events: list[tuple[int, bool]]) -> int:
    batch = (_Input * len(events))()
    for item, (key, release) in zip(batch, events, strict=True):
        item.kind = KEYBOARD_INPUT
        item.data.keyboard = _KeyboardInput(key, 0, KEY_UP if release else 0, 0, 0)
    return int(_send_input(len(batch), batch, ct.sizeof(_Input)))


def _eligible_foreground() -> native._Identity | None:
    target = native._identity(native._foreground())
    if (
        target is None
        or target.pid == os.getpid()
        or target.class_name in native.SHELL_CLASSES
        or target.hwnd in (native._shell(), native._desktop())
        or not native._visible_window(target.hwnd)
        or not native._enabled(target.hwnd)
        or native._style(target.hwnd, -20) & native.WS_EX_NOACTIVATE
    ):
        return None
    own_level = native._integrity(os.getpid())
    target_level = native._integrity(target.pid)
    if own_level is None or target_level is None or target_level > own_level:
        return None
    return target


def send_shortcut(shortcut: Shortcut | None) -> native.ActionResult:
    """Submit one explicitly configured chord to the eligible foreground context."""
    if shortcut is None:
        return native.ActionResult(False, "")
    target = _eligible_foreground()
    if target is None:
        return native.ActionResult(False, "目前的前景視窗無法接收快捷鍵")
    if any(_async_key_state(key) & 0x8000 for key in range(0x08, 0xFF)):
        return native.ActionResult(False, "鍵盤有按鍵按住，這次未送出快捷鍵")
    if native._identity(native._foreground()) != target:
        return native.ActionResult(False, "前景視窗已切換，這次未送出快捷鍵")

    keys = shortcut.virtual_keys()
    events = [(key, False) for key in keys] + [(key, True) for key in reversed(keys)]
    sent = _send(events)
    if sent == len(events):
        return native.ActionResult(True, f"已送出快捷鍵 {shortcut.label}")
    if sent == 0:
        return native.ActionResult(False, "Windows 拒絕快捷鍵輸入")

    # Complete only missing key-up events for keys pressed by the submitted prefix.
    pending = (
        list(keys[:sent]) if sent <= len(keys) else list(keys[: len(events) - sent])
    )
    releases = [(key, True) for key in reversed(pending)]
    released = _send(releases)
    if released < len(releases):
        remaining = releases[released:]
        if _send(remaining) != len(remaining):
            return native.ActionResult(
                False, "快捷鍵部分送出，Windows 未確認按鍵全部放開"
            )
    return native.ActionResult(False, "快捷鍵部分送出，已補送按鍵放開")
