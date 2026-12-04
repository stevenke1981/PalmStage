from __future__ import annotations

import ctypes as ct
import os
from collections.abc import Iterator

import pytest

from palmstage import bindings, native

TARGET = native._Identity(41, 433, 478, "TestWindow")
CHORD = bindings.Shortcut(("Ctrl", "Shift"), "S")


def test_parse_normalizes_shortcut_and_preserves_optional_options() -> None:
    config = bindings.parse_bindings(
        {
            "cast": {"shortcut": " ctrl + SHIFT + s ", "effect": "ice", "sound": True},
            "minimize": {"effect": "none", "sound": False},
            "snap_right": {},
        }
    )
    assert config["cast"] == bindings.SkillBinding(CHORD, "ice", True)
    assert config["minimize"] == bindings.SkillBinding(None, "none", False)
    assert config["snap_right"] == bindings.SkillBinding()
    assert CHORD.label == "Ctrl+Shift+S"
    assert not bindings.parse_bindings(None)


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {3: {}},
        {"unknown": {}},
        {"snap_left": []},
        {"cast": {"effect": ["none"]}},
        {"cast": {"sound": 1}},
        {"cast": {"shortcut": ["Alt", "S"]}},
        {"cast": {"shortcut": "Ctrl+Ctrl+A"}},
        {"cast": {"shortcut": "Win+S"}},
        {"cast": {"shortcut": "Ctrl+F13"}},
        {"cast": {"shortcut": "Ctrl+ß"}},
        {"cast": {"script": "whoami"}},
    ],
)
def test_invalid_json_style_entries_raise_a_validation_error(raw: object) -> None:
    with pytest.raises(ValueError):
        bindings.parse_bindings(raw)


def test_keyboard_input_matches_win64_abi() -> None:
    assert ct.sizeof(bindings._KeyboardInput) == 24
    assert bindings._Input.data.offset == 8
    assert ct.sizeof(bindings._Input) == 40


@pytest.fixture
def keyboard(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[list[tuple[int, bool]]]]:
    sent: list[list[tuple[int, bool]]] = []

    def record(events: list[tuple[int, bool]]) -> int:
        sent.append(events.copy())
        return len(events)

    monkeypatch.setattr(native, "_foreground", lambda: TARGET.hwnd)
    monkeypatch.setattr(native, "_identity", {TARGET.hwnd: TARGET}.get)
    monkeypatch.setattr(native, "_shell", lambda: 11)
    monkeypatch.setattr(native, "_desktop", lambda: 12)
    monkeypatch.setattr(native, "_visible_window", lambda _hwnd: True)
    monkeypatch.setattr(native, "_enabled", lambda _hwnd: True)
    monkeypatch.setattr(native, "_style", lambda *_: 0)
    monkeypatch.setattr(native, "_integrity", lambda _pid: 0x2000)
    monkeypatch.setattr(bindings, "_async_key_state", lambda _key: 0)
    monkeypatch.setattr(bindings, "_send", record)
    yield sent


def test_chord_is_submitted_as_a_single_ordered_batch(
    keyboard: list[list[tuple[int, bool]]],
) -> None:
    assert bindings.send_shortcut(CHORD).applied
    assert keyboard == [
        [
            (0xA2, False),
            (0xA0, False),
            (0x53, False),
            (0x53, True),
            (0xA0, True),
            (0xA2, True),
        ]
    ]


@pytest.mark.parametrize("held", [0x41, 0x5B, 0xA3])
def test_held_keys_block_chord(
    held: int, keyboard: list[list[tuple[int, bool]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        bindings, "_async_key_state", lambda key: -0x8000 if key == held else 0
    )
    assert not bindings.send_shortcut(CHORD).applied
    assert not keyboard


@pytest.mark.parametrize("issue", ["shell", "own", "elevated", "changed"])
def test_ineligible_foreground_blocks_chord(
    issue: str, keyboard: list[list[tuple[int, bool]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    if issue == "shell":
        monkeypatch.setattr(native, "_shell", lambda: TARGET.hwnd)
    elif issue == "own":
        own = native._Identity(TARGET.hwnd, os.getpid(), TARGET.tid, TARGET.class_name)
        monkeypatch.setattr(native, "_identity", lambda _hwnd: own)
    elif issue == "elevated":
        monkeypatch.setattr(
            native, "_integrity", lambda pid: 0x3000 if pid == TARGET.pid else 0x2000
        )
    else:
        foreground = iter([TARGET.hwnd, 37])
        monkeypatch.setattr(native, "_foreground", lambda: next(foreground))
    assert not bindings.send_shortcut(CHORD).applied
    assert not keyboard


def test_partial_send_releases_only_keys_still_down_and_retries_unsent_releases(
    keyboard: list[list[tuple[int, bool]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    responses = iter([4, 1, 1])

    def record(events: list[tuple[int, bool]]) -> int:
        keyboard.append(events.copy())
        return next(responses)

    monkeypatch.setattr(bindings, "_send", record)
    result = bindings.send_shortcut(CHORD)
    assert not result.applied
    assert keyboard[1:] == [[(0xA0, True), (0xA2, True)], [(0xA2, True)]]


def test_ctypes_batch_uses_keyboard_events_and_passes_structure_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def inspect(count: int, batch: ct.Array[bindings._Input], size: int) -> int:
        assert size == 40
        assert count == 2
        assert [item.kind for item in batch] == [1, 1]
        assert [
            (item.data.keyboard.key, item.data.keyboard.flags) for item in batch
        ] == [(0x7B, 0), (0x7B, 2)]
        return count

    monkeypatch.setattr(bindings, "_send_input", inspect)
    assert bindings._send([(0x7B, False), (0x7B, True)]) == 2
