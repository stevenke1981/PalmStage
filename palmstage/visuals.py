"""Shared visual vocabulary for the desktop overlay and camera-free stage."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from time import monotonic

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QRadialGradient,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

from .fireworks import paint_firework

PALETTES = {"amber": "#ffc373", "ice": "#85e4fd"}
ALIGN_CENTER = Qt.AlignmentFlag.AlignCenter


def color(value: str, alpha: int) -> QColor:
    result = QColor(value)
    result.setAlpha(max(0, min(255, alpha)))
    return result


@dataclass(frozen=True, slots=True)
class Pulse:
    started: float
    origin: QPointF
    style: str
    direction: float | None = None
    strength: float = 1.0

    @property
    def duration(self) -> float:
        return 0.90 if self.direction is not None else 0.56


TRAIL_LIFE = 0.30


def _radial(angle: float) -> QPointF:
    return QPointF(math.cos(angle), math.sin(angle))


def _ring(center: QPointF, radius: float) -> QRectF:
    return QRectF(center.x() - radius, center.y() - radius, 2 * radius, 2 * radius)


def _pen(hue: str, opacity: float, width: float) -> QPen:
    return QPen(color(hue, round(opacity)), width, c=Qt.PenCapStyle.RoundCap)


def _glow(
    painter: QPainter, center: QPointF, radius: float, hue: str, alpha: int
) -> None:
    glow = QRadialGradient(center, radius)
    glow.setColorAt(0, color(hue, alpha))
    glow.setColorAt(0.42, color(hue, alpha // 3))
    glow.setColorAt(1, color(hue, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(glow)
    painter.drawEllipse(center, radius, radius)


@dataclass
class Effects:
    style: str
    cursor: QPointF | None = None
    charge: float = 0.0
    charge_style: str | None = None
    mode: str = ""
    bursts: list[Pulse] = field(default_factory=list)
    trail: list[tuple[float, QPointF]] = field(default_factory=list)

    def clear(self) -> None:
        self.cursor = None
        self.charge = 0.0
        self.charge_style = None
        self.mode = ""
        self.bursts.clear()
        self.trail.clear()

    def pulse(self, x: float, y: float, style: str | None) -> None:
        self._add_pulse(x, y, style)

    def _add_pulse(
        self,
        x: float,
        y: float,
        style: str | None,
        *,
        direction: float | None = None,
        strength: float = 1.0,
    ) -> None:
        palette = style if style is not None else self.style
        if palette not in PALETTES or not (math.isfinite(x) and math.isfinite(y)):
            return
        self.bursts.append(
            Pulse(monotonic(), QPointF(x, y), palette, direction, strength)
        )
        self.bursts[:] = self.bursts[-4:]

    def _cast_direction(self, origin: QPointF) -> float:
        now = monotonic()
        recent = [point for started, point in self.trail if now - started < 0.23]
        for point in recent:
            movement = origin - point
            if movement.manhattanLength() >= 0.032:
                return math.atan2(movement.y(), movement.x())
        return -0.24

    def event(
        self, kind: str, x: float, y: float, value: float, *, effect: str | None = None
    ) -> None:
        if not (math.isfinite(x) and math.isfinite(y)):
            return
        if kind in {
            "track",
            "charge",
            "cast",
            "drag_start",
            "drag_move",
            "resize_start",
            "resize_move",
        }:
            self.cursor = QPointF(x, y)
        if kind == "track":
            self._track(QPointF(x, y), monotonic())
        if kind == "charge":
            self.charge = min(1.0, max(0.0, value)) if effect != "none" else 0.0
            self.charge_style = effect if self.charge else None
        elif kind == "cast":
            self.charge = 0.0
            self.charge_style = None
            strength = 1.05 if value <= 0 else min(1.33, max(0.88, value / 1.35))
            self._add_pulse(
                x,
                y,
                effect,
                direction=self._cast_direction(QPointF(x, y)),
                strength=strength,
            )
        elif kind.endswith("_start"):
            self.mode = kind.removesuffix("_start")
        elif kind.endswith("_end"):
            self.mode = ""

    def _track(self, point: QPointF, now: float) -> None:
        if self.trail:
            started, previous = self.trail[-1]
            distance = (point - previous).manhattanLength()
            if now - started > 0.18 or distance > 0.34:
                self.trail.clear()
            elif distance <= 0.008:
                return
        self.trail.append((now, point))
        self.trail[:] = self.trail[-22:]

    def paint(self, painter: QPainter, rect: QRectF, scale: float) -> None:
        now = monotonic()
        hue = PALETTES.get(self.style)
        self.trail[:] = [(t, point) for t, point in self.trail if now - t < TRAIL_LIFE]
        self.bursts[:] = [
            burst for burst in self.bursts if now - burst.started < burst.duration
        ]
        if hue is not None and self.trail:
            self._paint_trail(painter, rect, scale, hue, now)
        for burst in self.bursts:
            self._paint_pulse(
                painter, self._screen_point(rect, burst.origin), scale, burst, now
            )
        cursor_hue = (
            PALETTES.get(self.charge_style)
            if self.charge and self.charge_style is not None
            else hue
        )
        if self.cursor is not None and cursor_hue is not None:
            self._paint_cursor(
                painter, self._screen_point(rect, self.cursor), scale, cursor_hue, now
            )

    def _paint_trail(
        self, painter: QPainter, rect: QRectF, scale: float, hue: str, now: float
    ) -> None:
        previous = self._screen_point(rect, self.trail[0][1])
        for started, point in self.trail[1:]:
            current = self._screen_point(rect, point)
            tail = (1 - (now - started) / TRAIL_LIFE) ** 2
            painter.setPen(_pen(hue, tail * 76, (2 + 6 * tail) * scale))
            painter.drawLine(previous, current)
            painter.setPen(_pen(hue, tail * 168, (0.7 + 1.8 * tail) * scale))
            painter.drawLine(previous, current)
            previous = current

    @staticmethod
    def _paint_pulse(
        painter: QPainter, center: QPointF, scale: float, burst: Pulse, now: float
    ) -> None:
        hue = PALETTES[burst.style]
        highlight = "#fff4dc" if burst.style == "amber" else "#e9fdff"
        elapsed = max(0.0, (now - burst.started) / burst.duration)
        fade = (1 - elapsed) ** 1.7
        reach = 220.0 * burst.strength if burst.direction is not None else 87.0
        radius = (15 + (1 - (1 - elapsed) ** 2.7) * reach) * scale
        if burst.direction is not None and elapsed < 0.46:
            _glow(
                painter,
                center,
                (65 + 75 * elapsed) * scale,
                hue,
                round(78 * (1 - elapsed / 0.46)),
            )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for factor, opacity, width in (
            (1.0, 230.0, 2.8),
            (0.74, 152.0, 2.0),
            (0.44, 95.0, 1.2),
        ):
            wave = radius * factor
            painter.setPen(_pen(hue, opacity * fade * 0.20, (width + 7) * scale))
            painter.drawEllipse(center, wave, wave)
            painter.setPen(
                _pen(hue if factor != 1 else highlight, opacity * fade, width * scale)
            )
            painter.drawEllipse(center, wave, wave)
        if burst.direction is None:
            return
        Effects._paint_fireworks(painter, center, reach * scale, elapsed, burst)
        Effects._paint_ejection(
            painter, center, radius, scale, burst.direction, hue, highlight, fade
        )

    @staticmethod
    def _paint_fireworks(
        painter: QPainter, center: QPointF, reach: float, elapsed: float, burst: Pulse
    ) -> None:
        assert burst.direction is not None
        seed = round((burst.origin.x() * 37 + burst.origin.y() * 17) * 100)
        paint_firework(
            painter, center, reach, elapsed, seed=seed, palette=burst.style, count=50
        )
        thrust = _radial(burst.direction)
        tangent = QPointF(-thrust.y(), thrust.x())
        for index, side in enumerate((-1, 1)):
            delay = 0.21 + 0.10 * index
            if elapsed < delay:
                continue
            offset = thrust * (reach * (0.51 + index * 0.17)) + tangent * (
                reach * 0.38 * side
            )
            paint_firework(
                painter,
                center + offset,
                reach * 0.49,
                (elapsed - delay) / (1 - delay),
                seed=seed + 415 + index * 37,
                palette=burst.style,
                count=19,
            )

    @staticmethod
    def _paint_ejection(
        painter: QPainter,
        center: QPointF,
        radius: float,
        scale: float,
        direction: float,
        hue: str,
        highlight: str,
        fade: float,
    ) -> None:
        thrust = _radial(direction)
        tangent = QPointF(-thrust.y(), thrust.x())
        for index in range(-2, 3):
            head = center + thrust * radius * (0.91 - 0.12 * abs(index))
            head += tangent * radius * (0.10 * index)
            tail = center + (head - center) * (0.28 + 0.06 * (index % 3))
            painter.setPen(_pen(hue, fade * 89, (4.7 - abs(index)) * scale))
            painter.drawLine(tail, head)
            painter.setPen(
                _pen(highlight, fade * 198, (2.3 - 0.35 * abs(index)) * scale)
            )
            painter.drawLine(tail, head)

    def _paint_cursor(
        self, painter: QPainter, center: QPointF, scale: float, hue: str, now: float
    ) -> None:
        radius = (14 + self.charge * 40) * scale
        _glow(painter, center, radius * 1.75, hue, round(24 + self.charge * 99))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(_pen(hue, 203, 1.35 * scale))
        painter.drawEllipse(center, radius, radius)
        if self.charge or self.mode:
            arc_radius = radius + 8 * scale
            painter.setPen(_pen(hue, 240, 2.8 * scale))
            painter.drawArc(
                _ring(center, arc_radius),
                90 * 16,
                -round((self.charge or 0.75) * 360 * 16),
            )
        if self.charge:
            self._paint_charge(painter, center, radius, hue, scale, now)
        painter.setBrush(color(hue, 238))
        painter.setPen(Qt.PenStyle.NoPen)
        core = (2.4 + 2.6 * self.charge) * scale
        painter.drawEllipse(center, core, core)

    def _paint_charge(
        self,
        painter: QPainter,
        center: QPointF,
        radius: float,
        hue: str,
        scale: float,
        now: float,
    ) -> None:
        highlight = "#fff4dc" if hue == PALETTES["amber"] else "#e9fdff"
        phase = now % math.tau
        orbit = _ring(center, radius + 17 * scale)
        opacity = self.charge * 209
        for index in range(3):
            start = round((120 * index + math.degrees(phase)) % 360 * 16)
            painter.setPen(_pen(hue, opacity * 0.35, 7.0 * scale))
            painter.drawArc(orbit, start, 61 * 16)
            painter.setPen(_pen(highlight, opacity, 1.9 * scale))
            painter.drawArc(orbit, start, (36 + index * 9) * 16)
        for index in range(12):
            ray = _radial(index * 2.39996 - phase)
            travel = (now * (0.75 + 0.14 * (index % 3)) + index / 12) % 1
            distance = radius * (1.82 - travel * 1.36)
            head = center + ray * distance
            tail = center + ray * (distance + (9 + 8 * (index % 2)) * scale)
            painter.setPen(
                _pen(hue, opacity * (0.25 + travel * 0.62), (1.15 + travel) * scale)
            )
            painter.drawLine(head, tail)
        painter.setPen(_pen(highlight, opacity, 1.8 * scale))
        painter.drawEllipse(center, radius * 0.24, radius * 0.24)

    @staticmethod
    def _screen_point(rect: QRectF, point: QPointF) -> QPointF:
        return QPointF(
            rect.x() + point.x() * rect.width(), rect.y() + point.y() * rect.height()
        )


class Overlay(QWidget):
    def __init__(self, effects: Effects) -> None:
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        super().__init__(None, flags)
        self.effects = effects
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.effects.paint(painter, QRectF(self.rect()), 1.0)


class Stage(QWidget):
    moved = Signal(float, float)
    interaction = Signal(str, float, float, float)
    space_pressed = Signal()
    space_released = Signal()

    def __init__(self, effects: Effects) -> None:
        super().__init__()
        self.effects = effects
        self.enabled = False
        self.virtual = QRectF(0.28, 0.32, 0.44, 0.44)
        self.minimized = False
        self.drag_offset: QPointF | None = None
        self.setMinimumSize(290, 240)
        self.setMouseTracking(True)
        self.setAccessibleName("安全示範舞台，可拖曳虛擬視窗或使用滾輪縮放")

    def set_demo(self, enabled: bool) -> None:
        self.enabled = enabled
        self.drag_offset = None
        self.setCursor(
            Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.ArrowCursor
        )
        self.update()

    def reset(self) -> None:
        self.virtual = QRectF(0.28, 0.32, 0.44, 0.44)
        self.minimized = False
        self.update()

    def command(self, kind: str) -> None:
        if kind == "minimize":
            self.minimized = True
        elif kind == "snap_left":
            self.virtual = QRectF(0.04, 0.19, 0.44, 0.62)
            self.minimized = False
        elif kind == "snap_right":
            self.virtual = QRectF(0.52, 0.19, 0.44, 0.62)
            self.minimized = False
        elif kind == "restore":
            self.reset()
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        hue = PALETTES.get(self.effects.style, PALETTES["amber"])
        painter.setPen(QPen(QColor("#41392f")))
        painter.setBrush(QColor("#161310"))
        painter.drawRoundedRect(rect, 12, 12)
        painter.setPen(QPen(QColor("#30271f"), 1))
        for x in range(17, self.width() - 8, 22):
            for y in range(17, self.height() - 8, 22):
                painter.drawPoint(x, y)
        center = QPointF(
            rect.center().x(), rect.center().y() + (0 if self.enabled else -26)
        )
        radius = min(rect.width(), rect.height()) * 0.235
        painter.setPen(QPen(color(hue, 50), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(center, radius * 1.35, radius * 1.35)
        painter.drawEllipse(center, radius, radius)
        painter.drawLine(
            center + QPointF(-radius * 1.7, 0), center + QPointF(radius * 1.7, 0)
        )
        painter.drawLine(
            center + QPointF(0, -radius * 1.7), center + QPointF(0, radius * 1.7)
        )
        if self.enabled:
            if self.minimized:
                painter.setFont(QFont("Microsoft JhengHei UI", 11))
                painter.setPen(QColor("#dfc6a8"))
                painter.drawText(
                    QRectF(8, 8, rect.width() - 16, rect.height() - 16),
                    ALIGN_CENTER,
                    "視窗已縮小",
                )
            else:
                self._paint_virtual(painter)
            self.effects.paint(painter, rect, 0.76)
            return

        glow = QRadialGradient(center, radius * 1.4)
        glow.setColorAt(0, color(hue, 78))
        glow.setColorAt(1, color(hue, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(center, radius * 1.4, radius * 1.4)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(color(hue, 235), 2))
        arc = QRectF(center.x() - radius, center.y() - radius, 2 * radius, 2 * radius)
        painter.drawArc(arc, 17 * 16, 116 * 16)
        painter.drawArc(arc, 191 * 16, 118 * 16)
        painter.setPen(QPen(color(hue, 126), 1))
        for degree in range(0, 360, 15):
            vector = QPointF(
                math.cos(math.radians(degree)), math.sin(math.radians(degree))
            )
            painter.drawLine(
                center + vector * (radius + 8),
                center + vector * (radius + 13 + (degree % 45 == 0) * 4),
            )
        painter.setBrush(QColor(hue))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(center, 3, 3)
        painter.setFont(QFont("Microsoft JhengHei UI", 12, QFont.Weight.DemiBold))
        painter.setPen(QColor("#f6e6d5"))
        painter.drawText(
            QRectF(8, center.y() + radius + 24, rect.width() - 16, 23),
            ALIGN_CENTER,
            "手勢舞台待機中",
        )
        painter.setFont(QFont("Microsoft JhengHei UI", 9))
        painter.setPen(QColor("#c8b5a3"))
        painter.drawText(
            QRectF(8, center.y() + radius + 49, rect.width() - 16, 19),
            ALIGN_CENTER,
            "開啟相機或先試用示範",
        )

    def _paint_virtual(self, painter: QPainter) -> None:
        rect = QRectF(
            self.virtual.x() * self.width(),
            self.virtual.y() * self.height(),
            self.virtual.width() * self.width(),
            self.virtual.height() * self.height(),
        )
        painter.setPen(QPen(QColor("#ae8152"), 1.2))
        painter.setBrush(QColor("#30271e"))
        painter.drawRoundedRect(rect, 8, 8)
        painter.drawLine(
            rect.topLeft() + QPointF(0, 26), rect.topRight() + QPointF(0, 26)
        )
        painter.setBrush(QColor("#f8bf76"))
        painter.setPen(Qt.PenStyle.NoPen)
        for x in (11, 21, 31):
            painter.drawEllipse(rect.topLeft() + QPointF(x, 13), 2, 2)
        painter.setPen(QColor("#f1dcc4"))
        painter.setFont(QFont("Microsoft JhengHei UI", 10, QFont.Weight.DemiBold))
        painter.drawText(rect.adjusted(6, 27, -6, -2), ALIGN_CENTER, "示範視窗")

    def _position(self, point: QPointF) -> QPointF:
        return QPointF(point.x() / self.width(), point.y() / self.height())

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self.enabled and event.key() == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self.space_pressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if self.enabled and event.key() == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self.space_released.emit()
            event.accept()
            return
        super().keyReleaseEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        point = self._position(event.position())
        if (
            self.enabled
            and not self.minimized
            and self.virtual.contains(point)
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self.drag_offset = point - self.virtual.topLeft()
            self.interaction.emit("drag_start", point.x(), point.y(), 0.0)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self.enabled:
            return
        point = self._position(event.position())
        self.moved.emit(point.x(), point.y())
        if self.drag_offset is not None:
            origin = point - self.drag_offset
            self.virtual.moveTo(
                max(0.01, min(origin.x(), 0.99 - self.virtual.width())),
                max(0.01, min(origin.y(), 0.99 - self.virtual.height())),
            )
            self.interaction.emit("drag_move", point.x(), point.y(), 0.0)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self.drag_offset is not None and event.button() == Qt.MouseButton.LeftButton:
            self.drag_offset = None
            point = self._position(event.position())
            self.interaction.emit("drag_end", point.x(), point.y(), 0.0)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self.enabled or self.minimized:
            event.ignore()
            return
        center = self.virtual.center()
        width = min(
            0.83, max(0.28, self.virtual.width() + event.angleDelta().y() / 2400)
        )
        height = min(0.76, max(0.31, width))
        self.virtual = QRectF(
            max(0.01, min(center.x() - width / 2, 0.99 - width)),
            max(0.01, min(center.y() - height / 2, 0.99 - height)),
            width,
            height,
        )
        point = self._position(event.position())
        self.interaction.emit("resize_move", point.x(), point.y(), width)
        event.accept()
