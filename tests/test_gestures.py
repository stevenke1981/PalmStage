import pytest

from palmstage.gestures import EventKind, GestureEngine, Hand


def palm(
    x: float = 0.5,
    y: float = 0.5,
    *,
    size: float = 1.0,
    pinch: bool = False,
    handedness: str = "Right",
) -> Hand:
    points = [
        (0.00, 0.09),
        (-0.03, 0.05),
        (-0.05, 0.03),
        (-0.07, 0.01),
        (-0.09, -0.02),
        (-0.045, -0.015),
        (-0.045, -0.055),
        (-0.045, -0.075),
        (-0.045, -0.095),
        (-0.015, -0.025),
        (-0.015, -0.075),
        (-0.015, -0.095),
        (-0.015, -0.12),
        (0.015, -0.02),
        (0.015, -0.065),
        (0.015, -0.09),
        (0.015, -0.11),
        (0.045, -0.01),
        (0.045, -0.05),
        (0.045, -0.07),
        (0.045, -0.09),
    ]
    if pinch:
        points[4] = (-0.048, -0.095)
    return Hand(
        tuple((x + dx * size, y + dy * size, 0.0) for dx, dy in points), handedness
    )


def kinds(engine: GestureEngine, t: float, *hands: Hand) -> list[EventKind]:
    return [event.kind for event in engine.update(hands, t)]


@pytest.mark.parametrize("size", [0.55, 1.0, 1.5])
def test_pinch_requires_open_hand_and_dwell_then_releases_on_loss(size: float) -> None:
    engine = GestureEngine()
    pinched = palm(size=size, pinch=True)
    assert kinds(engine, 0.00, pinched) == ["track"]
    assert kinds(engine, 0.20, pinched) == ["track"]
    assert kinds(engine, 0.23, palm(size=size)) == ["track"]
    assert kinds(engine, 0.25, pinched) == ["track"]
    assert kinds(engine, 0.39, pinched) == ["track"]
    assert kinds(engine, 0.41, pinched) == ["track", "drag_start"]
    assert kinds(engine, 0.44, pinched) == ["track", "drag_move"]
    assert kinds(engine, 0.47) == ["drag_end"]
    assert kinds(engine, 0.50) == []


def test_drag_does_not_transfer_to_another_hand() -> None:
    engine = GestureEngine()
    kinds(engine, 0.00, palm())
    kinds(engine, 0.03, palm(pinch=True))
    assert "drag_start" in kinds(engine, 0.20, palm(pinch=True))
    other = palm(pinch=True, handedness="Left")
    assert kinds(engine, 0.23, other) == ["drag_end"]
    assert kinds(engine, 0.26, other) == ["track"]
    assert kinds(engine, 0.46, other) == ["track"]


def test_resize_uses_absolute_ratio_and_releases_on_partner_loss() -> None:
    engine = GestureEngine()
    kinds(engine, 0.00, palm(0.35, size=1.1), palm(0.65, handedness="Left"))
    first, second = (
        palm(0.35, size=1.1, pinch=True),
        palm(0.65, pinch=True, handedness="Left"),
    )
    assert kinds(engine, 0.02, first, second) == ["track"]
    assert kinds(engine, 0.18, second, first) == ["track", "resize_start"]
    events = engine.update(
        [palm(0.30, size=1.1, pinch=True), palm(0.70, pinch=True, handedness="Left")],
        0.22,
    )
    assert events[-1].kind == "resize_move"
    assert events[-1].value == pytest.approx(4 / 3)
    assert kinds(engine, 0.25, first) == ["track", "resize_end"]
    assert kinds(engine, 0.45, first) == ["track"]


@pytest.mark.parametrize(
    ("dx", "dy", "expected"),
    [
        (0.08, 0.0, "snap_right"),
        (-0.08, 0.0, "snap_left"),
        (0.0, 0.08, "minimize"),
    ],
)
def test_open_swipe_is_directional_and_cools_down(
    dx: float, dy: float, expected: str
) -> None:
    engine = GestureEngine()
    events = [
        kind
        for i in range(5)
        for kind in kinds(engine, i * 0.05, palm(0.5 + i * dx, 0.5 + i * dy))
        if kind != "track"
    ]
    assert events == [expected]


def test_swipe_requires_continuous_open_palm_for_at_least_150ms() -> None:
    engine = GestureEngine()
    assert kinds(engine, 0.00, palm()) == ["track"]
    assert kinds(engine, 0.04, palm(0.60)) == ["track"]
    assert kinds(engine, 0.09, palm(0.72)) == ["track"]
    assert kinds(engine, 0.12, palm(0.75, pinch=True)) == ["track"]
    assert kinds(engine, 0.18, palm(0.75)) == ["track"]
    assert kinds(engine, 0.22, palm(0.80)) == ["track"]


