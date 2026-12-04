"""Draw projected index-finger strokes in the fitted camera image."""

from collections.abc import Sequence
from math import hypot

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPen,
    QPolygonF,
    QRadialGradient,
)

from .airdraw import AirDrawing

PATH_STROKES = (
    (QColor(253, 46, 166, 39), 9.0),
    (QColor(255, 56, 176, 105), 5.0),
    (QColor(163, 29, 106, 183), 2.9),
    (QColor(255, 195, 228, 243), 1.35),
)
PATH_POINTS = (
    (QColor(255, 185, 45, 105), 5.6),
    (QColor(107, 61, 12, 218), 4.0),
    (QColor(255, 218, 76, 255), 2.7),
)


class PathRenderer:
    def __init__(self) -> None:
        self._revision = -1
        self._rect = QRectF()
        self._strokes: list[QPolygonF] = []
        self._faces: list[QPolygonF] = []
        self._markers: list[QPolygonF] = []

    def paint(self, painter: QPainter, rect: QRectF, drawing: AirDrawing) -> None:
        scale = max(0.7, min(rect.width() / 640, 2))
        if self._revision != drawing.revision or rect != self._rect:
            self._rect = QRectF(rect)
            self._revision = drawing.revision
            self._strokes = [self._project(stroke) for stroke in drawing.strokes]
            self._markers = [
                self._spaced_points(stroke, 8 * scale) for stroke in self._strokes
            ]
            self._faces = [self._project(face) for face in drawing.filled_faces]
        if not self._strokes:
            return
        painter.save()
        try:
            painter.setPen(Qt.PenStyle.NoPen)
            if drawing.fill_faces:
                glow = QLinearGradient(rect.topLeft(), rect.bottomRight())
                glow.setColorAt(0, QColor(56, 163, 255, 69))
                glow.setColorAt(0.48, QColor(47, 135, 255, 84))
                glow.setColorAt(1, QColor(72, 103, 251, 76))
                painter.setBrush(glow)
                for face in self._faces:
                    painter.drawPolygon(face, Qt.FillRule.OddEvenFill)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if drawing.show_lines:
                for color, width in PATH_STROKES:
                    painter.setPen(
                        QPen(
                            color,
                            width * scale,
                            c=Qt.PenCapStyle.RoundCap,
                            j=Qt.PenJoinStyle.RoundJoin,
                        )
                    )
                    for stroke in self._strokes:
                        painter.drawPolyline(stroke)
            if drawing.show_points:
                for color, width in PATH_POINTS:
                    painter.setPen(
                        QPen(color, width * scale, c=Qt.PenCapStyle.RoundCap)
                    )
                    for points in (
                        self._markers if drawing.show_lines else self._strokes
                    ):
                        painter.drawPoints(points)
            if drawing.show_lines or drawing.show_points:
                active_tail = drawing.active_tail
                if active_tail:
                    self._comet(painter, self._project(active_tail), scale, drawing)
        finally:
            painter.restore()

    @staticmethod
    def _spaced_points(stroke: QPolygonF, spacing: float) -> QPolygonF:
        # Leave a visible length of pink line between gold markers at low speeds.
        markers = QPolygonF()
        for index in range(stroke.size()):
            point = stroke.at(index)
            if markers.isEmpty() or index == stroke.size() - 1:
                markers.append(point)
            else:
                delta = point - markers.last()
                if delta.x() ** 2 + delta.y() ** 2 >= spacing * spacing:
                    markers.append(point)
        return markers

    @staticmethod
    def _comet(
        painter: QPainter, tail: QPolygonF, scale: float, drawing: AirDrawing
    ) -> None:
        tip = tail.at(tail.count() - 1)
        if drawing.show_lines:
            for step in range(1, tail.count()):
                factor = step / (tail.count() - 1)
                painter.setPen(
                    QPen(
                        QColor(255, 73, 176, round(93 * factor)),
                        (3.0 + 4.0 * factor) * scale,
                        c=Qt.PenCapStyle.RoundCap,
                    )
                )
                painter.drawLine(tail.at(step - 1), tail.at(step))

        halo = QRadialGradient(tip, 21 * scale)
        halo_rgb = (255, 63, 176) if drawing.show_lines else (255, 196, 54)
        for stop, alpha in ((0, 188), (0.25, 102), (0.64, 32), (1, 0)):
            halo.setColorAt(stop, QColor(*halo_rgb, alpha))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(tip, 21 * scale, 21 * scale)
        painter.setBrush(QColor("#ffdb51" if drawing.show_points else "#fff1f9"))
        painter.drawEllipse(tip, 2.7 * scale, 2.7 * scale)

        if drawing.show_points and tail.count() >= 2:
            delta = tip - tail.at(tail.count() - 2)
            length = hypot(delta.x(), delta.y())
            if length > 0:
                forward = QPointF(delta.x() / length, delta.y() / length)
                normal = QPointF(-forward.y(), forward.x())
                for index, side in enumerate((-1, 1, -1, 1, -1, 1)):
                    spark = (
                        tip
                        - forward * ((5 + index * 3.5) * scale)
                        + normal * (side * (4 + index * 0.8) * scale)
                    )
                    painter.setPen(
                        QPen(
                            QColor(255, 211, 88, 220 - index * 24),
                            1.25 * scale,
                            c=Qt.PenCapStyle.RoundCap,
                        )
                    )
                    painter.drawLine(
                        spark, spark - forward * ((3 + index * 0.35) * scale)
                    )

    def _project(self, stroke: Sequence[tuple[float, float]]) -> QPolygonF:
        return QPolygonF(
            [
                QPointF(
                    self._rect.left() + x * self._rect.width(),
                    self._rect.top() + y * self._rect.height(),
                )
                for x, y in stroke
            ]
        )
