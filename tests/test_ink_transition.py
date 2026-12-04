from unittest.mock import patch

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QPainter

from palmstage.ink_transition import DURATION, InkAction, InkTransition


def render(transition: InkTransition, time: float) -> QImage:
    image = QImage(160, 120, QImage.Format.Format_RGB32)
    image.fill(QColor("#25394b"))
    with (
        patch("palmstage.ink_transition.monotonic", return_value=time),
        QPainter(image) as painter,
    ):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        transition.paint(painter, QRectF(image.rect()))
    return image


@pytest.mark.parametrize("kind", ["fill", "clear"])
def test_transition_animates_then_returns_to_unmodified_frame(kind: InkAction) -> None:
    transition = InkTransition()
    empty = render(transition, 0.0)
    stroke = [(0.25, 0.29), (0.82, 0.45), (0.38, 0.79)]
    with patch("palmstage.ink_transition.monotonic", return_value=0.0):
        transition.start(kind, [stroke])
    stroke.clear()
    first = render(transition, 0.22)
    assert first != empty
    assert render(transition, 0.42) != first
    assert render(transition, DURATION) == empty
    assert not transition.contours and not transition.shards


def test_single_point_clear_is_visible_and_memory_is_bounded() -> None:
    transition = InkTransition()
    empty = render(transition, 0.0)
    with patch("palmstage.ink_transition.monotonic", return_value=0.0):
        transition.start("clear", [[(0.2, 0.2)]])
    assert render(transition, 0.3) != empty
    transition.start("clear", [[(0.4, 0.6)] * 2048] * 128)
    assert len(transition.shards) <= 12 * 16
    transition.reset()
    assert render(transition, 0.3) == empty
