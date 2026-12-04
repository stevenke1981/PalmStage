from __future__ import annotations

import ctypes as ct
from collections.abc import Iterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QColor, QImage, QWindow
from PySide6.QtMultimedia import (
    QCapturableWindow,
    QMediaCaptureSession,
    QVideoFrame,
    QVideoSink,
    QWindowCapture,
)

from palmstage import native, window_preview
from palmstage.native import _Identity


@dataclass
class Capture:
    session: Mock = field(default_factory=lambda: Mock(spec=QMediaCaptureSession))
    receiver: Mock = field(default_factory=lambda: Mock(spec=QVideoSink))
    source: Mock = field(default_factory=lambda: Mock(spec=QWindowCapture))
    foreign: Mock = field(default_factory=lambda: Mock(spec=QWindow))

    def __post_init__(self) -> None:
        self.receiver.videoFrame.return_value = QVideoFrame()
        self.source.isActive.return_value = True
        self.source.error.return_value = QWindowCapture.Error.NoError

    def assert_released(self) -> None:
        self.source.stop.assert_called_once_with()
        self.session.deleteLater.assert_called_once_with()
        self.foreign.deleteLater.assert_called_once_with()


class PreviewHarness:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.time = 100.0
        self.foreground = 11
        self.windows = {
            11: _Identity(11, 5101, 101, "FirstEditor"),
            22: _Identity(22, 5102, 102, "SecondEditor"),
            33: _Identity(33, 5110, 103, "Panel"),
        }
        self.minimized: set[int] = set()
        self.started: list[int] = []
        self.captures: list[Capture] = []
        self.frames: list[QImage] = []
        self.titles: list[str] = []
        self.statuses: list[str] = []

        def make_foreign(hwnd: int) -> Mock:
            self.started.append(hwnd)
            capture = Capture()
            self.captures.append(capture)
            return capture.foreign

        def write_title(hwnd: int, destination: ct.Array[ct.c_wchar], size: int) -> int:
            title = self.windows[hwnd].class_name[: size - 1]
            source = ct.create_unicode_buffer(title)
            ct.memmove(destination, source, ct.sizeof(source))
            return len(title)

        monkeypatch.setattr(window_preview, "monotonic", lambda: self.time)
        monkeypatch.setattr(window_preview, "os", SimpleNamespace(getpid=lambda: 5110))
        monkeypatch.setattr(native, "_foreground", lambda: self.foreground)
        monkeypatch.setattr(native, "_identity", self.windows.get)
        monkeypatch.setattr(
            native,
            "_visible_window",
            lambda hwnd: hwnd not in self.minimized,
        )
        monkeypatch.setattr(native, "_style", lambda _hwnd, _index: 0)
        monkeypatch.setattr(native, "_integrity", lambda _pid: 2)
        monkeypatch.setattr(window_preview, "_title", write_title)
        monkeypatch.setattr(window_preview, "QWindow", Mock(fromWinId=make_foreign))
        monkeypatch.setattr(
            window_preview,
            "QCapturableWindow",
            Mock(
                return_value=Mock(
                    spec=QCapturableWindow, **{"isValid.return_value": True}
                )
            ),
        )
        monkeypatch.setattr(
            window_preview, "QMediaCaptureSession", lambda _parent: self.capture.session
        )
        monkeypatch.setattr(
            window_preview, "QVideoSink", lambda _parent: self.capture.receiver
        )
        monkeypatch.setattr(
            window_preview,
            "QWindowCapture",
            Mock(
                side_effect=lambda _parent: self.capture.source,
                Error=QWindowCapture.Error,
            ),
        )

        self.preview = window_preview.WindowPreview()
        self.preview.frame_ready.connect(self.frames.append)
        self.preview.title_changed.connect(self.titles.append)
        self.preview.status_changed.connect(self.statuses.append)

    @property
    def capture(self) -> Capture:
        return self.captures[-1]

    def sample(self, frame: QVideoFrame | Mock) -> None:
        self.capture.receiver.videoFrame.return_value = frame
        self.preview._sample()


@pytest.fixture
def preview(
    qt: QCoreApplication, monkeypatch: pytest.MonkeyPatch
) -> Iterator[PreviewHarness]:
    harness = PreviewHarness(monkeypatch)
    try:
        yield harness
    finally:
        harness.preview.stop()
        qt.processEvents()


