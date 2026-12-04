from unittest.mock import Mock

import pytest

from palmstage.drawing_gestures import DrawingAction, DrawingGestureEngine
from palmstage.gestures import Hand, Pose


def hand(pose: Pose) -> Hand:
    return Mock(spec=Hand, pose=pose)


@pytest.mark.parametrize(
    ("action", "poses", "duration"),
    [("fill", ("thumbs_up",), 0.7), ("clear", ("fist", "fist"), 1.2)],
)
def test_exact_hold_emits_once_until_release(
    action: DrawingAction, poses: tuple[Pose, ...], duration: float
) -> None:
    engine = DrawingGestureEngine()
    hands = tuple(map(hand, poses))
    for sample in range(round(duration * 10)):
        state = engine.update(hands, 10 + sample * 0.1)
        assert state.action is None and state.candidate == action
        assert state.progress == pytest.approx(sample * 0.1 / duration)
        assert state.suppress_drawing
    fired = engine.update(hands, 10 + duration)
    assert fired.action == action and fired.progress == 1
    held = engine.update(hands, 10 + duration + 0.1)
    assert held.action is None and held.progress == 1 and held.suppress_drawing
    released = engine.update((hand("open"),), 10 + duration + 0.2)
    assert (
        released.action is None and released.progress == 0 and released.suppress_drawing
    )
    neutral = engine.update((hand("open"),), 10 + duration + 0.3)
    assert not neutral.suppress_drawing
    assert engine.update(hands, 10 + duration + 0.4).progress == 0


def test_loss_and_gap_restart_hold_and_pause_reset_removes_history() -> None:
    engine = DrawingGestureEngine()
    thumb = (hand("thumbs_up"),)
    engine.update(thumb, 1.0)
    assert engine.update(thumb, 1.2).progress == pytest.approx(0.2 / 0.7)
    dropped = engine.update(thumb, 1.401)
    assert dropped.action is None and dropped.progress == 0
    assert engine.update((), 1.45).suppress_drawing
    assert engine.update(thumb, 1.5).progress == 0
    engine.reset()
    assert not engine.update((), 0.5).suppress_drawing


def test_commands_require_exact_hand_count_and_pose() -> None:
    engine = DrawingGestureEngine()
    thumb, fist, open_hand = hand("thumbs_up"), hand("fist"), hand("open")
    for index, hands in enumerate(
        (
            (thumb, thumb),
            (thumb, open_hand),
            (fist,),
            (fist, fist, thumb),
            (fist, thumb),
        )
    ):
        state = engine.update(hands, index * 0.1)
        assert state.action is None and state.candidate is None
        assert state.progress == 0 and not state.suppress_drawing


def test_switching_commands_restarts_dwell_and_latch_blocks_direct_switch() -> None:
    engine = DrawingGestureEngine()
    thumb, fists = (hand("thumbs_up"),), (hand("fist"), hand("fist"))
    engine.update(thumb, 0.0)
    engine.update(thumb, 0.1)
    assert engine.update(fists, 0.2).progress == 0
    for index in range(1, 12):
        assert engine.update(fists, 0.2 + index * 0.1).action is None
    assert engine.update(fists, 1.4).action == "clear"
    for index in range(1, 10):
        held = engine.update(thumb, 1.4 + index * 0.1)
        assert held.action is None and held.suppress_drawing
    assert engine.update((), 2.5).suppress_drawing
    assert engine.update(thumb, 2.6).candidate == "fill"


def test_duplicate_and_invalid_timestamps_cannot_emit_or_release() -> None:
    engine = DrawingGestureEngine()
    thumb = (hand("thumbs_up"),)
    engine.update(thumb, 0.0)
    engine.update(thumb, 0.1)
    duplicate = engine.update((), 0.1)
    assert duplicate.candidate == "fill" and duplicate.suppress_drawing
    assert engine.update(thumb, float("nan")).action is None
    assert engine.update(thumb, 0.15).progress == 0
    for index in range(1, 7):
        assert engine.update(thumb, 0.15 + index * 0.1).action is None
    assert engine.update(thumb, 0.85).action == "fill"
    assert engine.update((), 0.8).suppress_drawing
    assert engine.update(thumb, 1.5).action is None
