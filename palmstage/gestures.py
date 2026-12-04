"""Camera-independent gesture recognition. Positions use mirrored image coordinates."""

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from math import hypot, pi
from typing import Literal

Point = tuple[float, float]
Landmark = tuple[float, float, float]
Pose = Literal["open", "pinch", "fist", "thumbs_up", "other"]
EventKind = Literal[
    "track",
    "drag_start",
    "drag_move",
    "drag_end",
    "resize_start",
    "resize_move",
    "resize_end",
    "snap_left",
    "snap_right",
    "minimize",
    "charge",
    "cast",
]


@dataclass(frozen=True, slots=True)
class Hand:
    landmarks: tuple[Landmark, ...]
    handedness: str = ""
    aspect: float = 1.0

    @property
    def center(self) -> Point:
        palm = [self.landmarks[i] for i in (0, 5, 9, 13, 17)]
        return sum(p[0] for p in palm) / 5, sum(p[1] for p in palm) / 5

    def distance(self, a: int, b: int) -> float:
        first, second = self.landmarks[a], self.landmarks[b]
        return hypot((first[0] - second[0]) * self.aspect, first[1] - second[1])

    @property
    def size(self) -> float:
        return (self.distance(0, 9) + self.distance(5, 17)) / 2

    @property
    def pinch_ratio(self) -> float:
        return self.distance(4, 8) / max(self.distance(5, 17), 0.001)

    @property
    def is_open(self) -> bool:
        return self.pinch_ratio >= 0.50 and all(
            self.distance(0, tip) > self.distance(0, middle) + 0.13 * self.size
            for middle, tip in ((6, 8), (10, 12), (14, 16), (18, 20))
        )

    @property
    def fingers_curled(self) -> bool:
        tip_limit = 0.45 * self.size
        return all(
            self.distance(base, tip) < tip_limit
            and self.distance(0, tip) < self.distance(0, middle)
            for base, middle, tip in (
                (5, 6, 8),
                (9, 10, 12),
                (13, 14, 16),
                (17, 18, 20),
            )
        )

    @property
    def thumb_points_up(self) -> bool:
        thumb_base, thumb_tip = self.landmarks[2], self.landmarks[4]
        rise = thumb_base[1] - thumb_tip[1]
        sideways = abs(thumb_base[0] - thumb_tip[0]) * self.aspect
        if rise < 0.50 * self.size or sideways > 0.95 * rise:
            return False
        reach = self.distance(2, 4)
        bent_reach = self.distance(2, 3) + self.distance(3, 4)
        return (
            reach >= 0.90 * bent_reach
            and self.landmarks[5][1] - thumb_tip[1] >= 0.25 * self.size
        )

    @property
    def pose(self) -> Pose:
        if len(self.landmarks) != 21 or self.size <= 0.015:
            return "other"
        if self.is_open:
            return "open"
        if self.fingers_curled:
            return "thumbs_up" if self.thumb_points_up else "fist"
        return "pinch" if self.pinch_ratio <= 0.28 else "other"


@dataclass(frozen=True, slots=True)
class Event:
    kind: EventKind
    x: float = 0.5
    y: float = 0.5
    value: float = 0.0


def _distance(a: Point, b: Point) -> float:
    return hypot(a[0] - b[0], a[1] - b[1])


def _active_box(value: float) -> float:
    return min(1.0, max(0.0, (value - 0.15) / 0.70))


