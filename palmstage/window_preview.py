"""Live, window-specific Qt capture. The GUI samples only the newest video frame."""

from __future__ import annotations

import ctypes as ct
import os
from ctypes import wintypes as wt
from time import monotonic

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QWindow
from PySide6.QtMultimedia import (
    QCapturableWindow,
    QMediaCaptureSession,
    QVideoSink,
    QWindowCapture,
)

from . import native

_title = native._api(
    native._user, "GetWindowTextW", ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int
)


class WindowPreview(QObject):
    frame_ready = Signal(QImage)
    status_changed = Signal(str)
    title_changed = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._source: native._Identity | None = None
        self._foreign: QWindow | None = None
        self._capture: QWindowCapture | None = None
        self._sink: QVideoSink | None = None
        self._session: QMediaCaptureSession | None = None
        self._status = ""
        self._name = ""
        self._level = native._integrity(os.getpid())
        self._last_frame = -1
        self._last_image = QImage()
        self._retry_at = 0.0
        self._first_frame_deadline = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(42)
        self._timer.timeout.connect(self._sample)

    def _set_status(self, message: str) -> None:
        if message != self._status:
            self._status = message
            self.status_changed.emit(message)

    def _eligible(self, target: native._Identity) -> bool:
        if (
            target.pid == os.getpid()
            or target.class_name in native.SHELL_CLASSES
            or not native._visible_window(target.hwnd)
            or native._style(target.hwnd, -20)
            & (native.WS_EX_TOOLWINDOW | native.WS_EX_NOACTIVATE)
        ):
            return False
        level = native._integrity(target.pid)
        return level is not None and self._level is not None and level <= self._level

    def remember_foreground(self) -> None:
        """Keep the operation window selected before PalmStage takes focus."""
        target = native._identity(native._foreground())
        if target and self._eligible(target):
            self._source = target

    def refresh(self, target_hwnd: int | None = None) -> None:
        target = native._identity(target_hwnd or native._foreground())
        if target and target.pid == os.getpid() and self._source:
            # Adjusting the control panel keeps the last external source.
            target = (
                self._source
                if native._identity(self._source.hwnd) == self._source
                else None
            )
        if target is None or not self._eligible(target):
            if self._source:
                self.stop()
            self._set_status("請切換到要操作的應用程式")
            return
        if self._source != target:
            self.stop()
            self._source = target
        name = ct.create_unicode_buffer(512)
        _title(target.hwnd, name, len(name))
        title = name.value or "操作視窗"
        if self._name != title:
            self._name = title
            self.title_changed.emit(title)
        if self._capture is not None or monotonic() < self._retry_at:
            return
        self._foreign = QWindow.fromWinId(target.hwnd)
        if self._foreign is None:
            self._unavailable()
            return
        source = QCapturableWindow(self._foreign)
        if not source.isValid():
            self._unavailable()
            return
        self._session = QMediaCaptureSession(self)
        self._capture = QWindowCapture(self._session)
        self._sink = QVideoSink(self._session)
        self._session.setWindowCapture(self._capture)
        self._session.setVideoSink(self._sink)
        self._capture.setWindow(source)
        self._set_status("正在讀取操作視窗…")
        self._first_frame_deadline = monotonic() + 3
        self._capture.start()
        self._timer.start()

    def _unavailable(self) -> None:
        self._release()
        self._retry_at = monotonic() + 2.0
        self.frame_ready.emit(QImage())
        self._set_status("目前無法預覽這個視窗，請切換到其他應用程式")

    def _sample(self) -> None:
        if self._sink is None or self._capture is None:
            return
        if (
            not self._capture.isActive()
            or self._capture.error() != QWindowCapture.Error.NoError
        ):
            self._unavailable()
            return
        frame = self._sink.videoFrame()
        if (
            frame.isValid()
            and frame.startTime() >= 0
            and frame.startTime() == self._last_frame
        ):
            # Static windows can legitimately keep their last successful frame.
            return
        image = frame.toImage() if frame.isValid() else QImage()
        if image.isNull():
            if not self._first_frame_deadline:
                self._first_frame_deadline = monotonic() + 3
                self.frame_ready.emit(QImage())
                self._set_status("正在等待操作視窗畫面…")
                self._last_frame = -1
                self._last_image = QImage()
            elif monotonic() >= self._first_frame_deadline:
                self._unavailable()
            return
        self._first_frame_deadline = 0
        self._last_frame = frame.startTime()
        self._set_status("")
        if image.width() > 960 or image.height() > 720:
            image = image.scaled(
                960,
                720,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )
        # The OS can timestamp a fresh capture even when its pixels are unchanged.
        # Qt compares the scaled image in C++, avoiding an otherwise pointless repaint.
        if image != self._last_image:
            self._last_image = image
            self.frame_ready.emit(image)

    def _release(self) -> None:
        self._timer.stop()
        if self._capture:
            self._capture.stop()
        if self._session:
            self._session.deleteLater()
        if self._foreign:
            self._foreign.deleteLater()
        self._capture = self._sink = self._session = self._foreign = None
        self._last_frame = -1
        self._last_image = QImage()

    def stop(self) -> None:
        self._release()
        self._source = None
        self._name = ""
        self._retry_at = 0.0
        self.frame_ready.emit(QImage())
        self.title_changed.emit("")
        self._set_status("")
