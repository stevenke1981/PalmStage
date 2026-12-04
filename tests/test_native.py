from __future__ import annotations

import os
from collections.abc import Callable, Iterator

import pytest

from palmstage import native

MONITOR = native.Monitor("secondary", -1600, -150, 0, 750, (-1600, -150, 0, 700), False)
TARGET = native._Identity(0x1_0000_0011, 101, 201, "TestApp")
FOREGROUND = native._Identity(0x1_0000_0012, 102, 202, "ForegroundApp")
ORIGINAL = (-1200, 0, -800, 300)


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[object, ...]]]:
    commands: list[tuple[object, ...]] = []
    identities = {TARGET.hwnd: TARGET, FOREGROUND.hwnd: FOREGROUND}
    monkeypatch.setattr(native, "_foreground", lambda: FOREGROUND.hwnd)
    monkeypatch.setattr(native, "_identity", identities.get)
    monkeypatch.setattr(native, "_hit", lambda _point: TARGET)
    monkeypatch.setattr(native, "_can_control", lambda _target, _kind: True)
    monkeypatch.setattr(native, "_integrity", lambda _pid: 0x2000)
    monkeypatch.setattr(native, "_bounds", lambda _hwnd, **_kwargs: ORIGINAL)

    def record_pos(*args: object) -> bool:
        commands.append(args)
        return True

    monkeypatch.setattr(native, "_set_window_pos", record_pos)
    monkeypatch.setattr(native, "_show_async", record_pos)
    yield commands


def test_monitor_maps_active_box_to_negative_physical_screen() -> None:
    assert MONITOR.point(0.0, 0.0) == (-1600, -150)
    assert MONITOR.point(1.0, 1.0) == (-1, 749)
    assert MONITOR.point(-0.5, 1.5) == (-1600, 749)


def test_drag_keeps_initial_window_and_sends_no_activate_move(
    desk: list[tuple[object, ...]],
) -> None:
    control = native.NativeController(MONITOR)
    assert control.handle("drag_start", 0.25, 0.25).applied
    assert control.handle("drag_move", 0.375, 0.25).applied
    assert not control.handle("drag_move", 0.375, 0.25).applied
    assert desk == [
        (
            TARGET.hwnd,
            None,
            -1000,
            0,
            400,
            300,
            native.SWP_NOACTIVATE
            | native.SWP_NOSIZE
            | native.SWP_NOZORDER
            | native.SWP_ASYNCWINDOWPOS,
        )
    ]
    control.handle("drag_end", 0.375, 0.25)
    assert not control.handle("drag_move", 0.5, 0.25).applied


def test_resize_uses_absolute_palm_separation_and_keeps_top_left(
    desk: list[tuple[object, ...]],
) -> None:
    control = native.NativeController(MONITOR)
    assert control.handle("resize_start", 0.25, 0.25, 1.0).applied
    assert control.handle("resize_move", 0.5, 0.25, 1.5).applied
    assert control.handle("resize_move", 0.25, 0.75, 1.25).applied
    assert [args[2:6] for args in desk] == [(-1200, 0, 600, 450), (-1200, 0, 500, 375)]


@pytest.mark.parametrize("lost_identity", ["foreground", "target"])
def test_context_change_cancels_contact(
    lost_identity: str, desk: list[tuple[object, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    control = native.NativeController(MONITOR)
    assert control.handle("drag_start", 0.25, 0.25).applied
    if lost_identity == "foreground":
        monkeypatch.setattr(native, "_foreground", lambda: TARGET.hwnd)
    else:
        identities = {
            TARGET.hwnd: native._Identity(TARGET.hwnd, 303, 403, "DifferentApp"),
            FOREGROUND.hwnd: FOREGROUND,
        }
        monkeypatch.setattr(native, "_identity", identities.get)
    assert not control.handle("drag_move", 0.5, 0.25).applied
    assert not control.handle("drag_move", 0.75, 0.25).applied
    assert desk == []


def test_higher_integrity_is_denied_without_native_mutation(
    desk: list[tuple[object, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        native, "_integrity", lambda pid: 0x3000 if pid == TARGET.pid else 0x2000
    )
    control = native.NativeController(MONITOR)
    assert not control.handle("minimize", 0.25, 0.25).applied
    assert desk == []


def test_snap_and_minimize_use_work_area_and_no_activation(
    desk: list[tuple[object, ...]],
) -> None:
    control = native.NativeController(MONITOR)
    assert control.handle("snap_left", 0.25, 0.25).applied
    assert control.handle("snap_right", 0.25, 0.25).applied
    assert control.handle("minimize", 0.25, 0.25).applied
    assert desk[0][2:6] == (-1600, -150, 800, 850)
    assert desk[1][2:6] == (-800, -150, 800, 850)
    assert desk[2] == (TARGET.hwnd, native.SW_SHOWMINNOACTIVE)


def test_foreground_outside_selected_monitor_is_ineligible(
    desk: list[tuple[object, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native, "_hit", lambda _point: None)
    monkeypatch.setattr(native, "_bounds", lambda _hwnd, **_kwargs: (0, 0, 1200, 900))
    control = native.NativeController(MONITOR)
    assert not control.handle("minimize", 0.25, 0.25).applied
    assert desk == []


def test_monitor_switch_cancels_contact(desk: list[tuple[object, ...]]) -> None:
    control = native.NativeController(MONITOR)
    assert control.handle("drag_start", 0.25, 0.25).applied
    control.monitor = native.Monitor("new", 0, 0, 1920, 1080, (0, 0, 1920, 1020), True)
    assert not control.handle("drag_move", 0.75, 0.25).applied
    assert desk == []


@pytest.mark.parametrize("click_through", [False, True], ids=["panel", "overlay"])
def test_hit_only_skips_own_click_through_overlay(
    click_through: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = native._Identity(41, os.getpid(), 201, "OwnApp")
    identities = {own.hwnd: own, TARGET.hwnd: TARGET}

    def enumerate_windows(callback: Callable[[int, int], int], _lparam: int) -> None:
        for hwnd in identities:
            if not callback(hwnd, 0):
                return

    monkeypatch.setattr(native, "_enum_windows", enumerate_windows)
    monkeypatch.setattr(native, "_identity", identities.get)
    monkeypatch.setattr(native, "_visible_window", lambda _hwnd: True)
    monkeypatch.setattr(native, "_bounds", lambda _hwnd, **_kwargs: ORIGINAL)
    monkeypatch.setattr(
        native, "_style", lambda *_: native.WS_EX_TRANSPARENT if click_through else 0
    )
    assert native._hit((-1100, 10)) == (TARGET if click_through else own)
    if not click_through:
        assert not native._can_control(own, "drag")


def test_unknown_window_at_point_blocks_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def enumerate_windows(callback: Callable[[int, int], int], _lparam: int) -> None:
        assert callback(41, 0) == 0

    monkeypatch.setattr(native, "_enum_windows", enumerate_windows)
    monkeypatch.setattr(native, "_identity", lambda _: None)
    monkeypatch.setattr(native, "_visible_window", lambda _hwnd: True)
    monkeypatch.setattr(native, "_bounds", lambda _hwnd, **_kwargs: ORIGINAL)
    target = native._hit((-1100, 10))
    assert target is not None
    assert not native._can_control(target, "drag")