class _OneEuro:
    def __init__(self) -> None:
        self.raw: Point = (0.5, 0.5)
        self.filtered: Point = self.raw
        self.velocity: Point = (0.0, 0.0)
        self.time: float | None = None

    def update(self, point: Point, t: float) -> Point:
        if self.time is None:
            self.raw = self.filtered = point
        else:
            dt = max(t - self.time, 0.001)
            derivative_alpha = self.alpha(1.0, dt)
            dx = (point[0] - self.raw[0]) / dt
            dy = (point[1] - self.raw[1]) / dt
            vx = self.velocity[0] + derivative_alpha * (dx - self.velocity[0])
            vy = self.velocity[1] + derivative_alpha * (dy - self.velocity[1])
            self.velocity = vx, vy
            ax = self.alpha(1.6 + 12.0 * abs(vx), dt)
            ay = self.alpha(1.6 + 12.0 * abs(vy), dt)
            self.filtered = (
                self.filtered[0] + ax * (point[0] - self.filtered[0]),
                self.filtered[1] + ay * (point[1] - self.filtered[1]),
            )
            self.raw = point
        self.time = t
        return self.filtered

    @staticmethod
    def alpha(cutoff: float, dt: float) -> float:
        return 1.0 / (1.0 + 1.0 / (2.0 * pi * cutoff * dt))


@dataclass(slots=True)
class _TrackedHand:
    hand: Hand
    ready: bool = False
    pinched_since: float | None = None

    def observe(self, hand: Hand, t: float) -> None:
        self.hand = hand
        ratio = hand.pinch_ratio
        if hand.fingers_curled:
            self.inhibit()
            return
        if ratio >= 0.42:
            self.ready = True
            self.pinched_since = None
        elif self.ready and ratio <= 0.28 and self.pinched_since is None:
            self.pinched_since = t

    def dwelled(self, t: float) -> bool:
        return self.pinched_since is not None and t - self.pinched_since >= 0.15

    def inhibit(self) -> None:
        self.ready = False
        self.pinched_since = None


