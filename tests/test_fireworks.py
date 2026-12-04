"""Check fireworks through Qt's software raster backend."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen

from palmstage.fireworks import paint_firework


def render(
    age: float, palette: str = "festival", *, seed: int = 4, count: int = 36
) -> QImage:
    image = QImage(380, 310, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_firework(
            painter,
            QPointF(185, 135),
            118,
            age,
            palette=palette,
            seed=seed,
            count=count,
        )
    return image


def test_seeded_fireworks_are_stable_but_advance_with_age() -> None:
    early = render(0.24)
    assert early == render(0.24)
    assert early != render(0.24, seed=19)
    assert early != render(0.64)
    assert render(0.64) != render(1.0)


@pytest.mark.parametrize("age", [-1.0, 1.0, 1.1, float("nan"), float("inf")])
def test_expired_or_invalid_age_does_not_paint(age: float) -> None:
    image = render(age)
    clear = QImage(image.size(), image.format())
    clear.fill(Qt.GlobalColor.transparent)
    assert image == clear


def test_festival_preserves_gold_coral_and_cyan_in_single_shell() -> None:
    image = render(0.34, count=44)
    colors = [
        image.pixelColor(x, y)
        for x in range(35, 335)
        for y in range(20, 280)
        if image.pixelColor(x, y).alpha() > 135
    ]
    assert any(c.red() > 210 and c.green() > 160 and c.blue() < 140 for c in colors)
    assert any(c.red() > 190 and c.green() < 150 and c.blue() < 175 for c in colors)
    assert any(c.red() < 170 and c.green() > 198 and c.blue() > 210 for c in colors)
    assert image != render(0.34, palette="ice", count=44)
    assert image != render(0.34, palette="amber", count=44)
    # No full-canvas flash: corners are clear during the ignition and the main shell.
    for frame in (render(0.05), image, render(0.64)):
        assert all(
            frame.pixelColor(x, y).alpha() == 0
            for x, y in [(0, 0), (379, 0), (0, 309), (379, 309)]
        )


def test_shell_work_is_bounded_and_painter_state_is_restored() -> None:
    assert render(0.63, count=48) == render(0.63, count=20_000)
    image = QImage(380, 310, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        pen = QPen(QColor("#4477da"), 7)
        painter.setPen(pen)
        painter.setOpacity(0.35)
        paint_firework(painter, QPointF(185, 135), 118, 0.66, count=36)
        assert painter.pen() == pen
        assert painter.opacity() == pytest.approx(0.35)
