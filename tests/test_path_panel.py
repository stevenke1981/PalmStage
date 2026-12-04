"""Exercise air drawing through the actual panel without a camera or native actions."""

from __future__ import annotations

import json
from pathlib import Path
from time import monotonic
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QPushButton

from palmstage import app
from palmstage.gestures import Event, Hand
from palmstage.native import NativeController
from palmstage.tracking import CameraSample


def test_live_air_drawing_shortcuts_render_and_export(
    qt: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The plugin and all input samples are synthetic, including gesture dispatch.
    native = Mock(spec=NativeController)
    monkeypatch.setattr(app, "monitors", lambda: ())
    panel = app.Panel(app.Config(), "", native)
    camera = Mock(error=None)
    camera.wait.return_value = True
    panel.tracker = camera
    event = Event("snap_left", 0.4, 0.5)
    gestures = Mock(return_value=[event])
    monkeypatch.setattr(panel.engine, "update", gestures)
    panel._set_mode("live")
    panel.resize(640, 560)
    panel.show()
    panel.activateWindow()
    qt.processEvents()
    image = QImage(640, 480, QImage.Format.Format_RGB32)
    image.fill(QColor("#314945"))

    try:
        drawing = panel.preview.drawing
        controls = panel.path_controls
        draw_button = next(
            button
            for button in panel.normal_page.findChildren(QPushButton)
            if button.menu() is controls.menu
        )
        assert draw_button.isVisible()
        QTest.keyClick(panel, Qt.Key.Key_R)
        assert drawing.recording and controls.cut.isEnabled()
        samples = (
            (0.20, 0.25),
            (0.30, 0.26),
            (0.40, 0.27),
            (0.39, 0.38),
            (0.37, 0.49),
            (0.35, 0.61),
            (0.30, 0.49),
            (0.25, 0.37),
            (0.20, 0.25),
        )
        started = monotonic() - 0.1
        for seq, (x, y) in enumerate(samples, 1):
            hand = Hand(tuple((x + (index - 8) * 0.002, y, 0.0) for index in range(21)))
            camera.latest.return_value = CameraSample(
                image, (hand,), started + seq / 100, seq
            )
            panel._poll_camera()
        assert drawing.strokes == [list(samples)]
        gestures.assert_not_called()
        native.handle.assert_not_called()
        QTest.keyClick(panel, Qt.Key.Key_N)
        assert drawing.recording and drawing.filled_faces == [list(samples)]
        QTest.keyClick(panel, Qt.Key.Key_R)
        assert not drawing.recording

        menu_actions = {action.text(): action for action in controls.menu.actions()}
        menu_actions["轉成面"].trigger()
        assert drawing.fill_faces
        assert drawing.show_points and drawing.show_lines
        panel.set_camera_main(True)
        normal = panel.preview.grab().toImage()
        assert not normal.isNull()
        menu_actions["顯示點"].trigger()
        assert panel.preview.grab().toImage() != normal
        menu_actions["顯示點"].trigger()
        panel.set_immersive(True)
        qt.processEvents()
        immersive = panel.preview.grab().toImage()
        assert immersive != normal and not immersive.isNull()

        menu_actions["顯示點"].trigger()
        without_points = panel.preview.grab().toImage()
        assert without_points != immersive
        menu_actions["顯示連線"].trigger()
        only_face = panel.preview.grab().toImage()
        assert only_face != without_points
        menu_actions["轉成面"].trigger()
        assert panel.preview.grab().toImage() != only_face
        menu_actions["轉成面"].trigger()

        destination = tmp_path / "path.json"
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", lambda *args: (str(destination), "JSON")
        )
        controls.save.trigger()
        record = json.loads(destination.read_text(encoding="utf-8"))
        assert record["strokes"] == [list(map(list, samples))]
        assert record["closed_face_strokes"] == [0]
        assert record["coordinates"]["space"] == "normalized_mirrored_camera_image"
        native.handle.assert_not_called()
        panel.set_immersive(False)
        assert panel.stage_note.y() >= panel.views.geometry().bottom()
    finally:
        panel.shutdown()
        panel.hide()
        panel.deleteLater()
        qt.processEvents()