def test_upward_swipe_does_not_minimize() -> None:
    engine = GestureEngine()
    for i in range(5):
        assert kinds(engine, i * 0.05, palm(y=0.70 - i * 0.08)) == ["track"]


def test_swipe_uses_starting_pointer_for_targeting() -> None:
    engine = GestureEngine()
    start = engine.update([palm(0.35)], 0.00)[0]
    kinds(engine, 0.06, palm(0.43))
    kinds(engine, 0.12, palm(0.51))
    track, snap = engine.update([palm(0.59)], 0.18)
    assert snap.kind == "snap_right"
    assert (snap.x, snap.y) == (start.x, start.y)
    assert track.x > snap.x
    assert start.value == 0.0
    assert track.value > 0.0


def test_pose_distinguishes_fist_from_pinch() -> None:
    assert palm().pose == "open"
    assert palm(pinch=True).pose == "pinch"
    points = list(palm().landmarks)
    for base, tip in ((5, 8), (9, 12), (13, 16), (17, 20)):
        points[tip] = points[base]
    points[4] = points[8]
    fist = Hand(tuple(points), "Right")
    assert fist.pose == "fist"
    assert Hand(()).pose == "other"
    engine = GestureEngine()
    kinds(engine, 0.00, palm())
    assert kinds(engine, 0.03, fist) == ["track"]
    assert kinds(engine, 0.20, fist) == ["track"]


def thumbs_up(x: float = 0.5) -> Hand:
    points = list(palm(x).landmarks)
    for base, tip in ((5, 8), (9, 12), (13, 16), (17, 20)):
        points[tip] = points[base]
    for joint, y in ((2, 0.50), (3, 0.43), (4, 0.36)):
        points[joint] = (x - 0.08, y, 0.0)
    return Hand(tuple(points), "Right")


def test_thumbs_up_has_no_window_or_effect_action() -> None:
    assert thumbs_up().pose == "thumbs_up"
    engine = GestureEngine()
    for i in range(5):
        assert kinds(engine, i * 0.05, thumbs_up(0.38 + i * 0.08)) == ["track"]
    for i in range(5, 15):
        assert kinds(engine, i * 0.05, thumbs_up(0.70)) == ["track"]
    assert kinds(engine, 0.75, palm(0.70, pinch=True)) == ["track"]
    assert kinds(engine, 0.91, palm(0.70, pinch=True)) == ["track"]


def test_switching_armed_open_palm_to_thumbs_up_cancels_charge() -> None:
    engine = GestureEngine()
    kinds(engine, 0.00, palm())
    kinds(engine, 0.20, palm())
    assert kinds(engine, 0.42, palm()) == ["track", "charge"]
    events = engine.update([thumbs_up()], 0.45)
    assert [(event.kind, event.value) for event in events[1:]] == [("charge", 0.0)]


def test_open_palm_arms_then_casts_on_forward_enlargement() -> None:
    engine = GestureEngine()
    assert kinds(engine, 0.00, palm()) == ["track"]
    assert kinds(engine, 0.20, palm()) == ["track"]
    assert kinds(engine, 0.39, palm()) == ["track"]
    assert kinds(engine, 0.41, palm()) == ["track", "charge"]
    assert kinds(engine, 0.44, palm(size=1.15)) == ["track", "charge"]
    events = engine.update([palm(size=1.32)], 0.47)
    assert [(event.kind, event.value) for event in events[1:-1]] == [("charge", 0.0)]
    assert events[-1].kind == "cast"
    assert kinds(engine, 0.50, palm(size=1.32)) == ["track"]


def test_gap_releases_before_reacquiring() -> None:
    engine = GestureEngine()
    kinds(engine, 0.00, palm())
    kinds(engine, 0.03, palm(pinch=True))
    assert kinds(engine, 0.20, palm(pinch=True)) == ["track", "drag_start"]
    assert kinds(engine, 0.80, palm(pinch=True)) == ["drag_end", "track"]


def test_pointer_mapping_and_filter() -> None:
    engine = GestureEngine()
    left = engine.update([palm(0.18, 0.20)], 0.00)[0]
    assert (left.x, left.y) == (0.0, 0.0)
    smooth = engine.update([palm(0.25, 0.30)], 0.03)[0]
    assert 0 < smooth.x < (0.25 - 0.045 - 0.15) / 0.70
    assert 0 < smooth.y < (0.30 - 0.095 - 0.15) / 0.70
