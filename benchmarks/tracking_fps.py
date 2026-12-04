"""Measure the production CameraTracker without Qt preview polling or native actions."""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import math
import platform
import sys
from collections import Counter, OrderedDict, deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from itertools import pairwise
from pathlib import Path
from statistics import median
from threading import Lock
from time import get_clock_info, perf_counter_ns
from typing import Any
from unittest.mock import patch
from urllib.request import urlopen
from weakref import ReferenceType, ref

import cv2
import mediapipe as mp
import numpy as np
from numpy.typing import NDArray
from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QImage

THUMB_URL = "https://storage.googleapis.com/mediapipe-assets/thumb_up.jpg"
THUMB_SHA256 = "5d673c081ab13b8a1812269ff57047066f9c33c07db5f4178089e8cb3fdc0291"
WIDTH, HEIGHT, SOURCE_HZ, SOURCE_FRAMES = 640, 480, 30, 60
DEFAULT_REPO = Path(__file__).resolve().parents[1]
NS_PER_SECOND = 1_000_000_000


def make_clip(output: Path, source: Path | None) -> None:
    if source is None:
        with urlopen(THUMB_URL, timeout=15) as response:
            jpeg = response.read(2_000_000)
    else:
        jpeg = source.read_bytes()
    if hashlib.sha256(jpeg).hexdigest() != THUMB_SHA256:
        raise ValueError("thumb_up.jpg SHA-256 differs from the reference")
    thumb = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if thumb is None or thumb.shape != (406, 382, 3):
        raise ValueError("Unexpected reference image dimensions")
    image = np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8)
    image[37:443, 129:511] = thumb
    image[:30, :30] = (0, 0, 255)
    output.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(
        str(output), cv2.VideoWriter.fourcc(*"MJPG"), SOURCE_HZ, (WIDTH, HEIGHT)
    )
    try:
        if not writer.isOpened():
            raise OSError(f"Could not open video writer for {output}")
        for _ in range(SOURCE_FRAMES):
            writer.write(image)
    finally:
        writer.release()


class ReadTimes:
    """Associate capture timestamps with original images without keeping images alive."""

    def __init__(self) -> None:
        self._guard = Lock()
        self._times: OrderedDict[int, tuple[ReferenceType[NDArray[Any]], int]] = (
            OrderedDict()
        )

    def add(self, frame: NDArray[Any], timestamp: int) -> None:
        with self._guard:
            self._times[id(frame)] = ref(frame), timestamp
            self._times.move_to_end(id(frame))
            if len(self._times) > 64:
                self._times.popitem(last=False)

    def pop(self, frame: NDArray[Any]) -> int | None:
        with self._guard:
            tracked = self._times.pop(id(frame), None)
        return tracked[1] if tracked is not None and tracked[0]() is frame else None


class CaptureTap:
    """Observe the real OpenCV capture while leaving tracker control flow intact."""

    def __init__(self, capture: cv2.VideoCapture, read_times: ReadTimes) -> None:
        self.capture = capture
        self.read_times = read_times
        self.first_read_ns: int | None = None
        self.last_read_ns: int | None = None
        self.decoded = 0
        self.failed_reads = 0
        self.released = False
        self.backend = capture.getBackendName() if capture.isOpened() else None

    def __getattr__(self, name: str) -> Any:
        return getattr(self.capture, name)

    def read(self) -> tuple[bool, Any]:
        ok, frame = self.capture.read()
        if ok and frame is not None:
            self.last_read_ns = perf_counter_ns()
            if self.first_read_ns is None:
                self.first_read_ns = self.last_read_ns
            self.read_times.add(frame, self.last_read_ns)
            self.decoded += 1
        self.failed_reads += int(not ok or frame is None)
        return bool(ok), frame

    def release(self) -> None:
        self.capture.release()
        self.released = True


@dataclass(frozen=True, slots=True)
class Frame:
    published_ns: int
    read_completed_ns: int | None
    tracker_captured_monotonic_s: float
    interval_ms: float | None
    width: int
    height: int
    landmark_counts: tuple[int, ...]
    poses: tuple[str, ...]
    mirrored_marker: bool | None