class GestureEngine:
    """Converts monotonically timestamped hand observations into gesture events."""

    def __init__(self) -> None:
        self._primary: _TrackedHand | None = None
        self._secondary: _TrackedHand | None = None
        self._filter = _OneEuro()
        self._point: Point = (0.5, 0.5)
        self._dragging = False
        self._resize_baseline: float | None = None
        self._swipe_history: deque[tuple[float, Point, Point]] = deque()
        self._open_since: float | None = None
        self._open_center: Point = (0.5, 0.5)
        self._arm_timestamp: float | None = None
        self._arm_size = 0.0
        self._cooldown_until = 0.0
        self._last_t: float | None = None

    def reset(self) -> list[Event]:
        """Release interaction and require a fresh observation before acting again."""
        events = self._end_window_gesture() + self._clear_palm()
        self._primary = self._secondary = None
        self._filter = _OneEuro()
        self._last_t = None
        return events

    def _event(self, kind: EventKind, value: float = 0.0) -> Event:
        return Event(kind, *self._point, value)

    def _end_window_gesture(self) -> list[Event]:
        if self._resize_baseline is not None:
            self._resize_baseline = None
            return [self._event("resize_end")]
        if self._dragging:
            self._dragging = False
            return [self._event("drag_end")]
        return []

    def _clear_palm(self) -> list[Event]:
        events = [self._event("charge", 0.0)] if self._arm_timestamp is not None else []
        self._swipe_history.clear()
        self._open_since = self._arm_timestamp = None
        return events

    @staticmethod
    def _match(tracked: _TrackedHand, hands: Sequence[Hand]) -> Hand | None:
        previous = tracked.hand
        candidates = sorted(
            (
                (_distance(hand.center, previous.center), hand)
                for hand in hands
                if not previous.handedness
                or not hand.handedness
                or hand.handedness == previous.handedness
            ),
            key=lambda item: item[0],
        )
        if not candidates or candidates[0][0] > 0.16:
            return None
        if len(candidates) > 1 and candidates[1][0] - candidates[0][0] < 0.045:
            return None
        return candidates[0][1]

    def update(self, hands: Sequence[Hand], t: float) -> list[Event]:
        visible = [
            hand for hand in hands if len(hand.landmarks) == 21 and hand.size > 0.015
        ]
        events: list[Event] = []
        if self._last_t is not None:
            if t <= self._last_t:
                return []
            if t - self._last_t > 0.35:
                events.extend(self.reset())
        previous_time = self._last_t
        self._last_t = t

        primary = self._primary
        if not visible:
            return events + self.reset()
        if primary is None:
            primary = self._primary = _TrackedHand(
                max(visible, key=lambda hand: hand.size)
            )
            primary_hand = primary.hand
        else:
            match = self._match(primary, visible)
            if match is None:
                return events + self.reset()
            primary_hand = match
        primary.observe(primary_hand, t)

        others = [hand for hand in visible if hand is not primary_hand]
        secondary = self._secondary
        if secondary is not None:
            second_hand = self._match(secondary, others)
            if second_hand is None:
                secondary = self._secondary = None
            else:
                secondary.observe(second_hand, t)
        if secondary is None and others and self._resize_baseline is None:
            secondary = self._secondary = _TrackedHand(
                max(others, key=lambda hand: hand.size)
            )
            secondary.observe(secondary.hand, t)

        x, y, _ = primary_hand.landmarks[8]
        x, y = self._filter.update((x, y), t)
        point = _active_box(x), _active_box(y)
        speed = (
            _distance(point, self._point) / (t - previous_time)
            if previous_time is not None
            else 0.0
        )
        self._point = point
        events.append(self._event("track", speed))
        window_events = self._update_window(primary, secondary, t)
        if window_events or primary.pinched_since is not None or len(visible) != 1:
            return events + window_events + self._clear_palm()
        return events + self._update_palm(primary.hand, t)

    def _update_window(
        self,
        primary: _TrackedHand,
        secondary: _TrackedHand | None,
        t: float,
    ) -> list[Event]:
        if self._resize_baseline is not None:
            if (
                primary.pinched_since is not None
                and secondary is not None
                and secondary.pinched_since is not None
            ):
                separation = _distance(primary.hand.center, secondary.hand.center)
                scale = min(2.5, max(0.4, separation / self._resize_baseline))
                return [self._event("resize_move", scale)]
            primary.inhibit()
            if secondary is not None:
                secondary.inhibit()
            return self._end_window_gesture()

        if primary.dwelled(t) and secondary is not None and secondary.dwelled(t):
            separation = _distance(primary.hand.center, secondary.hand.center)
            if separation >= 0.08:
                events = self._end_window_gesture()
                self._resize_baseline = separation
                return events + [self._event("resize_start", 1.0)]

        if self._dragging:
            if primary.pinched_since is None:
                return self._end_window_gesture()
            return [self._event("drag_move")]
        if primary.dwelled(t) and (
            secondary is None or secondary.pinched_since is None
        ):
            self._dragging = True
            return [self._event("drag_start")]
        return []

    def _update_palm(self, hand: Hand, t: float) -> list[Event]:
        if not hand.is_open or t < self._cooldown_until:
            return self._clear_palm()

        center = hand.center
        if self._arm_timestamp is not None:
            if (
                _distance(center, self._open_center) > 0.10
                or t - self._arm_timestamp > 1.25
            ):
                return self._clear_palm()
            growth = hand.size / self._arm_size
            if growth >= 1.28:
                self._cooldown_until = t + 0.85
                return self._clear_palm() + [self._event("cast", growth)]
            return [self._event("charge", 1.0)]

        while self._swipe_history and t - self._swipe_history[0][0] > 0.28:
            self._swipe_history.popleft()
        for previous_t, previous, pointer in self._swipe_history:
            if t - previous_t < 0.15:
                continue
            dx, dy = center[0] - previous[0], center[1] - previous[1]
            kind: EventKind | None = None
            if abs(dx) >= 0.18 and abs(dx) >= 1.5 * abs(dy):
                kind = "snap_left" if dx < 0 else "snap_right"
            elif dy >= 0.18 and dy >= 1.5 * abs(dx):
                kind = "minimize"
            if kind is not None:
                self._cooldown_until = t + 0.65
                return self._clear_palm() + [Event(kind, *pointer)]
        self._swipe_history.append((t, center, self._point))

        if self._open_since is None or _distance(center, self._open_center) > 0.04:
            self._open_since, self._open_center = t, center
        if t - self._open_since >= 0.40:
            self._arm_timestamp = t
            self._arm_size = hand.size
            return [self._event("charge", 1.0)]
        return []
