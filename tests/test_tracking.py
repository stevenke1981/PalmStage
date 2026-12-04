from collections.abc import Iterator
from threading import Event
from types import SimpleNamespace, TracebackType
from typing import Self

import cv2
import mediapipe as mp
import numpy as np
import pytest
from numpy.typing import NDArray
from PySide6.QtGui import QImage

from palmstage import tracking
from palmstage.gestures import Hand


def test_lite_detector_returns_fresh_results_for_two_hands_and_loss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_options = {
        "static_image_mode": False,
        "max_num_hands": 2,
        "model_complexity": 0,
        "min_detection_confidence": 0.55,
        "min_tracking_confidence": 0.55,
    }
    calls: list[int] = []
    closed = False

    class FakeHands:
        def __init__(self, **options: object) -> None:
            assert options == expected_options

        def process(self, rgb: NDArray[np.uint8]) -> SimpleNamespace:
            marker = int(rgb[0, 0, 0])
            calls.append(marker)
            if not marker:
                return SimpleNamespace(multi_hand_landmarks=None, multi_handedness=None)
            return SimpleNamespace(
                multi_hand_landmarks=[
                    SimpleNamespace(
                        landmark=[SimpleNamespace(x=marker / 10, y=y, z=0.0)] * 21
                    )
                    for y in (0.1, 0.9)
                ],
                multi_handedness=[
                    SimpleNamespace(classification=[SimpleNamespace(label=label)])
                    for label in ("Right", "Left")
                ],
            )

        def close(self) -> None:
            nonlocal closed
            closed = True

    monkeypatch.setattr(mp.solutions.hands, "Hands", FakeHands)
    with tracking.LiteHandDetector() as detector:
        first = detector.detect(np.full((3, 4, 3), 1, dtype=np.uint8))
        second = detector.detect(np.full((3, 4, 3), 2, dtype=np.uint8))
        assert detector.detect(np.zeros((3, 4, 3), dtype=np.uint8)) == ()
    assert calls == [1, 2, 0]
    assert closed
    assert [hand.handedness for hand in first] == ["Right", "Left"]
    assert all(len(hand.landmarks) == 21 and hand.aspect == 4 / 3 for hand in second)
    assert [hand.landmarks[0][0] for hand in first] == [0.1, 0.1]
    assert [hand.landmarks[0][0] for hand in second] == [0.2, 0.2]


def test_camera_infers_on_each_mirrored_rgb_frame_and_releases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frames = iter(
        [np.array([[[1, 2, 3], [4, 5, marker]]], dtype=np.uint8) for marker in (6, 9)]
    )
    inputs: list[list[int]] = []
    outputs: list[tuple[int, int, int]] = []
    closed: list[str] = []

    class ReplayCapture:
        def __init__(self, index: int, backend: int) -> None:
            assert index == 3
            assert backend == cv2.CAP_MSMF

        def getBackendName(self) -> str:
            return "FFMPEG"

        def isOpened(self) -> bool:
            return True

        def set(self, prop: int, value: int) -> bool:
            return True

        def read(self) -> tuple[bool, NDArray[np.uint8] | None]:
            frame = next(frames, None)
            return frame is not None, frame

        def release(self) -> None:
            closed.append("camera")

    class RecordingDetector:
        def __enter__(self) -> Self:
            return self

        def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc_value: BaseException | None,
            traceback: TracebackType | None,
        ) -> None:
            closed.append("detector")

        def detect(self, rgb: NDArray[np.uint8]) -> tuple[Hand, ...]:
            inputs.append([int(channel) for channel in rgb[0, 0]])
            return ()

    class RecordingTracker(tracking.CameraTracker):
        def _publish(
            self, preview: QImage, hands: tuple[Hand, ...], captured_at: float
        ) -> None:
            super()._publish(preview, hands, captured_at)
            if not preview.isNull():
                first_pixel = preview.pixelColor(0, 0)
                outputs.append(
                    (first_pixel.red(), first_pixel.green(), first_pixel.blue())
                )

    monkeypatch.setattr(cv2, "VideoCapture", ReplayCapture)
    monkeypatch.setattr(tracking, "LiteHandDetector", RecordingDetector)
    monkeypatch.setattr(RecordingTracker, "msleep", lambda _: None)
    tracker = RecordingTracker(camera_index=3)
    tracker.run()
    assert inputs == [[6, 5, 4], [9, 5, 4]]
    assert outputs == [(6, 5, 4), (9, 5, 4)]
    assert closed == ["detector", "camera"]
    sample = tracker.latest()
    assert sample is not None and sample.image.isNull() and sample.hands == ()
    assert sample.valid_sequence == 2 and sample.capture_sequence == 2
    assert tracker.error is not None


def test_live_capture_keeps_only_latest_pending_frame_during_inference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_inference = Event()
    release_first = Event()
    latest_published = Event()
    detected: list[int] = []

    class SlowFirstDetector:
        def __enter__(self) -> Self:
            return self

        def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc_value: BaseException | None,
            traceback: TracebackType | None,
        ) -> None:
            pass

        def detect(self, rgb: NDArray[np.uint8]) -> tuple[Hand, ...]:
            marker = int(rgb[0, 0, 0])
            detected.append(marker)
            if marker == 1:
                first_inference.set()
                assert release_first.wait(2)
            return ()

    class SyntheticLiveTracker(tracking.CameraTracker):
        def _read_frames(
            self, camera: cv2.VideoCapture
        ) -> Iterator[tracking._CapturedFrame]:
            yield tracking._CapturedFrame(np.full((2, 2, 3), 1, dtype=np.uint8), 1.0)
            assert first_inference.wait(2)
            yield tracking._CapturedFrame(np.full((2, 2, 3), 2, dtype=np.uint8), 2.0)
            yield tracking._CapturedFrame(np.full((2, 2, 3), 3, dtype=np.uint8), 3.0)
            release_first.set()
            assert latest_published.wait(2)

        def _publish(
            self, preview: QImage, hands: tuple[Hand, ...], captured_at: float
        ) -> None:
            super()._publish(preview, hands, captured_at)
            if captured_at == 3.0:
                latest_published.set()

    monkeypatch.setattr(tracking, "LiteHandDetector", SlowFirstDetector)
    tracker = SyntheticLiveTracker()
    tracker._capture_live(cv2.VideoCapture())
    assert detected == [1, 3]
    last = tracker.latest()
    assert last is not None and last.timestamp == 3.0 and last.valid_sequence == 2
