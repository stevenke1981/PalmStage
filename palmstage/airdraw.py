"""Bounded air-drawing paths sampled from the mirrored camera's index tip."""

import json
import os
from collections.abc import Sequence
from math import hypot, isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile

from .gestures import Hand

Point = tuple[float, float]
MAX_STROKES = 128
MAX_POINTS_PER_STROKE = 2048
MAX_POINTS = 16_384
MIN_STEP = 0.002
MAX_GAP = 0.20
MAX_HAND_MOVE = 0.14


def _distance(a: Point, b: Point) -> float:
    return hypot(a[0] - b[0], a[1] - b[1])


class AirDrawing:
    """Maintain one active stroke and preserve completed strokes until cleared."""

    def __init__(self) -> None:
        self.recording = False
        self.show_points = True
        self.show_lines = True
        self.fill_faces = False
        self.revision = 0
        self.limit_reached = False
        self._strokes: list[list[Point]] = []
        self._faces: list[list[Point]] = []
        self._active: list[Point] | None = None
        self._active_is_face = False
        self._previous_hand: Hand | None = None
        self._previous_time: float | None = None
        self._point_count = 0

    @property
    def strokes(self) -> Sequence[Sequence[Point]]:
        return self._strokes

    @property
    def filled_faces(self) -> Sequence[Sequence[Point]]:
        return self._faces

    @property
    def active_tail(self) -> tuple[Point, ...]:
        """Copy only the recent points needed for the active pen effect."""
        if self.recording and self._active:
            return tuple(self._active[-9:])
        return ()

    def start(self) -> None:
        self.break_stroke()
        self.limit_reached = (
            self._point_count >= MAX_POINTS or len(self._strokes) >= MAX_STROKES
        )
        self.recording = not self.limit_reached

    def stop(self) -> None:
        self.break_stroke()
        self.recording = False

    def clear(self) -> None:
        self.break_stroke()
        if self._strokes:
            self.revision += 1
        self._strokes.clear()
        self._faces.clear()
        self._point_count = 0
        self.limit_reached = False

    def break_stroke(self) -> None:
        if self._active is not None and self._active_is_face:
            self._faces.append(self._active)
            self.revision += 1
        self._active = None
        self._active_is_face = False
        self._previous_hand = None
        self._previous_time = None

    def update(self, hands: Sequence[Hand], timestamp: float) -> None:
        if not self.recording:
            return
        if not isfinite(timestamp):
            self.break_stroke()
            return
        if self._previous_time is not None:
            elapsed = timestamp - self._previous_time
            if elapsed <= 0:
                return
            if elapsed > MAX_GAP:
                self.break_stroke()

        valid = [
            hand
            for hand in hands
            if len(hand.landmarks) == 21
            and all(isfinite(value) for p in hand.landmarks for value in p)
            and all(0 <= value <= 1 for value in hand.landmarks[8][:2])
        ]
        if not valid:
            self.break_stroke()
            return

        hand = self._match(valid)
        if hand is None:
            self.break_stroke()
            if len(valid) != 1:
                return
            hand = valid[0]
        self._previous_hand = hand
        self._previous_time = timestamp
        x, y, _ = hand.landmarks[8]
        self._append((x, y))

    def _match(self, hands: list[Hand]) -> Hand | None:
        previous = self._previous_hand
        if previous is None:
            return max(hands, key=lambda hand: hand.size)
        ranked = sorted(
            (
                (_distance(previous.center, hand.center), hand)
                for hand in hands
                if not previous.handedness
                or not hand.handedness
                or previous.handedness == hand.handedness
            ),
            key=lambda item: item[0],
        )
        if not ranked or ranked[0][0] > MAX_HAND_MOVE:
            return None
        if len(ranked) > 1 and ranked[1][0] - ranked[0][0] < 0.035:
            return None
        return ranked[0][1]

    def _append(self, point: Point) -> None:
        stroke = self._active
        if stroke is not None and _distance(stroke[-1], point) < MIN_STEP:
            return
        if (
            self._point_count >= MAX_POINTS
            or (stroke is None and len(self._strokes) >= MAX_STROKES)
            or (stroke is not None and len(stroke) >= MAX_POINTS_PER_STROKE)
        ):
            self.stop()
            self.limit_reached = True
            return
        if stroke is None:
            stroke = []
            self._strokes.append(stroke)
            self._active = stroke
        stroke.append(point)
        self._point_count += 1
        self.revision += 1
        if len(stroke) >= 3 and not self._active_is_face:
            origin, second = stroke[0], stroke[1]
            delta_x, delta_y = second[0] - origin[0], second[1] - origin[1]
            cross = delta_x * (point[1] - origin[1]) - delta_y * (point[0] - origin[0])
            if abs(cross) > MIN_STEP * _distance(origin, second):
                self._active_is_face = True

    def write_json(self, path: Path | str) -> None:
        """Atomically replace a JSON export with normalized 2D paths and no camera data."""
        destination = Path(path)
        temporary: Path | None = None
        completed_faces = {id(face) for face in self._faces}
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=destination.parent, delete=False
            ) as stream:
                temporary = Path(stream.name)
                json.dump(
                    {
                        "version": 1,
                        "coordinates": {
                            "space": "normalized_mirrored_camera_image",
                            "origin": "top_left",
                            "axes": ["right", "down"],
                            "range": [0, 1],
                        },
                        "strokes": self._strokes,
                        "closed_face_strokes": [
                            index
                            for index, stroke in enumerate(self._strokes)
                            if id(stroke) in completed_faces
                        ]
                        if self.fill_faces
                        else [],
                        "display": {
                            "show_points": self.show_points,
                            "show_lines": self.show_lines,
                            "fill_faces": self.fill_faces,
                        },
                    },
                    stream,
                    indent=2,
                    allow_nan=False,
                )
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
