from math import cos, pi, sin

import pytest

from palmstage.dismiss_gesture import DismissGesture, DismissState
from palmstage.gestures import Hand, Point

POSE = (
    (0.015, 0.195),
    (-0.028, 0.166),
    (-0.05, 0.140),
    (-0.080, 0.113),
    (-0.105, 0.083),
    (0.0, 0.104),
    (0.0, 0.069),
    (0.0, 0.033),
    (0.0, 0.0),
    (0.036, 0.099),
    (0.041, 0.055),
    (0.044, 0.025),
    (0.047, -0.007),
    (0.068, 0.111),
    (0.073, 0.071),
    (0.075, 0.045),
    (0.077, 0.018),
    (0.095, 0.131),
    (0.105, 0.101),
    (0.114, 0.078),
    (0.122, 0.056),
)


def hand(tip: Point, scale: float = 1.0, side: str = "Right") -> Hand:
    center_x = sum(POSE[i][0] for i in (0, 5, 9, 13, 17)) / 5
    center_y = sum(POSE[i][1] for i in (0, 5, 9, 13, 17)) / 5
    return Hand(
        tuple(
            (
                tip[0] + center_x + (dx - center_x) * scale,
                tip[1] + center_y + (dy - center_y) * scale,
                0.0,
            )
            for dx, dy in POSE
        ),
        side,
        4 / 3,
    )


def trace(
    engine: DismissGesture, points: list[Point], t: float = 1.0
) -> tuple[float, DismissState]:
    state = DismissState()
    for point in points:
        state = engine.update((hand(point),), t)
        assert not state.fired
        t += 1 / 30
    return t, state


def line(first: Point, last: Point, frames: int = 10) -> list[Point]:
    return [
        tuple2(
            first[0] + (last[0] - first[0]) * i / (frames - 1),
            first[1] + (last[1] - first[1]) * i / (frames - 1),
        )
        for i in range(frames)
    ]


def tuple2(x: float, y: float) -> Point:
    return x, y


def push(
    engine: DismissGesture,
    end: Point,
    t: float,
    *,
    side: str = "Right",
    move_x: float = 0.0,
) -> list[DismissState]:
    return [
        engine.update(
            (hand((end[0] + move_x * i / 5, end[1]), growth, side),), t + i / 30
        )
        for i, growth in enumerate((1.02, 1.11, 1.22, 1.32, 1.37, 1.42))
    ]


@pytest.mark.parametrize(
    "route",
    [
        [(0.32, 0.30), (0.65, 0.61), (0.66, 0.29), (0.33, 0.62)],
        [(0.62, 0.29), (0.32, 0.58), (0.32, 0.30), (0.63, 0.59)],
        [(0.32, 0.60), (0.68, 0.28), (0.33, 0.28), (0.68, 0.60)],
    ],
)
def test_either_slope_and_direction_arms_then_fires_after_stable_push(
    route: list[Point],
) -> None:
    engine = DismissGesture()
    points = (
        line(route[0], route[1]) + line(route[1], route[2]) + line(route[2], route[3])
    )
    t, state = trace(engine, points)
    assert state.phase == "armed"
    outputs = push(engine, route[-1], t)
    assert sum(state.fired for state in outputs) == 1
    assert outputs[-1].phase == "fired"
    assert not engine.update((hand(route[-1], 1.50),), t + 0.21).fired
    assert not engine.update((hand(route[-1], 1.50),), t + 0.24).fired
    assert engine.update((), t + 0.6).phase == "fired"
    assert engine.update((), t + 0.75).phase == "idle"


def test_brief_lift_can_join_two_diagonals_with_known_same_hand() -> None:
    engine = DismissGesture()
    t, state = trace(engine, line((0.32, 0.30), (0.65, 0.61)))
    assert state.phase == "tracing"
    engine.update((), t)
    end = (0.33, 0.62)
    t, state = trace(engine, line((0.66, 0.29), end), t + 0.09)
    assert state.phase == "armed"
    assert any(state.fired for state in push(engine, end, t))


