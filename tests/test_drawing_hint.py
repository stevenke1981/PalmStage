from __future__ import annotations

import pytest
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from palmstage.gestures import Hand
from palmstage.pip_view import PictureInPicture


@pytest.mark.parametrize("immersive", [False, True])
@pytest.mark.parametrize("camera_main", [False, True])
def test_drawing_hint_renders_progress_and_clears(
    qt: QApplication, immersive: bool, camera_main: bool
) -> None:
    view = PictureInPicture()
    view.resize(640, 360)
    view.set_camera_main(camera_main)
    view.set_immersive(immersive)
    window = QImage(400, 225, QImage.Format.Format_RGB32)
    window.fill(QColor("#252d3c"))
    view.set_window_frame(window)
    camera = QImage(640, 480, QImage.Format.Format_RGB32)
    camera.fill(QColor("#355953"))
    hand = Hand(((0.90, 0.12, 0.0),) * 21)
    view.set_camera_frame(camera, hands=(hand,))
    canvas = view.grab().toImage()
    try:
        view.set_drawing_hint("張掌開始記錄", 0)
        initial = view.grab().toImage()
        assert initial != canvas
        assert view.accessibleDescription() == "張掌開始記錄"

        view.set_drawing_hint("張掌開始記錄", 0.65)
        partial = view.grab().toImage()
        assert partial != initial

        view.set_drawing_hint("張掌開始記錄", 1.5)
        complete = view.grab().toImage()
        assert complete != partial
        view.set_drawing_hint("張掌開始記錄", 1)
        assert view.grab().toImage() == complete

        view.set_drawing_hint("", 1)
        assert view.grab().toImage() == canvas
        assert not view.accessibleDescription()
    finally:
        view.close()
        view.deleteLater()
        qt.processEvents()
