"""Short, canvas-local animations when ink is filled or erased."""

from collections.abc import Sequence
from math import cos, hypot, pi, sin
from time import monotonic
from typing import Literal

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen, QPolygonF

from .airdraw import Point
from .fireworks import paint_firework

InkAction = Literal["fill", "clear"]
DURATION = 0.72


class InkTransition:
    def __init__(self) -> None:
        self.kind: InkAction = "fill"
        self.started = 0.0
        self.contours: list[QPolygonF] = []
        self.shards: list[tuple[QPointF, QPointF]] = []
        self._bounds = QRectF()
        self._launch_point = QPointF()

    def reset(self) -> None:
        self.contours.clear()
        self.shards.clear()
        self._bounds = QRectF()

    def start(self, kind: InkAction, strokes: Sequence[Sequence[Point]]) -> None:
        self.reset()
        self.kind = kind
        self.started = monotonic()
        # Sample the most recent shapes. Transitions never copy a full drawing.
        for stroke in strokes[-12:]:
            count = min(64, len(stroke))
            if not count:
                continue
            points = [
                stroke[i * (len(stroke) - 1) // max(1, count - 1)] for i in range(count)
            ]
            shape = QPolygonF([QPointF(x * 640, y * 480) for x, y in points])
            self._bounds = self._bounds.united(
                shape.boundingRect().adjusted(-1, -1, 1, 1)
            )
            if kind == "fill":
                self.contours.append(shape)
                # Launch from the stroke near its top edge, independent of where
                # the user started drawing or the direction they traced it.
                box = shape.boundingRect()
                target = QPointF(box.center().x(), box.top())
                self._launch_point = min(
                    (shape.at(i) for i in range(shape.size())),
                    key=lambda point: (point - target).manhattanLength(),
                )
            else:
                self._scatter(shape)

    def _scatter(self, shape: QPolygonF) -> None:
        center = shape.boundingRect().center()
        count = min(16, shape.size())
        for i in range(count):
            origin = shape.at(i * shape.size() // count)
            index = len(self.shards)
            angle = index * 2.39996
            radial = origin - center
            radial *= 1.0 / max(1.0, hypot(radial.x(), radial.y()))
            velocity = radial * (31 + 6 * (index % 5))
            velocity += QPointF(cos(angle) * 20, sin(angle) * 19 - 22)
            self.shards.append((origin, velocity))

    def paint(self, painter: QPainter, rect: QRectF) -> None:
        if not (self.contours or self.shards):
            return
        t = max(0.0, (monotonic() - self.started) / DURATION)
        if t >= 1:
            self.reset()
            return
        painter.save()
        try:
            painter.translate(rect.topLeft())
            painter.scale(rect.width() / 640, rect.height() / 480)
            if self.kind == "fill":
                self._paint_sweep(painter, t)
            else:
                self._paint_shards(painter, t)
            radius = min(
                112.0,
                max(44.0, 0.31 * max(self._bounds.width(), self._bounds.height())),
            )
            if self.kind == "fill":
                # An outline launch leaves the translucent interior easy to see.
                paint_firework(
                    painter, self._launch_point, radius * 0.85, t, seed=13, count=28
                )
            else:
                paint_firework(
                    painter, self._bounds.center(), radius, t, seed=31, count=38
                )
        finally:
            painter.restore()

    def _paint_sweep(self, painter: QPainter, t: float) -> None:
        for shape in self.contours:
            bounds = shape.boundingRect()
            diagonal = bounds.bottomRight() - bounds.topLeft()
            head = bounds.topLeft() + diagonal * (-0.28 + 1.56 * t)
            spread = diagonal * 0.25
            gradient = QLinearGradient(head - spread, head + spread)
            for stop, color in (
                (0.0, QColor(48, 99, 255, 0)),
                (0.32, QColor(89, 160, 255, 91)),
                (0.5, QColor(212, 248, 255, 190)),
                (0.62, QColor(82, 196, 255, 124)),
                (1.0, QColor(46, 106, 255, 0)),
            ):
                gradient.setColorAt(stop, color)
            painter.setBrush(gradient)
            painter.setPen(QPen(QColor(255, 201, 255, round(125 * (1 - t))), 1.8))
            painter.drawPolygon(shape, Qt.FillRule.OddEvenFill)

    def _paint_shards(self, painter: QPainter, t: float) -> None:
        travel = 1 - (1 - t) ** 2
        # A broken ring gives even a single erased dot a readable release.
        radius = (0.18 + travel) * max(
            23.0, min(145.0, self._bounds.width() * 0.45 + self._bounds.height() * 0.15)
        )
        center = self._bounds.center()
        ring = QRectF(center.x() - radius, center.y() - radius, 2 * radius, 2 * radius)
        opacity = round(168 * (1 - t) * min(1, t * 12))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for width, alpha in ((5.0, opacity // 4), (1.3, opacity)):
            painter.setPen(
                QPen(QColor(148, 208, 255, alpha), width, c=Qt.PenCapStyle.RoundCap)
            )
            for arc in range(4):
                painter.drawArc(
                    ring,
                    round((arc * 90 + 35 * travel) * 16),
                    round((48 - 29 * t) * 16),
                )
        paths: tuple[list[QLineF], list[QLineF]] = ([], [])
        flares: list[QLineF] = []
        for i, (origin, velocity) in enumerate(self.shards):
            position = origin + velocity * travel + QPointF(0, 20 * t * t)
            paths[i % 2].append(
                QLineF(position - velocity * (0.18 * (1 - t)), position)
            )
            if i % 3 == 0:
                radius = (1 - t) * (2 + 2.5 * sin(pi * t))
                flares.extend(
                    (
                        QLineF(
                            position - QPointF(radius, 0), position + QPointF(radius, 0)
                        ),
                        QLineF(
                            position - QPointF(0, radius), position + QPointF(0, radius)
                        ),
                    )
                )
        for lines, rgb in zip(paths, ((255, 119, 214), (151, 190, 255)), strict=True):
            for width, alpha in ((6.0, 58), (1.6, 233)):
                painter.setPen(
                    QPen(
                        QColor(*rgb, round(alpha * (1 - t))),
                        width,
                        c=Qt.PenCapStyle.RoundCap,
                    )
                )
                painter.drawLines(lines)
        painter.setPen(QPen(QColor(255, 238, 252, round(222 * (1 - t))), 1.2))
        painter.drawLines(flares)
