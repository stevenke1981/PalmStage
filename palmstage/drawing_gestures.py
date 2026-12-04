"""Dwell-based commands for the air-drawing canvas."""

from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite
from typing import Literal

from .gestures import Hand

DrawingAction = Literal["fill", "clear"]
HOLD_SECONDS: dict[DrawingAction, float] = {"fill": 0.7, "clear": 1.2}
MAX_SAMPLE_GAP = 0.20
TIME_EPSILON = 1e-9


@dataclass(frozen=True, slots=True)
class DrawingGestureState:
    action: DrawingAction | None = None
    candidate: DrawingAction | None = None
    progress: float = 0.0
    suppress_drawing: bool = False


class DrawingGestureEngine:
    """Recognize one command during each uninterrupted hold and release cycle."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._candidate: DrawingAction | None = None
        self._started_at = 0.0
        self._last_timestamp: float | None = None
        self._latched = False
        self._progress = 0.0

    def update(self, hands: Sequence[Hand], timestamp: float) -> DrawingGestureState:
        previous = self._last_timestamp
        if not isfinite(timestamp) and not self._latched:
            self._candidate = None
            self._progress = 0.0
        if not isfinite(timestamp) or (previous is not None and timestamp <= previous):
            return DrawingGestureState(
                candidate=self._candidate,
                progress=self._progress,
                suppress_drawing=True,
            )

        self._last_timestamp = timestamp
        had_command_pose = self._candidate is not None or self._latched
        candidate = self._classify(hands)
        if candidate is None:
            self._candidate = None
            self._progress = 0.0
            self._latched = False
            return DrawingGestureState(suppress_drawing=had_command_pose)
        if self._latched:
            return DrawingGestureState(
                candidate=self._candidate, progress=1.0, suppress_drawing=True
            )

        gap = (
            previous is not None
            and timestamp - previous > MAX_SAMPLE_GAP + TIME_EPSILON
        )
        if gap or candidate != self._candidate:
            self._candidate = candidate
            self._started_at = timestamp
        elapsed = timestamp - self._started_at
        duration = HOLD_SECONDS[candidate]
        if elapsed + TIME_EPSILON >= duration:
            self._progress = 1.0
            self._latched = True
            return DrawingGestureState(candidate, candidate, 1.0, True)
        self._progress = elapsed / duration
        return DrawingGestureState(
            candidate=candidate, progress=self._progress, suppress_drawing=True
        )

    @staticmethod
    def _classify(hands: Sequence[Hand]) -> DrawingAction | None:
        if len(hands) == 1 and hands[0].pose == "thumbs_up":
            return "fill"
        if len(hands) == 2 and all(hand.pose == "fist" for hand in hands):
            return "clear"
        return None
