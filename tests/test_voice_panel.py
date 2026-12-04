"""Verify the voice command adapter without opening a camera or microphone."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from threading import Thread
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from palmstage import app
from palmstage.gestures import Hand
from palmstage.native import NativeController

TRIANGLE = ((0.32, 0.38), (0.42, 0.43), (0.36, 0.53))
NEXT_TRIANGLE = ((0.48, 0.39), (0.58, 0.46), (0.49, 0.51))


class FakeVoiceListener(QObject):
    command = Signal(str)
    problem = Signal(str)
    ready = Signal()
    language = "zh-TW"
    finished = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.running = False
        self.starts = 0
        self.stops = 0

    def start(self) -> None:
        self.starts += 1
        self.running = True
        self.ready.emit()

    def stop(self) -> None:
        self.stops += 1
        self.running = False
        self.finished.emit()

    def isRunning(self) -> bool:
        return self.running

    def wait(self, _timeout_ms: int = 0) -> bool:
        return not self.running


@dataclass
class VoicePanel:
    qt: QApplication
    panel: app.Panel
    listeners: list[FakeVoiceListener]
    at: float = 100.0

    def speak(self, intent: str) -> None:
        self.listeners[-1].command.emit(intent)
        self.qt.processEvents()

    def trace(self, points: tuple[tuple[float, float], ...]) -> None:
        for x, y in points:
            self.at += 0.05
            hand = Hand(tuple((x + (index - 8) * 0.002, y, 0.0) for index in range(21)))
            self.panel.preview.drawing.update((hand,), self.at)


@pytest.fixture
def voice(qt: QApplication, monkeypatch: pytest.MonkeyPatch) -> Iterator[VoicePanel]:
    listeners: list[FakeVoiceListener] = []

    def fake_listener(parent: QObject | None = None) -> FakeVoiceListener:
        result = FakeVoiceListener(parent)
        listeners.append(result)
        return result

    desktop = Mock(spec=NativeController)
    camera = Mock(error=None)
    camera.isRunning.return_value = False
    camera.latest.return_value = None
    camera.wait.return_value = True
    monkeypatch.setattr(app, "VoiceListener", fake_listener, raising=False)
    monkeypatch.setattr(app, "monitors", lambda: ())
    monkeypatch.setattr("palmstage.tracking.CameraTracker", Mock(return_value=camera))
    panel = app.Panel(app.Config(), "", desktop)
    monkeypatch.setattr(panel, "prepare_window_preview", Mock())
    harness = VoicePanel(qt, panel, listeners)
    monkeypatch.setattr(app, "monotonic", lambda: harness.at)
    try:
        yield harness
        desktop.handle.assert_not_called()
    finally:
        panel.shutdown()
        panel.hide()
        panel.deleteLater()
        qt.processEvents()


def test_voice_is_opt_in_and_start_stop_are_idempotent(voice: VoicePanel) -> None:
    panel = voice.panel
    drawing = panel.preview.drawing
    assert panel.voice_action.isCheckable()
    assert not panel.voice_action.isChecked() and not voice.listeners
    panel.toggle_camera()
    assert panel.mode == "live" and not voice.listeners
    panel._voice_command("start")
    assert not drawing.recording

    panel.voice_action.setChecked(True)
    assert len(voice.listeners) == 1 and voice.listeners[-1].starts == 1
    voice.speak("start")
    voice.trace(TRIANGLE[:2])
    voice.speak("start")
    voice.trace(TRIANGLE[2:])
    assert drawing.strokes == [list(TRIANGLE)]
    assert drawing.recording and panel.path_controls.cut.isEnabled()

    voice.speak("stop")
    voice.speak("stop")
    assert not drawing.recording and not panel.path_controls.cut.isEnabled()
    assert drawing.strokes == [list(TRIANGLE)]


def test_voice_new_fill_clear_share_canvas_and_menu_state(voice: VoicePanel) -> None:
    panel = voice.panel
    drawing = panel.preview.drawing
    panel.toggle_camera()
    panel.voice_action.setChecked(True)
    voice.speak("start")
    voice.trace(TRIANGLE)
    voice.speak("new")
    voice.trace(NEXT_TRIANGLE)
    assert drawing.strokes == [list(TRIANGLE), list(NEXT_TRIANGLE)]
    assert not panel.path_controls.fill_action.isChecked()

    voice.speak("fill")
    assert panel.path_controls.fill_action.isChecked()
    assert drawing.fill_faces
    assert drawing.filled_faces == [list(TRIANGLE), list(NEXT_TRIANGLE)]
    voice.speak("confirm_clear")
    assert drawing.strokes == [list(TRIANGLE), list(NEXT_TRIANGLE)]
    voice.speak("clear")
    assert drawing.strokes == [list(TRIANGLE), list(NEXT_TRIANGLE)]
    assert panel.path_controls.save.isEnabled()
    voice.at += 4.9
    voice.speak("confirm_clear")
    assert not drawing.strokes and not drawing.filled_faces
    assert drawing.recording and panel.path_controls.cut.isEnabled()
    assert not panel.path_controls.save.isEnabled()
    assert not panel.path_controls.erase.isEnabled()


@pytest.mark.parametrize("disable", ["voice", "camera"])
def test_queued_voice_result_cannot_mutate_canvas_after_stopping(
    voice: VoicePanel, disable: str
) -> None:
    panel = voice.panel
    drawing = panel.preview.drawing
    panel.toggle_camera()
    panel.voice_action.setChecked(True)
    voice.speak("start")
    voice.trace(TRIANGLE)
    old_listener = voice.listeners[-1]
    voice.speak("clear")
    assert drawing.strokes == [list(TRIANGLE)]

    recognition = Thread(
        target=old_listener.command.emit, args=("confirm_clear",), daemon=True
    )
    recognition.start()
    recognition.join(1)
    assert not recognition.is_alive()
    assert drawing.strokes == [list(TRIANGLE)]
    if disable == "camera":
        panel.toggle_camera()
        assert panel.mode != "live" and not drawing.recording
    else:
        panel.voice_action.setChecked(False)
        assert panel.mode == "live"
    assert not panel.voice_action.isChecked()
    if disable == "camera":
        panel.toggle_camera()
    panel.voice_action.setChecked(True)
    assert voice.listeners[-1] is not old_listener
    voice.listeners[-1].command.emit("confirm_clear")
    assert drawing.strokes == [list(TRIANGLE)]

    # Prime a fresh request before delivering the older worker's queued confirmation.
    voice.listeners[-1].command.emit("clear")
    voice.qt.processEvents()
    assert old_listener.stops == 1
    assert drawing.strokes == [list(TRIANGLE)]
    voice.speak("confirm_clear")
    assert not drawing.strokes


@pytest.mark.parametrize(
    "interruption", ["new", "start", "stop", "fill", "cancel", "timeout"]
)
def test_voice_clear_confirmation_is_invalidated(
    voice: VoicePanel, interruption: str
) -> None:
    panel = voice.panel
    drawing = panel.preview.drawing
    panel.toggle_camera()
    panel.voice_action.setChecked(True)
    voice.speak("start")
    voice.trace(TRIANGLE)
    panel.path_controls.menu.aboutToShow.emit()
    assert panel.path_controls.save.isEnabled()
    voice.speak("clear")
    assert drawing.strokes == [list(TRIANGLE)]

    if interruption == "timeout":
        voice.at += 5.01
    else:
        voice.speak(interruption)
    voice.speak("confirm_clear")
    assert drawing.strokes == [list(TRIANGLE)]
    assert panel.path_controls.save.isEnabled()

    voice.speak("clear")
    voice.speak("confirm_clear")
    assert not drawing.strokes


def test_recognizer_failure_turns_off_voice_and_preserves_live_mode(
    voice: VoicePanel,
) -> None:
    panel = voice.panel
    panel.toggle_camera()
    panel.voice_action.setChecked(True)
    listener = voice.listeners[-1]
    message = "找不到可用的本機語音辨識器。"
    listener.problem.emit(message)
    voice.qt.processEvents()
    assert panel.detail.text() == message
    assert panel.mode == "live"
    assert not panel.voice_action.isChecked()
    assert panel.voice_action.isEnabled()
    assert panel.voice_listener is None and listener.stops == 1


@pytest.mark.parametrize("args", [["--voice"], ["--voice", "--demo"]])
def test_cli_rejects_voice_outside_live_before_startup(
    args: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    initialization = Mock()
    monkeypatch.setattr(app, "enable_dpi_awareness", initialization)
    with pytest.raises(SystemExit) as error:
        app.main(args)
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert "--voice" in message and "--live" in message
    initialization.assert_not_called()
