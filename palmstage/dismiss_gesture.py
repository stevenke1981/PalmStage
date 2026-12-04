"""Recognize a one-handed air X followed by a forward push."""

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from math import hypot, isfinite
from typing import Literal

from .gestures import Hand, Point

DismissPhase = Literal["idle", "tracing", "armed", "fired"]

TRACE_WINDOW = 2.0
SAMPLE_GAP = 0.18
LIFT_GAP = 0.28
ARM_WINDOW = 0.95
PUSH_GROWTH = 1.30
PUSH_CONFIRMATION = 0.065
COOLDOWN = 0.35
_EPSILON = 1e-9


@dataclass(frozen=True, slots=True)
class DismissState:
    phase: DismissPhase = "idle"
    fired: bool = False
    progress: float = 0.0


@dataclass(frozen=True, slots=True)
class _Segment:
    start: Point
    end: Point
    began: float
    ended: float
    length: float
    slope: int


def _distance(a: Point, b: Point) -> float:
    return hypot(a[0] - b[0], a[1] - b[1])


def _line(samples: Sequence[tuple[float, Point]], start_index: int) -> _Segment | None:
    began, start = samples[start_index]
    ended, end = samples[-1]
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = hypot(dx, dy)
    if (
        not 0.11 <= ended - began <= 0.85
        or min(abs(dx), abs(dy)) < 0.095
        or not 0.16 <= length <= 0.64
        or min(abs(dx), abs(dy)) < 0.39 * max(abs(dx), abs(dy))
    ):
        return None
    previous_projection = 0.0
    for _, point in samples[start_index + 1 : -1]:
        px, py = point[0] - start[0], point[1] - start[1]
        if abs(dx * py - dy * px) > length * min(0.030, length * 0.13):
            return None
        projected = (px * dx + py * dy) / length
        if projected < previous_projection - 0.018 or projected > length + 0.018:
            return None
        previous_projection = max(previous_projection, projected)
    return _Segment(start, end, began, ended, length, 1 if dx * dy > 0 else -1)


def _crosses(first: _Segment, second: _Segment) -> bool:
    if (
        first.slope == second.slope
        or first.ended > second.began + _EPSILON
        or second.ended - first.began > TRACE_WINDOW
        or min(first.length, second.length) < 0.48 * max(first.length, second.length)
    ):
        return False
    ax = first.end[0] - first.start[0]
    ay = first.end[1] - first.start[1]
    bx = second.end[0] - second.start[0]
    by = second.end[1] - second.start[1]
    cx = second.start[0] - first.start[0]
    cy = second.start[1] - first.start[1]
    cross = ax * by - ay * bx
    if abs(cross) < _EPSILON:
        return False
    first_fraction = (cx * by - cy * bx) / cross
    second_fraction = (cx * ay - cy * ax) / cross
    return 0.20 <= first_fraction <= 0.80 and 0.20 <= second_fraction <= 0.80