@pytest.mark.parametrize(
    "points",
    [
        line((0.25, 0.40), (0.76, 0.41)),
        line((0.32, 0.30), (0.65, 0.61)),
        line((0.31, 0.30), (0.61, 0.60)) + line((0.61, 0.60), (0.72, 0.30)),
        [
            (0.50 + 0.19 * cos(i * pi / 20), 0.45 + 0.19 * sin(i * pi / 20))
            for i in range(41)
        ],
    ],
)
def test_swipes_one_diagonal_v_and_loop_cannot_clear_even_if_pushed(
    points: list[Point],
) -> None:
    engine = DismissGesture()
    t, state = trace(engine, points)
    assert state.phase != "armed"
    assert not any(state.fired for state in push(engine, points[-1], t))


def armed() -> tuple[DismissGesture, float, Point]:
    engine = DismissGesture()
    end = (0.33, 0.62)
    t, state = trace(
        engine,
        line((0.32, 0.30), (0.65, 0.61))
        + line((0.65, 0.61), (0.66, 0.29))
        + line((0.66, 0.29), end),
    )
    assert state.phase == "armed"
    return engine, t, end


def test_armed_x_expires_without_push_and_rejects_lateral_growth() -> None:
    engine, t, end = armed()
    for index in range(35):
        assert not engine.update((hand(end),), t + index / 30).fired
    assert not any(state.fired for state in push(engine, end, t + 35 / 30))
    engine, t, end = armed()
    assert not any(state.fired for state in push(engine, end, t, move_x=0.17))


def test_arm_is_lost_on_gap_handedness_change_or_second_hand() -> None:
    for issue in ("gap", "swapped", "second", "lost"):
        engine, t, end = armed()
        if issue == "gap":
            t += 0.25
        elif issue == "swapped":
            assert not any(state.fired for state in push(engine, end, t, side="Left"))
            continue
        elif issue == "second":
            engine.update((hand(end), hand((0.74, 0.45), side="Left")), t)
            t += 1 / 30
        else:
            engine.update((), t)
            t += 1 / 30
        assert not any(state.fired for state in push(engine, end, t))


def test_stale_samples_do_not_extend_growth_and_cannot_reemit_action() -> None:
    engine, t, end = armed()
    engine.update((hand(end, 1.4),), t)
    assert not engine.update((hand(end, 1.4),), t).fired
    assert not engine.update((hand(end, 1.4),), t - 1).fired
    fired = engine.update((hand(end, 1.4),), t + 0.07)
    assert fired.fired
    repeated = engine.update((hand(end, 1.4),), t + 0.07)
    assert repeated.phase == "fired" and not repeated.fired


def test_push_alone_and_traces_with_curl_do_not_clear() -> None:
    engine = DismissGesture()
    assert not any(state.fired for state in push(engine, (0.5, 0.5), 0.0))

    route = (
        line((0.32, 0.30), (0.65, 0.61))
        + line((0.65, 0.61), (0.66, 0.29))
        + line((0.66, 0.29), (0.33, 0.62))
    )
    for index, point in enumerate(route):
        sample = hand(point)
        landmarks = list(sample.landmarks)
        x, y, z = landmarks[8]
        landmarks[6] = x, y - 0.025, z
        state = engine.update(
            (Hand(tuple(landmarks), "Right", sample.aspect),), 1 + index / 30
        )
        assert state.phase == "idle"
    assert not any(state.fired for state in push(engine, route[-1], 2.0))


def test_width_only_change_does_not_count_as_a_forward_push() -> None:
    engine, t, end = armed()
    sample = hand(end)
    center_x, _ = sample.center
    for index, scale in enumerate((1.1, 1.2, 1.4, 1.6, 1.65, 1.7)):
        uneven = Hand(
            tuple(
                (center_x + scale * (x - center_x), y, z)
                for x, y, z in sample.landmarks
            ),
            "Right",
            sample.aspect,
        )
        assert not engine.update((uneven,), t + index / 30).fired


def test_unknown_handedness_does_not_allow_a_known_hand_swap() -> None:
    engine, t, end = armed()
    engine.update((hand(end, 1.0, ""),), t)
    assert not any(state.fired for state in push(engine, end, t + 1 / 30, side="Left"))
