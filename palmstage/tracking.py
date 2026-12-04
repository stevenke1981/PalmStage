"""Camera capture and MediaPipe inference on a worker with a single-frame buffer."""

from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from sys import platform
from threading import Condition, Lock, Thread
from time import monotonic
from types import TracebackType
from typing import Self, cast
from zipfile import ZipFile

import cv2
import mediapipe as mp
import numpy as np
from numpy.typing import NDArray
from PySide6.QtCore import QThread
from PySide6.QtGui import QImage

from palmstage.gestures import Hand


class LiteHandDetector:
    """Track two hands, running the bundled lite landmark model on each RGB frame."""

    def __init__(self) -> None:
        package_root = Path(mp.__file__).parent
        self._hands: mp.solutions.hands.Hands | None = None
        self._task: mp.tasks.vision.HandLandmarker | None = None
        self._task_timestamp_ms = -1
        if platform == "win32" and not str(package_root).isascii():
            # Legacy MediaPipe opens graphs by narrow native paths on Windows.
            self._task = self._open_buffered_task(package_root / "modules")
        else:
            self._hands = mp.solutions.hands.Hands(
                static_image_mode=False,
                max_num_hands=2,
                model_complexity=0,
                min_detection_confidence=0.55,
                min_tracking_confidence=0.55,
            )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._task is not None:
            self._task.close()
        elif self._hands is not None:
            self._hands.close()

    def detect(self, rgb: NDArray[np.uint8]) -> tuple[Hand, ...]:
        height, width = rgb.shape[:2]
        if self._task is not None:
            self._task_timestamp_ms = max(
                self._task_timestamp_ms + 1, int(monotonic() * 1000)
            )
            result = self._task.detect_for_video(
                mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb),
                self._task_timestamp_ms,
            )
            # Match the legacy detector's handedness for the mirrored camera image.
            mirrored_labels = {"Left": "Right", "Right": "Left"}
            handedness = result.handedness
            return tuple(
                Hand(
                    tuple((point.x, point.y, point.z) for point in landmarks),
                    mirrored_labels.get(handedness[index][0].category_name or "", "")
                    if index < len(handedness) and handedness[index]
                    else "",
                    width / height,
                )
                for index, landmarks in enumerate(result.hand_landmarks)
            )

        assert self._hands is not None
        result = self._hands.process(rgb)
        handedness = result.multi_handedness or ()
        return tuple(
            Hand(
                tuple((point.x, point.y, point.z) for point in landmarks.landmark),
                handedness[index].classification[0].label
                if index < len(handedness) and handedness[index].classification
                else "",
                width / height,
            )
            for index, landmarks in enumerate(result.multi_hand_landmarks or ())
        )

    @staticmethod
    def _open_buffered_task(modules: Path) -> mp.tasks.vision.HandLandmarker:
        bundle = BytesIO()
        with ZipFile(bundle, "w") as model:
            # Tasks requires preprocessing metadata that the bundled lite palm model lacks.
            model.writestr(
                "hand_detector.tflite",
                (
                    modules / "palm_detection" / "palm_detection_full.tflite"
                ).read_bytes(),
            )
            model.writestr(
                "hand_landmarks_detector.tflite",
                (modules / "hand_landmark" / "hand_landmark_lite.tflite").read_bytes(),
            )
        vision = mp.tasks.vision
        return vision.HandLandmarker.create_from_options(
            vision.HandLandmarkerOptions(
                base_options=mp.tasks.BaseOptions(model_asset_buffer=bundle.getvalue()),
                running_mode=vision.RunningMode.VIDEO,
                num_hands=2,
                min_hand_detection_confidence=0.55,
                min_hand_presence_confidence=0.55,
                min_tracking_confidence=0.55,
            )
        )


@dataclass(frozen=True, slots=True)
class CameraSample:
    image: QImage
    hands: tuple[Hand, ...]
    timestamp: float
    sequence: int
    valid_sequence: int = 0
    capture_sequence: int = 0


@dataclass(frozen=True, slots=True)
class _CapturedFrame:
    bgr: NDArray[np.uint8] | None
    timestamp: float


