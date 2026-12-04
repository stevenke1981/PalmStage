"""Full-screen preview page and on-demand controls."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QTimer, Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class ImmersivePreview(QWidget):
    settings_requested = Signal()
    pause_requested = Signal()
    exit_requested = Signal()
    swap_requested = Signal()
    quit_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.feed_layout = QVBoxLayout(self)
        self.feed_layout.setContentsMargins(0, 0, 0, 0)
        self.feed_layout.setSpacing(0)

        self.controls = QWidget(self)
        self.controls.setObjectName("immersiveControls")
        self.controls.setStyleSheet(
            "QWidget#immersiveControls { background: #241d16; border: 1px solid #755638; border-radius: 10px; }"
            "QLabel { background: transparent; color: #f5d5b2; padding: 3px 5px; }"
        )
        self.row = row = QHBoxLayout(self.controls)
        row.setContentsMargins(9, 7, 9, 7)
        row.setSpacing(6)
        self.status = QLabel("相機啟動中")
        row.addWidget(self.status)
        self.swap_button = QPushButton("放大相機")
        self.swap_button.clicked.connect(self.swap_requested.emit)
        row.addWidget(self.swap_button)
        for label, tip, action in (
            ("設定", "返回控制台設定", self.settings_requested),
            ("暫停相機", "暫停相機並返回控制台", self.pause_requested),
            ("退出全螢幕", "返回控制台（Esc 或 F11）", self.exit_requested),
            ("結束", "結束 PalmStage", self.quit_requested),
        ):
            button = QPushButton(label)
            button.setToolTip(tip)
            button.clicked.connect(action.emit)
            row.addWidget(button)

        self.autohide = QTimer(self)
        self.autohide.setSingleShot(True)
        self.autohide.setInterval(2200)
        self.autohide.timeout.connect(self._hide_when_idle)
        for widget in (self.controls, *self.controls.findChildren(QPushButton)):
            widget.setMouseTracking(True)
            widget.installEventFilter(self)
        self.controls.hide()

    def add_control(self, widget: QWidget) -> None:
        """Mount a shared action control next to the preview switch."""
        self.row.insertWidget(2, widget)
        widget.setMouseTracking(True)
        widget.installEventFilter(self)
        self._position_controls()

    def _hide_when_idle(self) -> None:
        if (
            QApplication.activePopupWidget() is not None
            or QApplication.activeModalWidget() is not None
        ):
            self.autohide.start()
            return
        self.controls.hide()

    def reveal(self, *, focus: bool = False) -> None:
        if not self.isVisible():
            return
        self._position_controls()
        self.controls.raise_()
        self.controls.show()
        if focus:
            self.swap_button.setFocus()
        self.autohide.start()

    def conceal(self) -> None:
        self.autohide.stop()
        self.controls.hide()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if self.controls.isVisible() and event.type() in (
            QEvent.Type.MouseMove,
            QEvent.Type.KeyPress,
            QEvent.Type.FocusIn,
        ):
            self.autohide.start()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._position_controls()
        super().resizeEvent(event)

    def _position_controls(self) -> None:
        self.controls.adjustSize()
        self.controls.move(max(6, (self.width() - self.controls.width()) // 2), 9)
