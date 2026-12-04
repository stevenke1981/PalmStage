"""Deterministic pyrotechnic particles shared by cast and ink effects."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from math import cos, isfinite, sin, tau
from random import Random

from PySide6.QtCore import QLineF, QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPen

_PALETTES = {
    "festival": ("#ffc258", "#ff647b", "#66e9fe", "#cfa4ff", "#fff0c2"),
    "amber": ("#ffbd51", "#ff6953", "#ffe085", "#fb8e63", "#fff0bc"),
    "ice": ("#6ee6ff", "#8bf5cc", "#b0a5ff", "#70b7ff", "#e1fcff"),
}
_MAX_STARS = 48
_GLITTER_RAYS = tuple(QPointF(cos(i * tau / 5), sin(i * tau / 5)) for i in range(5))


@dataclass(frozen=True, slots=True)
class _Star:
    vx: float
    vy: float
    life: float
    tail: float
    hue_index: int
    split_at: float
    phase: float

    def point(self, center: QPointF, radius: float, age: float) -> QPointF:
        outward = (1 - (1 - age) ** 2.25) * radius
        drop = 0.34 * radius * age * age
        return center + QPointF(self.vx * outward, self.vy * outward + drop)


@lru_cache(maxsize=32)
def _shell(seed: int, count: int) -> tuple[_Star, ...]:
    random = Random(seed)
    rotation = random.uniform(0, tau)
    stars: list[_Star] = []
    for index in range(count):
        angle = rotation + tau * (index + random.uniform(-0.46, 0.46)) / count
        speed = random.uniform(0.63, 1.04)
        stars.append(
            _Star(
                cos(angle) * speed,
                sin(angle) * speed * random.uniform(0.88, 1.12),
                random.uniform(0.72, 1.02),
                random.uniform(0.10, 0.24),
                random.randrange(5),
                random.uniform(0.46, 0.63),
                random.uniform(0, tau),
            )
        )
    return tuple(stars)


def _ink(hex_color: str, alpha: float) -> QColor:
    color = QColor(hex_color)
    color.setAlpha(round(max(0.0, min(255.0, alpha))))
    return color


def _stroke(color: QColor, width: float) -> QPen:
    return QPen(color, width, c=Qt.PenCapStyle.RoundCap)


def _breaks(
    sparks: list[QLineF],
    tips: list[tuple[QPointF, float]],
    star: _Star,
    center: QPointF,
    radius: float,
    progress: float,
    scale: float,
) -> None:
    duration = progress - star.split_at
    if not 0 < duration < 0.34:
        return
    origin = star.point(center, radius, star.split_at)
    distance = radius * (0.026 + 0.56 * duration)
    flicker = 0.52 + 0.48 * sin(star.phase + duration * 29.0)
    for index, ray in enumerate(_GLITTER_RAYS):
        velocity = distance * (0.55 + (index % 3) * 0.17)
        end = (
            origin
            + ray * velocity
            + QPointF(
                duration * star.vx * radius * 0.12, radius * 0.74 * duration * duration
            )
        )
        sparks.append(QLineF(end - ray * (2 + 5 * flicker) * scale, end))
        if flicker > 0.3 or index % 2 == 0:
            tips.append((end, (0.65 + flicker * 0.45) * scale))


def paint_firework(
    painter: QPainter,
    center: QPointF,
    radius: float,
    progress: float,
    *,
    seed: int = 0,
    palette: str = "festival",
    count: int = 36,
) -> None:
    """Render one expanding, gravity-curved shell in painter coordinates."""
    if not (
        isfinite(progress)
        and 0 <= progress < 1
        and isfinite(radius)
        and radius > 0
        and isfinite(center.x())
        and isfinite(center.y())
        and count > 0
    ):
        return
    radius = min(640.0, radius)
    stars = _shell(seed, min(count, _MAX_STARS))
    hues = _PALETTES.get(palette, _PALETTES["festival"])
    scale = min(1.65, max(0.6, radius / 135))
    width = scale * (1.44 - 0.60 * progress)
    fade = min(1.0, (1 - progress) * 1.9)
    tails: list[list[QLineF]] = [[] for _ in hues]
    cores: list[list[tuple[QPointF, float]]] = [[] for _ in hues]
    hot_tips: list[tuple[QPointF, float]] = []
    embers: list[tuple[QPointF, float]] = []
    fragments: list[QLineF] = []
    glitter: list[tuple[QPointF, float]] = []

    for index, star in enumerate(stars):
        if progress < star.life:
            head = star.point(center, radius, progress)
            start = max(0.0, progress - star.tail)
            tail = star.point(center, radius, start)
            mid = star.point(center, radius, (progress + start) / 2)
            # Two short segments track the curve without filling a large combined Qt path.
            if progress > 0.0:
                tails[star.hue_index].extend((QLineF(tail, mid), QLineF(mid, head)))
            core_radius = (
                scale * (1.04 + index % 3 * 0.25) * min(1, (star.life - progress) * 8)
            )
            cores[star.hue_index].append((head, core_radius))
            if index % 3 == 0 and progress < 0.59:
                hot_tips.append((head, core_radius * 0.48))
            if index % 2 == 0 and progress > 0.28:
                # Slower sparks fall out of the hot trail between the shell and its rim.
                for lag in (0.22, 0.31):
                    ember_age = progress - lag
                    if ember_age <= 0:
                        continue
                    ember = star.point(center, radius, ember_age)
                    ember += QPointF(-star.vy, star.vx) * (
                        scale * sin(star.phase) * lag * 18
                    )
                    size = (1.03 - lag) * scale
                    embers.append((ember, size))

        if index % 3 == 0:
            _breaks(fragments, glitter, star, center, radius, progress, scale)

    painter.save()
    try:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # The dark under-stroke holds contrast against white paper and pale windows.
        antialias = bool(painter.renderHints() & QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setPen(_stroke(_ink("#201321", fade * 101), width + 1.25 * scale))
        for lines in tails:
            if lines:
                painter.drawLines(lines)
        sparkle = min(1.0, (1 - progress) * 2.8)
        if fragments:
            painter.setPen(_stroke(_ink("#211526", sparkle * 104), 1.6 * scale))
            painter.drawLines(fragments)

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, antialias)
        for hue, lines in zip(hues, tails, strict=True):
            if lines:
                painter.setPen(_stroke(_ink(hue, fade * 242), width))
                painter.drawLines(lines)
        if fragments:
            painter.setPen(_stroke(_ink(hues[-1], sparkle * 215), 1.0 * scale))
            painter.drawLines(fragments)

        painter.setPen(Qt.PenStyle.NoPen)
        for hue, dots in zip(hues, cores, strict=True):
            painter.setBrush(_ink(hue, fade * 250))
            for point, size in dots:
                painter.drawEllipse(point, size, size)
        for dots, tint, opacity in (
            (embers, hues[0], fade * 135),
            (glitter, hues[0], min(225, (1 - progress) * 630)),
            (hot_tips, "#fff9ed", fade * 242),
        ):
            if dots:
                painter.setBrush(_ink(tint, opacity))
                for point, size in dots:
                    painter.drawEllipse(point, size, size)
        if progress < 0.16:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_ink(hues[-1], (1 - progress / 0.16) * 226))
            flare = (3 + 14 * progress) * scale
            painter.drawEllipse(center, flare, flare)
    finally:
        painter.restore()