class CameraTracker(QThread):
    def __init__(self, camera_index: int = 0) -> None:
        super().__init__()
        self._camera_index = camera_index
        self._lock = Lock()
        self._latest: CameraSample | None = None
        self._error: str | None = None
        self._sequence = 0
        self._valid_sequence = 0
        self._capture_sequence = 0

    @property
    def error(self) -> str | None:
        with self._lock:
            return self._error

    def latest(self) -> CameraSample | None:
        with self._lock:
            return self._latest

    def stop(self) -> None:
        """Request shutdown. Keep the tracker alive until its QThread finishes."""
        self.requestInterruption()

    def run(self) -> None:
        with self._lock:
            self._latest = None
            self._error = None
        try:
            backend = cv2.CAP_MSMF if platform == "win32" else cv2.CAP_ANY
            camera = cv2.VideoCapture(self._camera_index, backend)
            try:
                if not camera.isOpened():
                    self._fail(
                        "無法開啟攝影機。請確認攝影機已連接、已授權，且目前可使用。"
                    )
                    return
                camera.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                if camera.getBackendName() == "MSMF":
                    fps = camera.get(cv2.CAP_PROP_FPS)
                    if 0 < fps < 29:
                        camera.set(cv2.CAP_PROP_FPS, 30)
                    self._capture_live(camera)
                else:
                    # Unpaced replay must run inference on each frame, with no real-time drops.
                    with LiteHandDetector() as detector:
                        for frame in self._read_frames(camera):
                            self._process_frame(frame, detector)
            finally:
                camera.release()
        except (OSError, RuntimeError, ValueError, TypeError, cv2.error) as error:
            if not self.isInterruptionRequested():
                self._fail(f"手部追蹤已停止（{type(error).__name__}）。")

    def _capture_live(self, camera: cv2.VideoCapture) -> None:
        ready = Condition()
        pending: _CapturedFrame | None = None
        done = False

        def infer() -> None:
            nonlocal pending, done
            try:
                with LiteHandDetector() as detector:
                    while True:
                        with ready:
                            while pending is None and not done:
                                ready.wait()
                            if done:
                                return
                            frame = pending
                            pending = None
                        if frame is not None:
                            self._process_frame(frame, detector)
            except (OSError, RuntimeError, ValueError, TypeError, cv2.error) as error:
                self._fail(f"手部追蹤已停止（{type(error).__name__}）。")
                with ready:
                    done = True

        worker = Thread(target=infer, name="palmstage-inference")
        worker.start()
        try:
            for frame in self._read_frames(camera):
                with ready:
                    if done:
                        break
                    # Media Foundation keeps reading even while a hand model is in flight.
                    pending = frame
                    ready.notify()
        finally:
            with ready:
                done = True
                ready.notify()
            worker.join()

    def _read_frames(self, camera: cv2.VideoCapture) -> Iterator[_CapturedFrame]:
        failures = 0
        while not self.isInterruptionRequested():
            ok, frame = camera.read()
            captured_at = monotonic()
            if self.isInterruptionRequested():
                return
            if not ok or frame is None:
                failures += 1
                yield _CapturedFrame(None, captured_at)
                if failures >= 10:
                    self._fail("攝影機沒有傳回影像。請確認連線後重新開啟攝影機。")
                    return
                self.msleep(30)
                continue
            failures = 0
            with self._lock:
                self._capture_sequence += 1
            yield _CapturedFrame(cast(NDArray[np.uint8], frame), captured_at)

    def _process_frame(self, frame: _CapturedFrame, detector: LiteHandDetector) -> None:
        if frame.bgr is None:
            self._publish(QImage(), (), frame.timestamp)
            return
        rgb = cast(
            NDArray[np.uint8], cv2.cvtColor(cv2.flip(frame.bgr, 1), cv2.COLOR_BGR2RGB)
        )
        height, width = rgb.shape[:2]
        hands = detector.detect(rgb)
        # Own the image storage after OpenCV reuses or frees the underlying array.
        preview = QImage(
            rgb.data,
            width,
            height,
            int(rgb.strides[0]),
            QImage.Format.Format_RGB888,
        ).copy()
        self._publish(preview, hands, frame.timestamp)

    def _publish(
        self, preview: QImage, hands: tuple[Hand, ...], captured_at: float
    ) -> None:
        with self._lock:
            self._sequence += 1
            if not preview.isNull():
                self._valid_sequence += 1
            self._latest = CameraSample(
                preview,
                hands,
                captured_at,
                self._sequence,
                self._valid_sequence,
                self._capture_sequence,
            )

    def _fail(self, message: str) -> None:
        with self._lock:
            self._error = message
