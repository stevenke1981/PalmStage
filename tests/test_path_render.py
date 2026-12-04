from __future__ import annotations

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QPainter

from palmstage.airdraw import AirDrawing
from palmstage.gestures import Hand
from palmstage.path_render import PathRenderer


@pytest.mark.parametrize("background", ["#1c222a", "#e8e4de"])
def test_path_core_halo_and_face_stay_distinct_on_both_backgrounds(
    background: str,
) -> None:
    drawing = AirDrawing()
    drawing.start()
    outline = (
        (0.25, 0.25),
        (0.35, 0.25),
        (0.45, 0.25),
        (0.55, 0.25),
        (0.55, 0.35),
        (0.55, 0.45),
        (0.45, 0.45),
        (0.35, 0.45),
        (0.25, 0.45),
        (0.25, 0.35),
        (0.25, 0.25),
    )
    for index, (x, y) in enumerate(outline):
        drawing.update((Hand(((x, y, 0.0),) * 21),), index / 30)
    drawing.stop()
    drawing.fill_faces = True

    surface = QImage(640, 480, QImage.Format.Format_RGB32)
    ground = QColor(background)
    surface.fill(ground)
    with QPainter(surface) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        PathRenderer().paint(painter, QRectF(surface.rect()), drawing)

    core = surface.pixelColor(256, 120)
    point = surface.pixelColor(224, 120)
    halo = surface.pixelColor(256, 118)
    inside = surface.pixelColor(256, 150)
    assert core != ground and core != halo
    assert halo != ground and surface.pixelColor(256, 114) == ground
    assert inside != ground and inside != core
    assert abs(inside.red() - ground.red()) <= 65
    assert point.red() > point.green() > point.blue() + 65
    assert core.red() > core.blue() > core.green() + 15
    assert inside.blue() > inside.green() > inside.red()


def test_comet_only_renders_an_active_stroke_and_respects_disabled_styles() -> None:
    drawing = AirDrawing()
    drawing.start()
    for index in range(12):
        drawing.update((Hand(((0.25 + index * 0.025, 0.4, 0),) * 21),), index / 30)
    assert len(drawing.active_tail) == 9
    canvas = QImage(640, 480, QImage.Format.Format_RGB32)
    ground = QColor("#161b23")
    renderer = PathRenderer()

    def painted_frame() -> QImage:
        canvas.fill(ground)
        with QPainter(canvas) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            renderer.paint(painter, QRectF(canvas.rect()), drawing)
        return canvas.copy()

    tip_x, tip_y = 336, 192
    active = painted_frame()
    assert active.pixelColor(tip_x + 8, tip_y) != ground
    drawing.show_lines = drawing.show_points = False
    assert painted_frame().pixelColor(tip_x, tip_y) == ground
    drawing.show_lines = drawing.show_points = True
    drawing.break_stroke()
    assert drawing.recording and not drawing.active_tail
    completed = painted_frame()
    assert completed.pixelColor(tip_x + 8, tip_y) == ground
    assert completed.pixelColor(tip_x, tip_y) != ground