class DismissGesture:
    """Reject incomplete traces and require sustained, spatially stable growth."""

    def __init__(self) -> None:
        self._samples: deque[tuple[float, Point]] = deque(maxlen=45)
        self._segments: deque[_Segment] = deque(maxlen=96)
        self.reset()

    def reset(self) -> None:
        self._clear_trace()
        self._last_timestamp: float | None = None
        self._last_hand: Hand | None = None
        self._handedness = ""
        self._last_seen = 0.0
        self._lifted = False
        self._fired_at: float | None = None
        self._release_since: float | None = None
        self._state = DismissState()

    def _clear_trace(self) -> None:
        self._samples.clear()
        self._segments.clear()
        self._armed_at: float | None = None
        self._anchor: Point = (0.5, 0.5)
        self._armed_origin: Point = self._anchor
        self._tail_direction: Point = (0.0, 0.0)
        self._baseline = 0.0
        self._baseline_dimensions = (0.0, 0.0)
        self._push_since: float | None = None

    def _observation(self, hands: Sequence[Hand]) -> Hand | None:
        if len(hands) != 1:
            return None
        hand = hands[0]
        if (
            len(hand.landmarks) != 21
            or not isfinite(hand.aspect)
            or not 0.25 <= hand.aspect <= 4.0
            or not all(isfinite(x) for point in hand.landmarks for x in point)
            or not all(0 <= x <= 1 for x in hand.landmarks[8][:2])
            or hand.size < 0.015
        ):
            return None
        return hand

    def update(self, hands: Sequence[Hand], timestamp: float) -> DismissState:
        previous = self._last_timestamp
        if not isfinite(timestamp):
            if self._fired_at is None:
                self._clear_trace()
                self._state = DismissState()
            return DismissState(self._state.phase, progress=self._state.progress)
        if previous is not None and timestamp <= previous:
            return DismissState(self._state.phase, progress=self._state.progress)
        self._last_timestamp = timestamp
        hand = self._observation(hands)
        if self._fired_at is not None:
            self._state = self._after_fire(hand, timestamp)
            return self._state
        if hand is None:
            self._samples.clear()
            self._lifted = not hands
            if (
                hands
                or self._armed_at is not None
                or timestamp - self._last_seen > LIFT_GAP
            ):
                self._clear_trace()
                self._last_hand = None
                self._handedness = ""
            self._state = (
                DismissState("tracing", progress=0.5)
                if self._segments
                else DismissState()
            )
            return self._state

        last = self._last_hand
        if last is not None and not self._continuous(last, hand, timestamp):
            self._clear_trace()
            self._handedness = ""
        if hand.handedness:
            self._handedness = hand.handedness
        self._last_hand = hand
        self._last_seen = timestamp
        self._lifted = False

        if self._armed_at is not None:
            self._state = self._push(hand, timestamp)
        else:
            self._state = self._trace(hand, timestamp)
        return self._state

    def _continuous(self, previous: Hand, current: Hand, now: float) -> bool:
        gap = now - self._last_seen
        if (
            self._handedness
            and current.handedness
            and self._handedness != current.handedness
        ):
            return False
        distance = _distance(previous.center, current.center)
        if self._lifted:
            return (
                gap <= LIFT_GAP + _EPSILON
                and bool(self._handedness)
                and current.handedness == self._handedness
                and distance <= 0.51
            )
        return gap <= SAMPLE_GAP + _EPSILON and distance <= 0.15

    def _trace(self, hand: Hand, now: float) -> DismissState:
        while self._segments and now - self._segments[0].began > TRACE_WINDOW:
            self._segments.popleft()
        if hand.distance(0, 8) <= hand.distance(0, 6) + 0.13 * hand.size:
            self._samples.clear()
            return (
                DismissState("tracing", progress=0.5)
                if self._segments
                else DismissState()
            )
        x, y, _ = hand.landmarks[8]
        point = (x, y)
        if self._samples and _distance(self._samples[-1][1], point) < 0.005:
            return (
                DismissState("tracing", progress=0.5)
                if self._segments
                else DismissState()
            )
        self._samples.append((now, point))
        if len(self._samples) < 5:
            return (
                DismissState("tracing", progress=0.5)
                if self._segments
                else DismissState()
            )
        samples = tuple(self._samples)
        best: _Segment | None = None
        for index in range(len(samples) - 4):
            segment = _line(samples, index)
            if segment is None:
                continue
            if any(_crosses(first, segment) for first in self._segments):
                self._armed_at = now
                self._anchor = self._armed_origin = hand.center
                self._tail_direction = (
                    (segment.end[0] - segment.start[0]) / segment.length,
                    (segment.end[1] - segment.start[1]) / segment.length,
                )
                self._baseline = hand.size
                self._baseline_dimensions = hand.distance(0, 9), hand.distance(5, 17)
                self._samples.clear()
                self._segments.clear()
                return DismissState("armed")
            if best is None or segment.length > best.length:
                best = segment
        if best is not None:
            self._segments.append(best)
        return (
            DismissState("tracing", progress=0.5) if self._segments else DismissState()
        )

    def _push(self, hand: Hand, now: float) -> DismissState:
        assert self._armed_at is not None
        growth = hand.size / self._baseline
        offset = _distance(hand.center, self._anchor)
        if now - self._armed_at > ARM_WINDOW:
            self._clear_trace()
            return DismissState()
        if growth < 1.09 and offset > 0.01:
            vx, vy = self._tail_direction
            dx = hand.center[0] - self._armed_origin[0]
            dy = hand.center[1] - self._armed_origin[1]
            along = dx * vx + dy * vy
            if -0.015 <= along <= 0.24 and abs(dx * vy - dy * vx) < 0.04:
                # The trace may qualify just after the crossing. Follow the
                # continuation of its second diagonal before a push begins.
                self._anchor = hand.center
                offset = 0.0
        if offset > 0.13:
            self._clear_trace()
            return DismissState()
        if growth >= 1.09 and offset > 0.075:
            self._clear_trace()
            return DismissState()
        palm_length, palm_width = self._baseline_dimensions
        if (
            growth >= PUSH_GROWTH
            and hand.distance(0, 9) >= 1.19 * palm_length
            and hand.distance(5, 17) >= 1.19 * palm_width
        ):
            if self._push_since is None:
                self._push_since = now
            elif now - self._push_since + _EPSILON >= PUSH_CONFIRMATION:
                self._fired_at = now
                return DismissState("fired", fired=True, progress=1.0)
        else:
            self._push_since = None
        return DismissState(
            "armed", progress=min(1.0, max(0.0, (growth - 1) / (PUSH_GROWTH - 1)))
        )

    def _after_fire(self, hand: Hand | None, now: float) -> DismissState:
        assert self._fired_at is not None
        if hand is None or hand.size <= self._baseline * 1.12:
            if self._release_since is None:
                self._release_since = now
            if now - self._release_since >= 0.10 and now - self._fired_at >= COOLDOWN:
                self.reset()
                self._last_timestamp = now
                return DismissState()
        else:
            self._release_since = None
        return DismissState("fired", progress=1.0)