def video_frame(timestamp: int, color: str = "#446688") -> QVideoFrame:
    image = QImage(80, 60, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    frame = QVideoFrame(image)
    frame.setStartTime(timestamp)
    return frame


def test_fullscreen_start_keeps_window_selected_before_panel_show(
    preview: PreviewHarness,
) -> None:
    preview.preview.remember_foreground()
    assert not preview.started
    preview.foreground = 33
    preview.preview.refresh()
    assert preview.started == [11]
    assert preview.titles[-1] == "FirstEditor"


def test_panel_foreground_keeps_previous_external_identity(
    preview: PreviewHarness,
) -> None:
    preview.preview.refresh()
    preview.sample(video_frame(100))
    frame_count = len(preview.frames)

    preview.foreground = 33
    preview.preview.refresh()

    assert preview.started == [11]
    assert preview.titles[-1] == "FirstEditor"
    assert len(preview.frames) == frame_count
    preview.capture.source.stop.assert_not_called()


def test_switch_to_second_window_clears_pixels_before_new_frame(
    preview: PreviewHarness,
) -> None:
    preview.preview.refresh()
    preview.sample(video_frame(100))
    first = preview.capture

    preview.foreground = 22
    preview.preview.refresh()

    assert preview.started == [11, 22]
    assert preview.frames[-1].isNull()
    assert preview.titles[-1] == "SecondEditor"
    first.assert_released()
    preview.sample(video_frame(100, "#773311"))
    assert preview.frames[-1].pixelColor(4, 4) == QColor("#773311")


@pytest.mark.parametrize("source_change", ["minimized", "closed", "reused"])
def test_unavailable_previous_source_clears_even_over_panel(
    preview: PreviewHarness,
    source_change: str,
) -> None:
    preview.preview.refresh()
    preview.sample(video_frame(100))
    preview.foreground = 33
    if source_change == "minimized":
        preview.minimized.add(11)
    elif source_change == "closed":
        del preview.windows[11]
    else:
        preview.windows[11] = _Identity(11, 5199, 999, "ReusedHandle")

    preview.preview.refresh()

    assert preview.frames[-1].isNull()
    assert preview.titles[-1] == ""
    assert preview.statuses[-1] == "請切換到要操作的應用程式"
    assert preview.started == [11]
    assert not preview.preview._timer.isActive()
    preview.capture.assert_released()


def test_static_valid_frame_is_held_then_conversion_failure_clears_and_retries(
    preview: PreviewHarness,
) -> None:
    preview.preview.refresh()
    frame = video_frame(100)
    preview.sample(frame)
    frames_before = len(preview.frames)
    preview.time += 30
    preview.sample(frame)
    assert len(preview.frames) == frames_before
    assert not preview.frames[-1].isNull()
    preview.capture.source.stop.assert_not_called()

    broken = Mock(
        spec=QVideoFrame,
        **{
            "isValid.return_value": True,
            "startTime.return_value": 200,
            "toImage.return_value": QImage(),
        },
    )
    preview.sample(broken)
    assert preview.frames[-1].isNull()
    assert preview.statuses[-1] == "正在等待操作視窗畫面…"
    preview.time += 3.1
    preview.sample(broken)
    assert preview.frames[-1].isNull()
    preview.capture.assert_released()
    assert not preview.preview._timer.isActive()
    assert "無法預覽" in preview.statuses[-1]

    preview.preview.refresh()
    assert preview.started == [11]
    preview.time += 2.1
    preview.preview.refresh()
    assert preview.started == [11, 11]
    preview.sample(video_frame(200, "#335577"))
    assert preview.statuses[-1] == ""
    assert preview.frames[-1].pixelColor(4, 4) == QColor("#335577")


def test_stop_clears_title_and_pixels_and_releases_timer_and_source(
    preview: PreviewHarness,
) -> None:
    preview.preview.refresh()
    preview.sample(video_frame(100))
    preview.preview.stop()
    preview.preview.stop()

    assert preview.frames[-1].isNull()
    assert preview.titles[-1] == ""
    assert not preview.preview._timer.isActive()
    preview.capture.assert_released()
    preview.foreground = 33
    preview.preview.refresh()
    assert preview.started == [11]


def test_new_video_timestamp_with_unchanged_content_does_not_deliver_duplicate(
    preview: PreviewHarness,
) -> None:
    preview.preview.refresh()
    preview.sample(video_frame(100))
    published = len(preview.frames)
    preview.sample(video_frame(142))
    assert len(preview.frames) == published
    preview.sample(video_frame(184, "#113355"))
    assert len(preview.frames) == published + 1
    assert preview.frames[-1].pixelColor(4, 4) == QColor("#113355")
