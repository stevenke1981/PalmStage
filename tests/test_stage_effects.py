"""Exercise drawing effects without a camera, desktop hooks, or a native window."""

from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from palmstage import visuals


@dataclass
class Clock:
    now: float = 100.0


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    timer = Clock()
    monkeypatch.setattr(visuals, "monotonic", lambda: timer.now)
    return timer


def render(effects: visuals.Effects, *, width: int = 800, height: int = 500) -> QImage:
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        effects.paint(painter, QRectF(0, 0, width, height), 1.0)
    return image


def test_charge_animates_locally_and_cast_finishes_charge(
    qt: QApplication, clock: Clock
) -> None:
    effects = visuals.Effects("amber")
    effects.event("track", 0.50, 0.50, 0.0)
    idle = render(effects)
    effects.event("charge", 0.50, 0.50, 1.0)
    charged = render(effects)
    assert charged != idle
    clock.now += 0.11
    assert render(effects) != charged
    effects.event("cast", 0.50, 0.50, 1.38)
    assert effects.charge == 0.0 and effects.charge_style is None
    clock.now += 0.20
    burst = render(effects)
    assert burst != charged and burst != idle
    assert [
        burst.pixelColor(x, y).alpha()
        for x, y in ((0, 0), (799, 0), (0, 499), (799, 499))
    ] == [0, 0, 0, 0]
    clock.now += 1.0
    assert render(effects) == idle
    assert not effects.bursts and not effects.trail


def test_opposite_motion_yields_opposite_streak_directions(
    qt: QApplication, clock: Clock
) -> None:
    clockwise = visuals.Effects("amber")
    counterclockwise = visuals.Effects("amber")
    clockwise.event("track", 0.39, 0.5, 0)
    counterclockwise.event("track", 0.61, 0.5, 0)
    clock.now += 0.04
    clockwise.event("cast", 0.50, 0.5, 1.35)
    counterclockwise.event("cast", 0.50, 0.5, 1.35)
    assert clockwise.bursts[0].direction == pytest.approx(0.0)
    assert counterclockwise.bursts[0].direction == pytest.approx(3.14159265)
    clock.now += 0.21
    assert render(clockwise) != render(counterclockwise)


def test_amber_ice_and_none_preserve_effect_overrides(
    qt: QApplication, clock: Clock
) -> None:
    amber, ice, mute = (visuals.Effects("none") for _ in range(3))
    amber.event("cast", 0.5, 0.5, 0.0, effect="amber")
    ice.event("cast", 0.5, 0.5, 0.0, effect="ice")
    mute.event("charge", 0.5, 0.5, 1.0, effect="none")
    mute.event("cast", 0.5, 0.5, 0.0, effect="none")
    mute.pulse(0.5, 0.5, "none")
    clock.now += 0.15
    warm, cool = (render(effects).pixelColor(400, 250) for effects in (amber, ice))
    assert warm.red() > warm.blue() and cool.blue() > cool.red()
    assert not mute.bursts and mute.charge == 0.0
    assert render(mute) == render(visuals.Effects("none"))


def test_effects_bound_trail_and_bursts_and_reset_on_pointer_teleport(
    qt: QApplication, clock: Clock
) -> None:
    effects = visuals.Effects("ice")
    for step in range(60):
        clock.now += 0.003
        effects.event("track", 0.1 + 0.01 * step, 0.5, 0.0)
        effects.event("cast", 0.1 + 0.01 * step, 0.5, 1.4)
    assert len(effects.bursts) == 4
    assert len(effects.trail) == 22
    effects.event("track", 0.01, 0.5, 0.0)
    assert len(effects.trail) == 1
    effects.clear()
    assert not effects.bursts and not effects.trail and effects.cursor is None


def test_cast_blooms_from_pointer_then_adds_bounded_secondary_shells(
    qt: QApplication, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    particles = Mock()
    monkeypatch.setattr(visuals, "paint_firework", particles)
    effects = visuals.Effects("ice")
    effects.event("cast", 0.41, 0.58, 1.35)
    clock.now += 0.14
    render(effects)
    particles.assert_called_once()
    assert particles.call_args.args[1] == QPointF(328, 290)
    assert particles.call_args.kwargs["palette"] == "ice"
    assert particles.call_args.kwargs["count"] == 50

    clock.now += 0.25
    particles.reset_mock()
    render(effects)
    assert [call.kwargs["count"] for call in particles.call_args_list] == [50, 19, 19]
    assert len({call.kwargs["seed"] for call in particles.call_args_list}) == 3
    assert all(0 <= call.args[3] <= 1 for call in particles.call_args_list)

    particles.reset_mock()
    effects.clear()
    effects.event("cast", 0.41, 0.58, 1.35, effect="none")
    render(effects)
    particles.assert_not_called()