def nearest_rank(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    return sorted(values)[math.ceil(fraction * len(values)) - 1]


def rolling_fps(frames: list[Frame]) -> list[float]:
    """Count completed frames in a trailing full second at each publication."""
    if not frames:
        return []
    window: deque[int] = deque()
    start = frames[0].published_ns
    result: list[float] = []
    for frame in frames:
        now = frame.published_ns
        window.append(now)
        while window and window[0] <= now - NS_PER_SECOND:
            window.popleft()
        if now - start >= NS_PER_SECOND:
            result.append(float(len(window)))
    return result


def statistics_ms(values: list[float]) -> dict[str, float | None]:
    return {
        "median": median(values) if values else None,
        "p95": nearest_rank(values, 0.95),
        "p99": nearest_rank(values, 0.99),
        "max": max(values) if values else None,
    }


def summarize(frames: list[Frame], warmup: int) -> dict[str, object]:
    steady = frames[warmup:]
    intervals = [
        (after.published_ns - before.published_ns) / 1_000_000
        for before, after in pairwise(steady)
    ]
    duration = (
        (steady[-1].published_ns - steady[0].published_ns) / NS_PER_SECOND
        if intervals
        else 0
    )
    lags = [
        (frame.published_ns - frame.read_completed_ns) / 1_000_000
        for frame in steady
        if frame.read_completed_ns is not None
    ]
    rolling = rolling_fps(steady)
    pose_frames = Counter(pose for frame in frames for pose in set(frame.poses))
    check_marker = any(frame.mirrored_marker is not None for frame in frames)
    return {
        "published_frames": len(frames),
        "warmup_frames_excluded": min(warmup, len(frames)),
        "steady_frames": len(steady),
        "steady_observation_s": duration,
        "steady_wall_fps": len(intervals) / duration if duration > 0 else None,
        "publication_interval_ms": statistics_ms(intervals),
        "capture_to_publication_ms": statistics_ms(lags),
        "rolling_1s_fps": {
            "samples": len(rolling),
            "min": min(rolling) if rolling else None,
            "median": median(rolling) if rolling else None,
            "p05": nearest_rank(rolling, 0.05),
        },
        "frames_with_21_landmarks": sum(
            21 in frame.landmark_counts for frame in frames
        ),
        "frames_with_pose": sum(
            any(pose != "other" for pose in frame.poses) for frame in frames
        ),
        "pose_frames": dict(pose_frames),
        "mirrored_marker_frames": sum(frame.mirrored_marker is True for frame in frames)
        if check_marker
        else None,
        "dimensions": sorted({(frame.width, frame.height) for frame in frames}),
    }


def is_red(preview: QImage, x: int, y: int) -> bool:
    pixel = preview.pixelColor(x, y)
    return pixel.red() > 180 and pixel.green() < 75 and pixel.blue() < 75


def measure(
    args: argparse.Namespace, runs: int, expected: int | None
) -> tuple[list[dict[str, object]], Path | None]:
    # Allow comparison against a pristine source snapshot using the same Python environment.
    sys.path.insert(0, str(args.repo.resolve()))
    from palmstage.gestures import Hand
    from palmstage.tracking import CameraTracker

    application = QCoreApplication.instance() or QCoreApplication([])
    real_capture = cv2.VideoCapture
    model = None
    if "model_path" in inspect.signature(CameraTracker).parameters:
        model = args.model or args.repo / "assets" / "hand_landmarker.task"
        if not model.is_file():
            raise ValueError(
                "This tracker requires the original hand-landmarker model; use --model"
            )
    elif args.model is not None:
        raise ValueError("This tracker uses bundled MediaPipe models; omit --model")

    def run_once(run_index: int) -> dict[str, object]:
        frames: list[Frame] = []
        captures: list[CaptureTap] = []
        read_times = ReadTimes()
        uses_frame_hook = hasattr(CameraTracker, "_process_frame")
        empty_images = 0

        def capture(source: int, *opts: Any, **kwargs: Any) -> CaptureTap:
            stream = (
                real_capture(str(args.clip.resolve()))
                if args.clip
                else real_capture(source, *opts, **kwargs)
            )
            tap = CaptureTap(stream, read_times)
            captures.append(tap)
            return tap

        class RecordingTracker(CameraTracker):
            _processing_read_ns: int | None = None

            def _process_frame(self, frame: Any, detector: Any) -> None:
                self._processing_read_ns = (
                    read_times.pop(frame.bgr) if frame.bgr is not None else None
                )
                try:
                    super()._process_frame(frame, detector)
                finally:
                    self._processing_read_ns = None

            def _publish(
                self, preview: QImage, hands: tuple[Hand, ...], captured_at: float
            ) -> None:
                super()._publish(preview, hands, captured_at)
                published = perf_counter_ns()
                nonlocal empty_images
                if preview.isNull():
                    empty_images += 1
                    return
                previous = frames[-1].published_ns if frames else None
                marker = None
                if args.marker:
                    marker = is_red(preview, preview.width() - 15, 15) and not is_red(
                        preview, 14, 15
                    )
                landmarks = tuple(len(hand.landmarks) for hand in hands)
                poses = tuple(hand.pose for hand in hands if len(hand.landmarks) == 21)
                frames.append(
                    Frame(
                        published,
                        self._processing_read_ns
                        if uses_frame_hook
                        else captures[-1].last_read_ns
                        if captures
                        else None,
                        captured_at,
                        (published - previous) / 1_000_000
                        if previous is not None
                        else None,
                        preview.width(),
                        preview.height(),
                        landmarks,
                        poses,
                        marker,
                    )
                )
                if args.camera is not None:
                    if args.frames is not None:
                        done = len(frames) >= args.frames
                    else:
                        done = (
                            published - frames[0].published_ns
                            >= args.seconds * NS_PER_SECOND
                        )
                    if done:
                        self.stop()

        construct_tracker: Callable[..., CameraTracker] = RecordingTracker
        index = args.camera if args.camera is not None else 0
        tracker = (
            construct_tracker(model, camera_index=index)
            if model is not None
            else construct_tracker(camera_index=index)
        )
        start = perf_counter_ns()
        with patch.object(cv2, "VideoCapture", capture):
            tracker.start()
            timed_out = not tracker.wait(round(args.timeout * 1000))
            if timed_out:
                tracker.stop()
                if not tracker.wait(5000):
                    raise RuntimeError(
                        "Camera tracker stayed blocked for five seconds after shutdown"
                    )
        wall = (perf_counter_ns() - start) / NS_PER_SECOND
        decoded = sum(tap.decoded for tap in captures)
        released = bool(captures) and all(tap.released for tap in captures)
        read_spans = [
            tap.last_read_ns - tap.first_read_ns
            for tap in captures
            if tap.last_read_ns is not None and tap.first_read_ns is not None
        ]
        decoded_wall_fps = (
            sum(max(0, tap.decoded - 1) for tap in captures)
            * NS_PER_SECOND
            / sum(read_spans)
            if sum(read_spans) > 0
            else None
        )
        report = summarize(frames, args.warmup)
        completed = (
            len(frames) == expected
            if expected is not None
            else bool(frames)
            and (
                len(frames) >= args.frames
                if args.frames is not None
                else frames[-1].published_ns - frames[0].published_ns
                >= args.seconds * NS_PER_SECOND
            )
        )
        error = tracker.error
        checks = {
            "workload_completed": completed,
            "capture_released": released,
            "worker_finished_before_deadline": not timed_out,
            "only_expected_eof_error": error is None
            or (args.clip is not None and completed and "攝影機沒有傳回影像" in error),
        }
        if expected is not None:
            checks["all_decoded_frames_published"] = decoded == expected == len(frames)
        if args.canonical:
            checks["all_frames_have_21_landmarks"] = all(
                21 in frame.landmark_counts for frame in frames
            ) and bool(frames)
            checks["all_frames_show_thumbs_up"] = all(
                "thumbs_up" in frame.poses for frame in frames
            ) and bool(frames)
        if args.marker:
            checks["all_frames_show_mirrored_marker"] = all(
                frame.mirrored_marker is True for frame in frames
            ) and bool(frames)
        if args.require_30:
            steady_fps = report["steady_wall_fps"]
            checks["steady_wall_fps_at_least_30"] = (
                isinstance(steady_fps, float) and steady_fps >= 30
            )
            if args.clip is not None:
                gaps = [
                    frame.interval_ms
                    for frame in frames[args.warmup + 1 :]
                    if frame.interval_ms is not None
                ]
                p95 = nearest_rank(gaps, 0.95)
                checks["replay_p95_within_30fps_budget"] = (
                    p95 is not None and p95 <= 1000 / 30
                )
        return {
            "passed": all(checks.values()),
            "run": run_index + 1,
            "checks": checks,
            "worker_wall_s_including_setup_and_teardown": wall,
            "whole_worker_wall_fps": len(frames) / wall,
            "capture_backends": [tap.backend for tap in captures],
            "decoded_frames": decoded,
            "decoded_wall_fps": decoded_wall_fps,
            "decoded_minus_published_frames": decoded - len(frames),
            "matched_read_timestamps": sum(
                frame.read_completed_ns is not None for frame in frames
            ),
            "read_timestamp_association": "original_array_identity"
            if uses_frame_hook
            else "synchronous_latest_read",
            "failed_capture_reads": sum(tap.failed_reads for tap in captures),
            "empty_image_publications": empty_images,
            "worker_error": error,
            **report,
            "frames": [asdict(frame) for frame in frames],
        }

    results = [run_once(index) for index in range(runs)]
    application.quit()
    return results, model


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_clip_metadata(clip: Path) -> dict[str, object]:
    stream = cv2.VideoCapture(str(clip))
    try:
        if not stream.isOpened():
            raise OSError(f"Could not open clip {clip}")
        fourcc = int(stream.get(cv2.CAP_PROP_FOURCC))
        return {
            "sha256": sha256(clip),
            "fps_metadata": stream.get(cv2.CAP_PROP_FPS),
            "width": int(stream.get(cv2.CAP_PROP_FRAME_WIDTH)),
            "height": int(stream.get(cv2.CAP_PROP_FRAME_HEIGHT)),
            "expected_frames": int(stream.get(cv2.CAP_PROP_FRAME_COUNT)),
            "fourcc": bytes(
                (fourcc >> (8 * index)) & 0xFF for index in range(4)
            ).decode("latin-1"),
        }
    finally:
        stream.release()


def make_parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(description=__doc__)
    source = command.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--make-clip", type=Path, metavar="AVI", help="Rebuild the canonical clip"
    )
    source.add_argument(
        "--clip", type=Path, metavar="AVI", help="Track a prerecorded clip through EOF"
    )
    source.add_argument(
        "--camera", type=int, metavar="INDEX", help="Track a physical camera"
    )
    command.add_argument(
        "--thumb-jpeg", type=Path, help="Use a local verified reference for --make-clip"
    )
    command.add_argument(
        "--repo", type=Path, default=DEFAULT_REPO, help="Source tree to import"
    )
    command.add_argument(
        "--model", type=Path, help="Override the source tree's MediaPipe model"
    )
    command.add_argument("--output", type=Path, help="Write the full JSON report")
    command.add_argument(
        "--runs", type=int, help="Fresh workers (default: clip 5, camera 1)"
    )
    command.add_argument(
        "--warmup", type=int, default=5, help="Discard initial frames for timing only"
    )
    duration = command.add_mutually_exclusive_group()
    duration.add_argument(
        "--seconds", type=float, default=20, help="Physical sample window"
    )
    duration.add_argument("--frames", type=int, help="Physical valid publication count")
    command.add_argument(
        "--timeout", type=float, default=60, help="Maximum worker run seconds"
    )
    command.add_argument(
        "--marker",
        action=argparse.BooleanOptionalAction,
        help="Check the clip's red mirror marker",
    )
    command.add_argument(
        "--require-30",
        action="store_true",
        help="Require at least 30 steady wall FPS in every run",
    )
    return command


