from __future__ import annotations

from collections.abc import Iterator
from time import monotonic
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QPushButton

from palmstage import app
from palmstage.bindings import parse_bindings
from palmstage.gestures import Event, Hand
from palmstage.native import ActionResult, NativeController
from palmstage.pip_view import landmark_points
from palmstage.tracking import CameraSample


@pytest.fixture
def native() -> Mock:
    native = Mock(spec=NativeController)
    native.handle.return_value = ActionResult(True, "已移動")
    return native


@pytest.fixture
def panel(
    qt: QApplication, native: Mock, monkeypatch: pytest.MonkeyPatch
) -> Iterator[app.Panel]:
    monkeypatch.setattr(app, "monitors", lambda: ())
    config = app.Config(skills=parse_bindings({"snap_left": {"shortcut": "Ctrl+L"}}))
    widget = app.Panel(config, "", native)
    try:
        yield widget
    finally:
        widget.shutdown()
        widget.hide()
        widget.deleteLater()
        qt.processEvents()


def test_compact_demo_stage_stays_above_instructions(
    qt: QApplication, panel: app.Panel
) -> None:
    panel.resize(640, 510)
    panel.show()
    QTest.mouseClick(panel.demo_button, Qt.MouseButton.LeftButton)
    qt.processEvents()

    stage_geometry = panel.stage.geometry()
    assert panel.stage.isVisible()
    assert panel.views.rect().contains(stage_geometry)
    stage_bottom = panel.stage.mapTo(panel, panel.stage.rect().bottomLeft()).y()
    instructions_top = panel.stage_note.mapTo(
        panel, panel.stage_note.rect().topLeft()
    ).y()
    assert stage_bottom < instructions_top


