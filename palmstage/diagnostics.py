"""Bounded, metadata-only measurements for a camera preview session."""

from __future__ import annotations

import json
import os
from collections import Counter, deque
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile


class FrameRate:
    """Measure unique valid samples accepted by the GUI over the last second."""

    def __init__(self) -> None:
        self._times: deque[float] = deque()

    def clear(self) -> None:
        self._times.clear()

    def record(self, now: float) -> float | None:
        self._times.append(now)
        while self._times[0] < now - 1.0:
            self._times.popleft()
        span = now - self._times[0]
        return (len(self._times) - 1) / span if span > 0 else None


@dataclass
class Diagnostics:
    path: Path
    started: float | None = None
    completed: bool = False
    paused: bool = False
    voice_language: str = ""
    voice_listening: bool = False
    fullscreen: bool = False
    last_camera: float | None = None
    last_pip: float | None = None
    last_worker_sequence: int | None = None
    last_capture_sequence: int | None = None
    worker_sequence_delta: int = 0
    capture_sequence_delta: int = 0
    camera_frames: int = 0
    pip_frames: int = 0
    camera_frames_with_pip: int = 0
    pip_frames_with_camera: int = 0
    camera_width: int = 0
    camera_height: int = 0
    camera_errors: int = 0
    camera_empty_frames: int = 0
    hands: Counter[int] = field(default_factory=Counter)
    poses: Counter[str] = field(default_factory=Counter)

    def camera(
        self,
        now: float,
        sequence: int,
        capture_sequence: int,
        width: int,
        height: int,
        poses: tuple[str, ...],
        visible: bool,
    ) -> None:
        if self.completed:
            return
        if self.started is None:
            self.started = now
        self.camera_frames += 1
        self.camera_width, self.camera_height = width, height
        if self.last_worker_sequence is not None:
            self.worker_sequence_delta += max(0, sequence - self.last_worker_sequence)
        self.last_worker_sequence = sequence
        if self.last_capture_sequence is not None:
            self.capture_sequence_delta += max(
                0, capture_sequence - self.last_capture_sequence
            )
        self.last_capture_sequence = capture_sequence
        self.hands[len(poses)] += 1
        self.poses.update(poses)
        if visible:
            self.last_camera = now
            if self.last_pip is not None and now - self.last_pip < 0.5:
                self.camera_frames_with_pip += 1

    def pip(self, now: float, valid: bool) -> None:
        if self.completed:
            return
        self.last_pip = now if valid else None
        if valid and self.started is not None:
            self.pip_frames += 1
            if self.last_camera is not None and now - self.last_camera < 0.45:
                self.pip_frames_with_camera += 1

    def pause(self) -> None:
        if self.started is not None:
            self.paused = True
        self.last_camera = self.last_pip = self.last_worker_sequence = None
        self.last_capture_sequence = None

    def finish(self, now: float, live: bool, hotkey: bool) -> str | None:
        if self.completed or self.started is None or now - self.started < 15.0:
            return None
        self.completed = True
        elapsed = now - self.started
        report = {
            "duration_seconds": round(elapsed, 3),
            "camera_frames_consumed": self.camera_frames,
            "camera_sequence_delta": self.worker_sequence_delta,
            "camera_gui_fps": round(max(0, self.camera_frames - 1) / elapsed, 2),
            "camera_worker_fps_estimate": round(
                self.worker_sequence_delta / elapsed, 2
            ),
            "camera_capture_sequence_delta": self.capture_sequence_delta,
            "camera_capture_fps_estimate": round(
                self.capture_sequence_delta / elapsed, 2
            ),
            "camera_width": self.camera_width,
            "camera_height": self.camera_height,
            "pip_frames": self.pip_frames,
            "simultaneous_camera_and_pip": bool(
                self.camera_frames_with_pip or self.pip_frames_with_camera
            ),
            "camera_frames_with_pip": self.camera_frames_with_pip,
            "pip_frames_with_camera": self.pip_frames_with_camera,
            "hands_counts": self.hands,
            "pose_counts": self.poses,
            "camera_error_count": self.camera_errors,
            "camera_empty_frames": self.camera_empty_frames,
            "hotkey_registered": hotkey,
            "live_at_finish": live,
            "voice_language": self.voice_language,
            "voice_listening_at_finish": self.voice_listening,
            "fullscreen_at_finish": self.fullscreen,
            "paused_during_window": self.paused,
        }
        temporary: Path | None = None
        try:
            with NamedTemporaryFile(
                "w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as file:
                temporary = Path(file.name)
                json.dump(report, file, indent=2)
                file.write("\n")
            os.replace(temporary, self.path)
        except OSError:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)
            return "診斷報告無法寫入，請檢查輸出路徑。"
        return "已儲存診斷報告。"
