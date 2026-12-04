"""Draw projected index-finger strokes in the fitted camera image."""

from collections.abc import Sequence
from math import ceil, hypot

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QPolygonF,
    QRadialGradient,
)

from .airdraw import AirDrawing, Point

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
        self._key: tuple[AirDrawing, QRectF, float, int, bool, bool, bool] | None = None
        self._rect = QRectF()
        self._underlay = QImage()
        self._markers = QImage()
        self._chunk_end = 0

    def paint(self, painter: QPainter, rect: QRectF, drawing: AirDrawing) -> None:
        if not drawing.strokes or not (
            drawing.fill_faces or drawing.show_lines or drawing.show_points
        ):
            self._key = None
            self._underlay = QImage()
            self._markers = QImage()
            return

        tail = drawing.active_tail
        recent = drawing.strokes[-1] if tail else ()
        completed = drawing.strokes[:-1] if tail else drawing.strokes
        area = rect.toAlignedRect()
        if area.isEmpty():
            return
        scale = max(0.7, min(rect.width() / 640, 2))
        dpr = min(
            painter.device().devicePixelRatioF(),
            4096 / max(area.width(), area.height()),
        )
        key = (
            drawing,
            QRectF(rect),
            dpr,
            drawing.revision - len(recent),
            drawing.fill_faces,
            drawing.show_lines,
            drawing.show_points,
        )
        if key != self._key:
            self._key = key
            self._rect = QRectF(rect)
            self._underlay = QImage()
            self._markers = QImage()
            self._chunk_end = 0
            if completed:
                self._cache_strokes(
                    area, dpr, completed, drawing.filled_faces, scale, drawing
                )

        moving = bool(recent) and (drawing.show_lines or drawing.show_points)
        active = QPolygonF()
        if moving:
            active = self._commit_active(area, dpr, recent, scale, drawing)

        painter.save()
        try:
            painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
            if not self._underlay.isNull():
                painter.drawImage(area.topLeft(), self._underlay)
            if moving and drawing.show_lines:
                self._paint_paths(painter, (active,), (), scale)
            if not self._markers.isNull():
                painter.drawImage(area.topLeft(), self._markers)
            if moving and drawing.show_points:
                self._paint_markers(painter, (active,), scale, drawing.show_lines)
            if moving:
                self._comet(painter, self._project(tail), scale, drawing)
        finally:
            painter.restore()

    @staticmethod
    def _new_layer(area: QRect, dpr: float) -> QImage:
        image = QImage(
            ceil(area.width() * dpr),
            ceil(area.height() * dpr),
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        image.setDevicePixelRatio(dpr)
        image.fill(Qt.GlobalColor.transparent)
        return image

    @staticmethod
    def _position_layer(painter: QPainter, area: QRect) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(-area.x(), -area.y())

    def _cache_strokes(
        self,
        area: QRect,
        dpr: float,
        strokes: Sequence[Sequence[Point]],
        faces: Sequence[Sequence[Point]],
        scale: float,
        drawing: AirDrawing,
    ) -> None:
        projected = (
            [self._project(stroke) for stroke in strokes]
            if drawing.show_lines or drawing.show_points
            else []
        )
        filled = faces if drawing.fill_faces else ()
        # A separate marker layer keeps completed gold dots above newly drawn lines.
        if drawing.show_lines or filled:
            if self._underlay.isNull():
                self._underlay = self._new_layer(area, dpr)
            with QPainter(self._underlay) as layer:
                self._position_layer(layer, area)
                self._paint_paths(
                    layer, projected if drawing.show_lines else (), filled, scale
                )
        if drawing.show_points:
            if self._markers.isNull():
                self._markers = self._new_layer(area, dpr)
            with QPainter(self._markers) as layer:
                self._position_layer(layer, area)
                self._paint_markers(layer, projected, scale, drawing.show_lines)

    def _commit_active(
        self,
        area: QRect,
        dpr: float,
        recent: Sequence[Point],
        scale: float,
        drawing: AirDrawing,
    ) -> QPolygonF:
        chunk_size = 32
        # Keep several points live so joints near the tip stay continuous.
        commit_until = ((len(recent) - 3) // chunk_size) * chunk_size
        while self._chunk_end < commit_until:
            stop = self._chunk_end + chunk_size
            # Share the seam point to keep the line connected across chunks.
            segment = recent[max(0, self._chunk_end - 1) : stop]
            self._cache_strokes(area, dpr, (segment,), (), scale, drawing)
            self._chunk_end = stop
        return self._project(recent[max(0, self._chunk_end - 1) :])

    def _paint_paths(
        self,
        painter: QPainter,
        strokes: Sequence[QPolygonF],
        faces: Sequence[Sequence[Point]],
        scale: float,
    ) -> None:
        if faces:
            glow = QLinearGradient(self._rect.topLeft(), self._rect.bottomRight())
            glow.setColorAt(0, QColor(56, 163, 255, 69))
            glow.setColorAt(0.48, QColor(47, 135, 255, 84))
            glow.setColorAt(1, QColor(72, 103, 251, 76))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            for face in faces:
                painter.drawPolygon(self._project(face), Qt.FillRule.OddEvenFill)
        if strokes:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for color, width in PATH_STROKES:
                painter.setPen(
                    QPen(
                        color,
                        width * scale,
                        c=Qt.PenCapStyle.RoundCap,
                        j=Qt.PenJoinStyle.RoundJoin,
                    )
                )
                for stroke in strokes:
                    painter.drawPolyline(stroke)

    def _paint_markers(
        self,
        painter: QPainter,
        strokes: Sequence[QPolygonF],
        scale: float,
        spaced: bool,
    ) -> None:
        points = (
            [self._spaced_points(stroke, 8 * scale) for stroke in strokes]
            if spaced
            else strokes
        )
        for color, width in PATH_POINTS:
            painter.setPen(QPen(color, width * scale, c=Qt.PenCapStyle.RoundCap))
            for markers in points:
                painter.drawPoints(markers)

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