def test_demo_controls_only_move_the_virtual_window(
    qt: QApplication, panel: app.Panel, native: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = Mock()
    monkeypatch.setattr(app, "send_shortcut", send)
    panel.show()
    QTest.mouseClick(panel.demo_button, Qt.MouseButton.LeftButton)
    qt.processEvents()

    left = next(
        button
        for button in panel.demo_controls.findChildren(QPushButton)
        if button.text() == "靠左"
    )
    QTest.mouseClick(left, Qt.MouseButton.LeftButton)
    assert panel.stage.virtual.x() == pytest.approx(0.04)
    QTest.keyClick(panel.stage, Qt.Key.Key_Right)
    assert panel.stage.virtual.x() == pytest.approx(0.52)
    QTest.keyClick(panel.stage, Qt.Key.Key_Space)
    assert panel.effects.bursts
    assert panel.tracker is None
    assert not panel.overlay.isVisible()
    send.assert_not_called()
    native.handle.assert_not_called()


def test_discrete_shortcut_replaces_window_action_and_can_be_disabled(
    panel: app.Panel, native: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = Mock(return_value=ActionResult(True, "已傳送"))
    monkeypatch.setattr(app, "send_shortcut", send)
    picker = next(
        combo
        for combo in panel.findChildren(QComboBox)
        if combo.accessibleName() == "向左揮手"
    )
    event = Event("snap_left", 0.25, 0.55)

    assert picker.currentText() == "Ctrl+L"
    panel.dispatch_live(event)
    send.assert_called_once_with(panel.config.skills["snap_left"].shortcut)

    picker.setCurrentIndex(picker.findData("off"))
    panel.dispatch_live(event)
    send.assert_called_once()
    native.handle.assert_not_called()


def test_live_preview_shows_window_and_camera_and_stops_when_paused(
    qt: QApplication, panel: app.Panel, native: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    camera_frame = QImage(320, 240, QImage.Format.Format_RGB32)
    camera_frame.fill(QColor("#176ba7"))
    window_frame = QImage(800, 480, QImage.Format.Format_RGB32)
    window_frame.fill(QColor("#566136"))
    refreshed: list[int | None] = []
    stopped: list[bool] = []

    class Preview(QObject):
        frame_ready = Signal(QImage)
        status_changed = Signal(str)
        title_changed = Signal(str)

        def refresh(self, target_hwnd: int | None = None) -> None:
            refreshed.append(target_hwnd)
            self.title_changed.emit("Synthetic editor")
            self.frame_ready.emit(window_frame)

        def stop(self) -> None:
            stopped.append(True)
            self.frame_ready.emit(QImage())

    camera = Mock(error=None)
    synthetic_hands = (
        Hand(tuple((0.22 + i * 0.008, 0.4 + i * 0.009, 0.0) for i in range(21))),
        Hand(tuple((0.64 + i * 0.008, 0.4 + i * 0.009, 0.0) for i in range(21))),
    )
    camera.latest.return_value = CameraSample(
        camera_frame, synthetic_hands, monotonic(), 1
    )
    camera.wait.return_value = True
    native.active_hwnd = 71
    monkeypatch.setattr("palmstage.tracking.CameraTracker", Mock(return_value=camera))
    monkeypatch.setattr("palmstage.window_preview.WindowPreview", Preview)
    panel.show()
    panel.toggle_camera()
    panel.tick()
    qt.processEvents()

    assert panel.mode == "live"
    assert panel.preview.isVisible() and panel.pin_preview.isVisible()
    screenshot = panel.preview.grab().toImage()
    assert screenshot.pixelColor(
        screenshot.width() // 2, screenshot.height() // 2
    ) == QColor("#566136")
    assert screenshot.pixelColor(
        screenshot.width() - 60, screenshot.height() - 36
    ) == QColor("#176ba7")

    QTest.mouseClick(panel.swap_preview, Qt.MouseButton.LeftButton)
    qt.processEvents()
    assert panel.preview.camera_main and panel.swap_preview.text() == "放大視窗"
    screenshot = panel.preview.grab().toImage()
    assert screenshot.pixelColor(
        screenshot.width() // 2, screenshot.height() // 2
    ) == QColor("#176ba7")
    assert screenshot.pixelColor(
        screenshot.width() - 60, screenshot.height() - 36
    ) == QColor("#566136")
    assert image_has_tint(screenshot, QColor("#8dfbd5"))
    assert image_has_tint(screenshot, QColor("#ffcf86"))

    panel.preview.set_camera_frame(camera_frame)
    no_hands = panel.preview.grab().toImage()
    assert not image_has_tint(no_hands, QColor("#8dfbd5"))
    assert not image_has_tint(no_hands, QColor("#ffcf86"))
    QTest.keyClick(panel, Qt.Key.Key_M, Qt.KeyboardModifier.ControlModifier)
    assert not panel.preview.camera_main
    QTest.mouseClick(panel.preview, Qt.MouseButton.LeftButton, pos=QPoint(50, 50))
    assert not panel.preview.camera_main
    inset_center = QPoint(panel.preview.width() - 60, panel.preview.height() - 36)
    QTest.mouseClick(panel.preview, Qt.MouseButton.LeftButton, pos=inset_center)
    assert panel.preview.camera_main
    QTest.mouseClick(panel.preview, Qt.MouseButton.LeftButton, pos=inset_center)
    assert not panel.preview.camera_main
    panel.pin_preview.setChecked(True)
    assert panel.windowFlags() & Qt.WindowType.WindowStaysOnTopHint

    panel.hide()
    panel.tick()
    panel.tick()
    assert refreshed == [71] and len(stopped) == 1
    panel.show()
    panel.tick()
    assert refreshed == [71, 71]

    panel.stop_camera()
    assert panel.mode == "idle" and not panel.preview.isVisible()
    assert not panel.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    assert len(stopped) == 2
    camera.stop.assert_called_once()


def image_has_tint(image: QImage, color: QColor) -> bool:
    return any(
        image.pixelColor(x, y) == color
        for y in range(60, image.height() - 10)
        for x in range(18, image.width() - 18)
    )


def test_skeleton_coordinates_match_the_fitted_frame() -> None:
    points = ((0.2, 0.75, 0.0), (float("nan"), 0.5, 0.0), (1.1, 0.5, 0.0))
    hand = Hand(points + ((0.8, 0.5, 0.0),) * 18)
    mapped = landmark_points(hand, QRectF(16, 30, 200, 150))
    assert len(mapped) == 21
    assert mapped[0] == QPointF(56, 142.5)
    assert mapped[1] is None and mapped[2] is None
    assert mapped[3] == QPointF(176, 105)


def test_immersive_shortcuts_preserve_live_feeds_and_normal_panel(
    qt: QApplication, panel: app.Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    camera = Mock(error=None)
    camera.latest.return_value = None
    camera.wait.return_value = True
    tracker_factory = Mock(return_value=camera)
    monkeypatch.setattr("palmstage.tracking.CameraTracker", tracker_factory)

    class Preview(QObject):
        frame_ready = Signal(QImage)
        status_changed = Signal(str)
        title_changed = Signal(str)

        def refresh(self, target_hwnd: int | None = None) -> None:
            pass

        def stop(self) -> None:
            pass

    monkeypatch.setattr("palmstage.window_preview.WindowPreview", Preview)
    preview = panel.preview
    panel.show()
    panel.activateWindow()
    panel.toggle_camera()
    qt.processEvents()
    source = panel.window_preview

    QTest.keyClick(panel, Qt.Key.Key_F11)
    qt.processEvents()
    assert panel.immersive and panel.isFullScreen()
    assert panel.preview is preview and panel.window_preview is source
    initial_camera_main = panel.preview.camera_main
    assert not panel.camera_button.isVisible()

    panel.fullscreen.autohide.setInterval(40)
    QTest.mouseMove(panel.preview, QPoint(panel.preview.width() // 2, 2))
    qt.processEvents()
    assert panel.fullscreen.controls.isVisible()
    QTest.qWait(100)
    assert not panel.fullscreen.controls.isVisible()

    panel.fullscreen.autohide.setInterval(2200)
    QTest.keyClick(panel, Qt.Key.Key_F1)
    qt.processEvents()
    assert panel.fullscreen.controls.isVisible()
    assert panel.fullscreen.autohide.isActive()

    QTest.keyClick(panel, Qt.Key.Key_M, Qt.KeyboardModifier.ControlModifier)
    assert panel.preview.camera_main != initial_camera_main
    assert panel.immersive
    panel.fullscreen.conceal()
    inset_center = panel.preview._immersive_layout()[1].center().toPoint()
    QTest.mouseClick(panel.preview, Qt.MouseButton.LeftButton, pos=inset_center)
    assert panel.preview.camera_main == initial_camera_main
    assert not panel.fullscreen.controls.isVisible()
    QTest.mouseClick(panel.preview, Qt.MouseButton.LeftButton, pos=QPoint(35, 125))
    assert panel.fullscreen.controls.isVisible()

    QTest.keyClick(panel, Qt.Key.Key_Escape)
    qt.processEvents()
    assert not panel.immersive and not panel.isFullScreen()
    assert panel.mode == "live" and panel.views.currentWidget() is preview
    assert panel.camera_button.isVisible()
    assert panel.window_preview is source
    tracker_factory.assert_called_once()
    camera.start.assert_called_once()
    camera.stop.assert_not_called()

    QTest.keyClick(panel, Qt.Key.Key_F11)
    QTest.keyClick(panel, Qt.Key.Key_F1)
    settings_button = next(
        button
        for button in panel.fullscreen.controls.findChildren(QPushButton)
        if button.text() == "設定"
    )
    QTest.mouseClick(settings_button, Qt.MouseButton.LeftButton)
    qt.processEvents()
    assert not panel.immersive and panel.mode == "live"
    assert panel.findChildren(QComboBox)[0].isVisible()
    camera.stop.assert_not_called()


def test_immersive_pause_restores_previous_maximized_panel(
    qt: QApplication, panel: app.Panel
) -> None:
    panel.showMaximized()
    panel._set_mode("live")
    qt.processEvents()
    assert panel.isMaximized()

    panel.set_immersive(True)
    qt.processEvents()
    assert panel.immersive and panel.isFullScreen()
    panel.stop_camera()
    qt.processEvents()

    assert panel.mode == "idle"
    assert not panel.immersive and not panel.isFullScreen()
    assert panel.isMaximized()
    assert panel.views.currentWidget() is panel.stage
    assert not panel.fullscreen.isVisible()


def test_fullscreen_cli_requires_live() -> None:
    with pytest.raises(SystemExit) as result:
        app.main(["--fullscreen"])
    assert result.value.code == 2
