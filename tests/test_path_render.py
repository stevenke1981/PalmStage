from __future__ import annotations

from unittest.mock import Mock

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


def test_completed_cache_reuses_ink_and_invalidates_when_geometry_or_style_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drawing = AirDrawing()
    drawing.start()
    for index in range(9):
        drawing.update((Hand(((0.2 + index * 0.04, 0.25, 0),) * 21),), index / 30)
    drawing.stop()
    renderer = PathRenderer()
    paint_paths = Mock(wraps=renderer._cache_strokes)
    monkeypatch.setattr(renderer, "_cache_strokes", paint_paths)
    canvas = QImage(640, 480, QImage.Format.Format_RGB32)
    view = QRectF(canvas.rect())

    def paint(color: str) -> QImage:
        canvas.fill(QColor(color))
        with QPainter(canvas) as painter:
            renderer.paint(painter, view, drawing)
        return canvas.copy()

    assert paint("#223344").pixelColor(4, 4) == QColor("#223344")
    assert paint_paths.call_count == 1
    assert paint("#776655").pixelColor(4, 4) == QColor("#776655")
    assert paint_paths.call_count == 1

    drawing.show_lines = False
    dots = paint("#101010")
    assert paint_paths.call_count == 2
    assert dots.pixelColor(128, 120) != QColor("#101010")
    view.moveTop(30)
    moved = paint("#101010")
    assert paint_paths.call_count == 3
    assert moved.pixelColor(128, 120) == QColor("#101010")
    assert moved.pixelColor(128, 150) != QColor("#101010")

    drawing.clear()
    assert paint("#101010").pixelColor(128, 150) == QColor("#101010")
    assert paint_paths.call_count == 3


def test_gold_markers_stay_above_a_new_crossing_line_and_chunks_join() -> None:
    drawing = AirDrawing()
    drawing.start()
    for index in range(9):
        drawing.update((Hand(((0.3 + index * 0.05, 0.5, 0),) * 21),), index / 30)
    drawing.break_stroke()
    # A dense but offset series crosses the middle gold point without another
    # sample at that exact pixel, and continues far enough to commit a chunk.
    for index in range(51):
        drawing.update(
            (Hand(((0.5, 0.214 + index * 0.011, 0),) * 21),), (10 + index) / 30
        )
    image = QImage(640, 480, QImage.Format.Format_RGB32)
    ground = QColor("#182832")
    image.fill(ground)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        PathRenderer().paint(painter, QRectF(image.rect()), drawing)

    crossing = image.pixelColor(320, 240)
    assert crossing.red() > crossing.green() > crossing.blue() + 65
    # Adjacent pixels on both sides of the first block boundary stay colored.
    for y in range(258, 279):
        assert image.pixelColor(320, y) != ground
    # Starting a new stroke never links the previous end to its new start.
    assert image.pixelColor(385, 180) == ground