def main() -> int:
    command = make_parser()
    args = command.parse_args()
    if args.make_clip:
        make_clip(args.make_clip, args.thumb_jpeg)
        print(json.dumps(read_clip_metadata(args.make_clip), indent=2))
        return 0
    if args.thumb_jpeg:
        command.error("--thumb-jpeg only works with --make-clip")
    if args.clip is not None and args.frames is not None:
        command.error(
            "--frames only works with --camera; --clip always runs through EOF"
        )
    if args.output is None:
        command.error("--output is required for measurement")
    runs = args.runs if args.runs is not None else (5 if args.clip is not None else 1)
    if (
        runs < 1
        or args.warmup < 0
        or (args.frames is not None and args.frames <= args.warmup + 1)
        or (args.camera is not None and args.camera < 0)
        or not math.isfinite(args.timeout)
        or args.timeout <= 0
        or not math.isfinite(args.seconds)
        or args.seconds <= 0
    ):
        command.error("Provide a positive duration and enough samples after warmup")
    args.canonical = args.clip is not None and args.clip.name == "tracking-640x480.avi"
    if args.camera is not None:
        if args.marker is True:
            command.error("--marker only works with --clip")
        args.marker = False
    elif args.marker is None:
        args.marker = args.canonical
    if not (args.repo / "palmstage" / "tracking.py").is_file():
        command.error("Provide a valid PalmStage source tree")

    metadata = read_clip_metadata(args.clip) if args.clip else None
    expected = int(str(metadata["expected_frames"])) if metadata else None
    if expected is not None and expected <= args.warmup + 1:
        command.error("Clip must declare enough frames for steady-state timing")
    try:
        runs_report, model = measure(args, runs, expected)
    except ValueError as error:
        command.error(str(error))
    fps_values = [
        float(str(run["steady_wall_fps"]))
        for run in runs_report
        if run["steady_wall_fps"] is not None
    ]
    report = {
        "source_tree": str(args.repo.resolve()),
        "source": str(args.clip.resolve())
        if args.clip
        else {"camera_index": args.camera},
        "clip_metadata": metadata,
        "model_sha256": sha256(model) if model is not None else None,
        "mediapipe": mp.__version__,
        "platform": platform.platform(),
        "processor": platform.processor(),
        "python": platform.python_version(),
        "opencv": cv2.__version__,
        "clocks": {
            "publication_and_read_completion": {
                "api": "time.perf_counter_ns",
                **vars(get_clock_info("perf_counter")),
            },
            "tracker_capture": {
                "api": "time.monotonic",
                **vars(get_clock_info("monotonic")),
            },
        },
        "steady_wall_fps_across_runs": {
            "min": min(fps_values) if fps_values else None,
            "median": median(fps_values) if fps_values else None,
            "max": max(fps_values) if fps_values else None,
        },
        "runs": runs_report,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report["steady_wall_fps_across_runs"]))
    passed = all(run["passed"] for run in runs_report)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
