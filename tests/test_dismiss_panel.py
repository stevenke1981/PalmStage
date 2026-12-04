"""Isolated dismiss-mode integration through the real Panel and camera sample API."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from unittest.mock import Mock

import pytest
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication
from test_dismiss_gesture import hand, line
from test_drawing_command_panel import closed_hand

from palmstage import app
from palmstage.gestures import Hand, Point
from palmstage.native import NativeController
from palmstage.tracking import CameraSample

END = (0.33, 0.62)
X_ROUTE = (
    line((0.32, 0.30), (0.65, 0.61))
    + line((0.65, 0.61), (0.66, 0.29))
    + line((0.66, 0.29), END)
)


@dataclass
class Harness:
    panel: app.Panel
    camera: Mock
    image: QImage
    at: float = 100.0
    sequence: int = 0

    def frame(self, *hands: Hand) -> None:
        self.at += 1 / 30
        self.sequence += 1
        self.camera.latest.return_value = CameraSample(
            self.image, hands, self.at, self.sequence
        )
        self.panel.tick()

    def push(self, origin: Point = END) -> None:
        for scale in (1.02, 1.11, 1.22, 1.32, 1.37, 1.42):
            self.frame(hand(origin, scale))

    def seed_canvas(self) -> list[Point]:
        for position in ((0.49, 0.38), (0.53, 0.42), (0.50, 0.48)):
            self.frame(hand(position))
        self.frame()
        self.at += 0.25
        strokes = self.panel.preview.drawing.strokes
        assert len(strokes) == 1 and len(strokes[0]) == 3
        return list(strokes[0])


@pytest.fixture
def isolated(qt: QApplication, monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    desktop = Mock(spec=NativeController)
    camera = Mock(error=None)
    camera.isRunning.return_value = False
    camera.latest.return_value = None
    camera.wait.return_value = True
    voice = Mock()
    closure = Mock()
    monkeypatch.setattr(app, "monitors", lambda: ())
    monkeypatch.setattr(app, "VoiceListener", voice)
    monkeypatch.setattr("palmstage.tracking.CameraTracker", Mock(return_value=camera))
    panel = app.Panel(app.Config(), "", desktop)
    monkeypatch.setattr(panel, "prepare_window_preview", Mock())
    monkeypatch.setattr(panel, "quit", closure)
    monkeypatch.setattr(panel, "close", closure)
    drawing_engine = Mock(wraps=panel.drawing_gestures.update)
    desktop_engine = Mock(wraps=panel.engine.update)
    monkeypatch.setattr(panel.drawing_gestures, "update", drawing_engine)
    monkeypatch.setattr(panel.engine, "update", desktop_engine)
    panel.dismiss_test = True
    panel.show()
    panel.toggle_camera()
    panel.set_immersive(True)
    panel.path_controls.record.trigger()
    image = QImage(640, 480, QImage.Format.Format_RGB32)
    image.fill(QColor("#213845"))
    harness = Harness(panel, camera, image)
    monkeypatch.setattr(app, "monotonic", lambda: harness.at)
    try:
        yield harness
        assert panel.mode == "live" and panel.isVisible() and panel.isFullScreen()
        assert panel.preview.drawing.recording
        assert panel.voice_listener is None and not panel.voice_action.isChecked()
        desktop.handle.assert_not_called()
        desktop_engine.assert_not_called()
        drawing_engine.assert_not_called()
        voice.assert_not_called()
        closure.assert_not_called()
    finally:
        panel.shutdown()
        panel.hide()
        panel.deleteLater()
        qt.processEvents()


def test_x_then_same_hand_push_clears_once_without_stopping(
    isolated: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    prior = isolated.seed_canvas()
    panel = isolated.panel
    drawing = panel.preview.drawing
    clear = Mock(wraps=panel.path_controls.clear)
    monkeypatch.setattr(panel.path_controls, "clear", clear)
    for point in X_ROUTE:
        isolated.frame(hand(point))
        assert panel.dismiss_count == 0
    assert panel.dismiss_phase == "armed"
    assert prior in drawing.strokes

    isolated.push()
    assert panel.dismiss_count == 1 and panel.dismiss_phase == "fired"
    assert not drawing.strokes
    for _ in range(8):
        isolated.frame(hand(END, 1.48))
    assert panel.dismiss_count == 1 and not drawing.strokes
    clear.assert_called_once_with()


@pytest.mark.parametrize("noise", ["push", "two fists"])
def test_isolated_mode_preserves_canvas_on_other_poses(
    isolated: Harness, noise: str
) -> None:
    prior = isolated.seed_canvas()
    panel = isolated.panel
    if noise == "push":
        isolated.push((0.50, 0.44))
    else:
        fists = closed_hand(0.37), closed_hand(0.65, handedness="Left")
        for _ in range(45):
            isolated.frame(*fists)
    assert panel.dismiss_count == 0
    assert prior in panel.preview.drawing.strokes


@pytest.mark.parametrize("option", ["--voice", "--demo"])
def test_dismiss_cli_rejects_nonisolated_modes(
    option: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    native_startup = Mock()
    monkeypatch.setattr(app, "enable_dpi_awareness", native_startup)
    with pytest.raises(SystemExit) as error:
        app.main(["--test-dismiss", option])
    assert error.value.code == 2
    native_startup.assert_not_called()
