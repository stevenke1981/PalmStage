"""Exercise drawing commands through Panel using synthetic camera frames."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from unittest.mock import Mock

import pytest
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from palmstage import app
from palmstage.gestures import Event, Hand
from palmstage.native import ActionResult, NativeController
from palmstage.tracking import CameraSample

TRIANGLE = ((0.30, 0.40), (0.39, 0.40), (0.38, 0.49))
NEXT_TRIANGLE = ((0.42, 0.46), (0.53, 0.47), (0.46, 0.54))


def pen_at(x: float, y: float) -> Hand:
    return Hand(
        tuple((x + (index - 8) * 0.002, y, 0.0) for index in range(21)), "Right"
    )


def closed_hand(
    x: float, *, thumbs_up: bool = False, handedness: str = "Right"
) -> Hand:
    thumb = (
        ((-0.07, 0.01), (-0.07, -0.04), (-0.07, -0.10))
        if thumbs_up
        else ((-0.04, 0.03), (-0.04, 0.014), (-0.04, 0.0))
    )
    points = [(0.0, 0.10), (-0.03, 0.05), *thumb]
    for dx in (-0.045, -0.015, 0.015, 0.045):
        points.extend(((dx, 0.0), (dx, -0.04), (dx, -0.025), (dx, -0.003)))
    hand = Hand(tuple((x + dx, 0.5 + dy, 0.0) for dx, dy in points), handedness)
    assert hand.pose == ("thumbs_up" if thumbs_up else "fist")
    return hand


@dataclass
class Recording:
    panel: app.Panel
    camera: Mock
    desktop_actions: Mock
    native: Mock
    image: QImage
    at: float = 100.0
    sequence: int = 0

    def emit(self, *hands: Hand) -> None:
        self.at += 0.05
        self.sequence += 1
        self.camera.latest.return_value = CameraSample(
            self.image, hands, self.at, self.sequence
        )
        self.panel.tick()

    def hold(self, count: int, *hands: Hand) -> None:
        for _ in range(count):
            self.emit(*hands)

    def trace(self, points: tuple[tuple[float, float], ...]) -> None:
        for x, y in points:
            self.emit(pen_at(x, y))


@pytest.fixture
def recording(qt: QApplication, monkeypatch: pytest.MonkeyPatch) -> Iterator[Recording]:
    desktop = Mock(spec=NativeController)
    desktop.handle.return_value = ActionResult(True, "")
    monkeypatch.setattr(app, "monitors", lambda: ())
    camera = Mock(error=None)
    camera.isRunning.return_value = False
    camera.latest.return_value = None
    camera.wait.return_value = True
    monkeypatch.setattr("palmstage.tracking.CameraTracker", Mock(return_value=camera))
    panel = app.Panel(app.Config(), "", desktop)
    monkeypatch.setattr(panel, "prepare_window_preview", Mock())
    desktop_actions = Mock(return_value=[Event("minimize", 0.5, 0.5)])
    monkeypatch.setattr(panel.engine, "update", desktop_actions)
    image = QImage(640, 480, QImage.Format.Format_RGB32)
    image.fill(QColor("#273f42"))
    harness = Recording(panel, camera, desktop_actions, desktop, image)
    monkeypatch.setattr(app, "monotonic", lambda: harness.at)
    panel.toggle_camera()
    assert panel.mode == "live"
    panel.path_controls.record.trigger()
    assert panel.preview.drawing.recording
    try:
        yield harness
    finally:
        panel.shutdown()
        panel.hide()
        panel.deleteLater()
        qt.processEvents()


def test_thumbs_up_closes_active_path_and_synchronizes_fill_action(
    recording: Recording,
) -> None:
    panel = recording.panel
    drawing = panel.preview.drawing
    fill_action = next(
        action
        for action in panel.path_controls.menu.actions()
        if action.text() == "轉成面"
    )
    assert not fill_action.isChecked()
    recording.trace(TRIANGLE)

    thumb = closed_hand(0.55, thumbs_up=True)
    recording.hold(14, thumb)  # 0.65 s from the first pose sample.
    assert not drawing.fill_faces
    assert drawing.strokes == [list(TRIANGLE)]
    recording.emit(thumb)  # 0.70 s total hold.
    assert drawing.fill_faces and fill_action.isChecked()
    assert drawing.filled_faces == [list(TRIANGLE)]
    assert drawing.recording

    recording.hold(5, thumb)
    assert drawing.strokes == [list(TRIANGLE)]
    recording.emit()  # Release command pose before tracing the new stroke.
    recording.trace(NEXT_TRIANGLE)
    assert drawing.strokes == [list(TRIANGLE), list(NEXT_TRIANGLE)]
    recording.desktop_actions.assert_not_called()
    recording.native.handle.assert_not_called()


def test_thumbs_up_works_on_saved_paths_without_recording(recording: Recording) -> None:
    panel = recording.panel
    drawing = panel.preview.drawing
    recording.trace(TRIANGLE)
    panel.path_controls.record.trigger()
    assert not drawing.recording
    recording.hold(16, closed_hand(0.55, thumbs_up=True))
    assert drawing.fill_faces and drawing.filled_faces == [list(TRIANGLE)]
    assert not drawing.recording
    recording.desktop_actions.assert_not_called()
    recording.native.handle.assert_not_called()


def test_two_fists_clear_saved_paths_without_forwarding_to_desktop(
    recording: Recording,
) -> None:
    panel = recording.panel
    drawing = panel.preview.drawing
    recording.trace(TRIANGLE)
    panel.path_controls.record.trigger()
    assert not drawing.recording and drawing.strokes
    assert panel.path_controls.save.isEnabled()

    fists = (closed_hand(0.34), closed_hand(0.66, handedness="Left"))
    recording.hold(24, *fists)  # 1.15 s continuous hold.
    assert drawing.strokes == [list(TRIANGLE)]
    recording.emit(*fists)  # 1.20 s.
    assert not drawing.strokes
    assert not panel.path_controls.save.isEnabled()
    assert not panel.path_controls.erase.isEnabled()
    recording.desktop_actions.assert_not_called()
    recording.native.handle.assert_not_called()


def test_pause_cancels_clear_hold_and_new_clear_keeps_recording(
    recording: Recording,
) -> None:
    panel = recording.panel
    drawing = panel.preview.drawing
    recording.trace(TRIANGLE)
    fists = (closed_hand(0.34), closed_hand(0.66, handedness="Left"))
    recording.hold(23, *fists)
    assert drawing.strokes == [list(TRIANGLE)]
    panel.toggle_camera()
    assert panel.mode == "idle" and not drawing.recording
    recording.at += 3.0
    panel.tick()
    assert drawing.strokes == [list(TRIANGLE)]

    recording.camera.latest.return_value = None
    panel.toggle_camera()
    panel.path_controls.record.trigger()
    recording.hold(24, *fists)
    assert drawing.strokes == [list(TRIANGLE)] and drawing.recording
    recording.emit(*fists)
    assert not drawing.strokes and drawing.recording
    assert panel.path_controls.cut.isEnabled()
    recording.hold(5, *fists)
    assert not drawing.strokes
    recording.emit()  # Release command pose before tracing the new stroke.
    recording.trace(NEXT_TRIANGLE)
    assert drawing.strokes == [list(NEXT_TRIANGLE)]
    recording.desktop_actions.assert_not_called()
    recording.native.handle.assert_not_called()
