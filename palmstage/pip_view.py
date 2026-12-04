"""Live window preview with a persistent mirrored-camera inset."""

from __future__ import annotations

from math import isfinite

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QWidget

from .airdraw import AirDrawing
from .gestures import Hand
from .ink_transition import InkAction, InkTransition
from .path_render import PathRenderer

HAND_BONES = (
    (0, 1),
    (1, 2),
    (2, 3),
    (3, 4),
    (0, 5),
    (5, 6),
    (6, 7),
    (7, 8),
    (5, 9),
    (9, 10),
    (10, 11),
    (11, 12),
    (9, 13),
    (13, 14),
    (14, 15),
    (15, 16),
    (13, 17),
    (0, 17),
    (17, 18),
    (18, 19),
    (19, 20),
)


def landmark_points(hand: Hand, rect: QRectF) -> tuple[QPointF | None, ...]:
    """Map the already-mirrored detector samples onto the fitted camera image."""
    if len(hand.landmarks) != 21:
        return ()
    return tuple(
        QPointF(rect.x() + x * rect.width(), rect.y() + y * rect.height())
        if isfinite(x) and isfinite(y) and isfinite(z) and 0 <= x <= 1 and 0 <= y <= 1
        else None
        for x, y, z in hand.landmarks
    )


class PictureInPicture(QWidget):
    inset_clicked = Signal()
    controls_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumSize(290, 240)
        self.setAccessibleName("操作視窗與鏡像相機預覽")
        self._window = QImage()
        self._camera = QImage()
        self._hands: tuple[Hand, ...] = ()
        self.drawing = AirDrawing()
        self._path_renderer = PathRenderer()
        self._ink_transition = InkTransition()
        self.camera_main = False
        self._immersive = False
        self._immersive_corner = 0
        self._painted_inset = QRect()
        self._painted_camera = QRect()
        self._title = ""
        self._inset_pressed = False
        self._surface_pressed = False
        self._set_inset_hint()
        self._window_status = "切換到要操作的 Windows 視窗"
        self._camera_status = "啟動中…"
        self._drawing_hint = ""
        self._drawing_progress = 0.0

    def clear(self) -> None:
        self._ink_transition.reset()
        self.set_window_frame(QImage())
        self.set_window_title("")
        self.set_window_status("切換到要操作的 Windows 視窗")
        self.set_camera_frame(QImage(), "啟動中…")
        self.set_drawing_hint("", 0)

    def play_ink_transition(self, kind: InkAction) -> None:
        drawing = self.drawing
        if kind == "fill":
            self._ink_transition.start(kind, drawing.filled_faces)
        elif drawing.show_lines or drawing.show_points:
            self._ink_transition.start(kind, drawing.strokes)
        elif drawing.fill_faces:
            self._ink_transition.start(kind, drawing.filled_faces)
        else:
            self._ink_transition.reset()
        self.update()

    def set_drawing_hint(self, text: str, progress: float) -> None:
        """Show a gesture command and its hold progress on the camera feed."""
        text = " ".join(text.split())
        fraction = max(0.0, min(1.0, progress)) if text and isfinite(progress) else 0.0
        if (text, fraction) == (self._drawing_hint, self._drawing_progress):
            return
        if self._drawing_hint != text:
            self.setAccessibleDescription(text)
        self._drawing_hint = text
        self._drawing_progress = fraction
        self.update()

    def set_window_frame(self, frame: QImage) -> None:
        if self._window.cacheKey() == frame.cacheKey():
            return
        same_size = frame.size() == self._window.size()
        self._window = frame
        if (
            self._immersive
            and self.camera_main
            and same_size
            and self._separate_inset()
        ):
            self.update(self._painted_inset)
        else:
            self.update()

    def _separate_inset(self) -> bool:
        return (
            self._painted_inset.isValid()
            and self._painted_camera.isValid()
            and not self._painted_camera.intersects(self._painted_inset)
        )

    def set_window_title(self, title: str) -> None:
        self._title = " ".join(title.split())
        self._set_inset_hint()
        self.update()

    def set_window_status(self, status: str) -> None:
        self._window_status = status
        self.update()

    def set_camera_frame(
        self, frame: QImage, status: str = "", *, hands: tuple[Hand, ...] = ()
    ) -> None:
        self._camera = frame
        self._hands = hands if not frame.isNull() else ()
        self._camera_status = status
        self.update()

    def set_camera_main(self, enabled: bool) -> None:
        self.camera_main = enabled
        self.update()

    def set_immersive(self, enabled: bool) -> None:
        if self._immersive == enabled:
            return
        self._immersive = enabled
        self._immersive_corner = 0
        self._inset_pressed = self._surface_pressed = False
        self.setMouseTracking(enabled)
        self._set_inset_hint()
        self.update()

    def _set_inset_hint(self) -> None:
        if self._immersive:
            self.setToolTip("")
            return
        hint = "點一下小視窗即可切換主畫面（Ctrl+M）。"
        self.setToolTip(f"{self._title}\n{hint}" if self._title else hint)

    def _bounds(self) -> QRectF:
        return QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

    def _inset(self, body: QRectF) -> QRectF:
        width = (
            min(146.0, max(105.0, 0.31 * body.width()))
            if self.camera_main
            else min(172.0, max(114.0, 0.37 * body.width()))
        )
        height = min(134.0, width * 0.75 + 24.0)
        return QRectF(
            body.right() - width - 6, body.bottom() - height - 6, width, height
        )

    @staticmethod
    def _fit(rect: QRectF, image: QImage) -> QRectF:
        if image.isNull():
            return QRectF()
        scale = min(rect.width() / image.width(), rect.height() / image.height())
        width = image.width() * scale
        height = image.height() * scale
        return QRectF(
            rect.center().x() - width / 2, rect.center().y() - height / 2, width, height
        )

    def _immersive_layout(self) -> tuple[QRectF, QRectF]:
        bounds = QRectF(self.rect())
        main_image = self._camera if self.camera_main else self._window
        inset_image = self._window if self.camera_main else self._camera
        margin = min(20.0, bounds.width() * 0.03)
        width = min(260.0, max(130.0, bounds.width() * 0.18), bounds.width() * 0.38)
        aspect = (
            inset_image.height() / inset_image.width()
            if not inset_image.isNull()
            else 0.65
        )
        height = min(width * aspect + 28, bounds.height() * 0.32)
        left, right = margin, bounds.right() - width - margin
        top, bottom = margin, bounds.bottom() - height - margin
        corners = tuple(
            QRectF(x, y, width, height)
            for x, y in ((right, bottom), (left, bottom), (right, top), (left, top))
        )
        # Keep the current corner whenever it fits a bar or remains clear of the hands.
        order = (
            self._immersive_corner,
            *(i for i in range(4) if i != self._immersive_corner),
        )
        fitted = self._fit(bounds, main_image)
        for index in order:
            if not fitted.intersects(corners[index].adjusted(-4, -4, 4, 4)):
                self._immersive_corner = index
                return bounds, corners[index]
        if not self.camera_main:
            return bounds, corners[self._immersive_corner]

        inset = corners[self._immersive_corner]
        side, edge = QRectF(bounds), QRectF(bounds)
        if inset.center().x() > bounds.center().x():
            side.setRight(inset.left() - 8)
        else:
            side.setLeft(inset.right() + 8)
        if inset.center().y() > bounds.center().y():
            edge.setBottom(inset.top() - 8)
        else:
            edge.setTop(inset.bottom() + 8)
        # When enough letterbox room exists, shift the full-size camera away from
        # the inset. An inset-only update can then keep the camera backing pixels.
        for area in (side, edge):
            if area.width() >= fitted.width() and area.height() >= fitted.height():
                return area, inset

        hand_bounds: list[QRectF] = []
        for hand in self._hands:
            points = [
                point for point in landmark_points(hand, fitted) if point is not None
            ]
            if points:
                xs, ys = [p.x() for p in points], [p.y() for p in points]
                hand_bounds.append(
                    QRectF(
                        QPointF(min(xs), min(ys)), QPointF(max(xs), max(ys))
                    ).adjusted(-14, -14, 14, 14)
                )
        for index in order:
            if not any(corners[index].intersects(hand) for hand in hand_bounds):
                self._immersive_corner = index
                return bounds, corners[index]

        # If the hands cover every corner, reserve only the better of a side or an edge.
        main = max((side, edge), key=lambda area: self._fit(area, main_image).width())
        return main, inset

    def _inset_hit(self, position: QPointF) -> bool:
        if self._immersive:
            return self._immersive_layout()[1].contains(position)
        return self._inset(self._bounds().adjusted(8, 35, -8, -8)).contains(position)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._inset_pressed = self._inset_hit(event.position())
            self._surface_pressed = self._immersive and not self._inset_pressed
            if self._inset_pressed or self._surface_pressed:
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            inset_pressed, surface_pressed = self._inset_pressed, self._surface_pressed
            self._inset_pressed = self._surface_pressed = False
            if inset_pressed or surface_pressed:
                inset_hit = self._inset_hit(event.position())
                if inset_pressed and inset_hit:
                    self.inset_clicked.emit()
                elif surface_pressed and not inset_hit:
                    self.controls_requested.emit()
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._immersive and event.position().y() <= 12 and not self._inset_pressed:
            self.controls_requested.emit()
        super().mouseMoveEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self._immersive:
            self._paint_immersive(painter, event.rect())
            return
        bounds = self._bounds()
        painter.setPen(QPen(QColor("#4b3b2e")))
        painter.setBrush(QColor("#171411"))
        painter.drawRoundedRect(bounds, 12, 12)

        header = bounds.adjusted(13, 0, -13, 0)
        header.setHeight(34)
        painter.setFont(QFont("Microsoft JhengHei UI", 10, QFont.Weight.DemiBold))
        painter.setPen(QColor("#f0ddc7"))
        title = self._title or "操作目標"
        self._header(
            painter, header, "鏡像相機 · 手部骨架" if self.camera_main else title
        )

        body = bounds.adjusted(8, 35, -8, -8)
        self._rounded_fill(painter, body, "#100e0c", 7)
        inset = self._inset(body)

        empty_space = body.adjusted(12, 6, -12, -(inset.height() + 5))
        main = body.adjusted(3, 3, -3, -3)
        if self.camera_main:
            # Keep the secondary window from covering a hand anywhere in the image.
            main.setRight(inset.left() - 8)
            empty_space = main.adjusted(8, 6, -8, -6)
        self._draw_feed(painter, main, empty_space, camera=self.camera_main)

        self._paint_inset(painter, inset, title)

    def _paint_immersive(self, painter: QPainter, dirty: QRect) -> None:
        painter.fillRect(dirty, QColor("#000000"))
        main, inset = self._immersive_layout()
        inset_damage = inset.adjusted(-4, -4, 4, 4).toAlignedRect()
        camera_region = (
            self._fit(main, self._camera).toAlignedRect()
            if self.camera_main and not self._camera.isNull()
            else QRect()
        )
        inset_only = (
            inset_damage == self._painted_inset
            and camera_region == self._painted_camera
            and self._separate_inset()
            and inset_damage.contains(dirty)
        )
        if not inset_only:
            self._draw_feed(
                painter,
                main,
                main.adjusted(12, 12, -12, -12),
                camera=self.camera_main,
                clip_radius=0,
                excluded=inset,
            )
        self._paint_inset(painter, inset, self._title or "操作目標")
        self._painted_inset = inset_damage
        self._painted_camera = camera_region

    def _paint_inset(self, painter: QPainter, inset: QRectF, title: str) -> None:
        self._rounded_fill(painter, inset.adjusted(-2, -2, 2, 2), "#0c0a08", 9)
        painter.setPen(QPen(QColor("#8a6644"), 1))
        painter.setBrush(QColor("#33251b"))
        painter.drawRoundedRect(inset, 7, 7)
        inset_header = inset.adjusted(8, 0, -8, 0)
        inset_header.setHeight(23)
        painter.setPen(QColor("#ffcb92"))
        painter.setFont(QFont("Microsoft JhengHei UI", 9, QFont.Weight.DemiBold))
        has_camera_hint = (
            not self.camera_main
            and bool(self._drawing_hint)
            and not self._camera.isNull()
        )
        if has_camera_hint:
            self._inset_drawing_hint(painter, inset_header)
        else:
            self._header(
                painter, inset_header, title if self.camera_main else "鏡像相機"
            )
        inset_body = inset.adjusted(4, 23, -4, -4)
        self._rounded_fill(painter, inset_body, "#18120d", 4)
        self._draw_feed(
            painter,
            inset_body,
            inset_body.adjusted(4, 2, -4, -2),
            camera=not self.camera_main,
            show_hint=not has_camera_hint,
        )

    def _inset_drawing_hint(self, painter: QPainter, header: QRectF) -> None:
        font = QFont("Microsoft JhengHei UI", weight=QFont.Weight.DemiBold)
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor("#fff0f7"))
        self._header(painter, header.adjusted(0, 0, 0, -4), self._drawing_hint)
        track = QRectF(header.left(), header.bottom() - 4, header.width(), 2)
        self._paint_drawing_progress(painter, track)

    @staticmethod
    def _header(painter: QPainter, rect: QRectF, title: str) -> None:
        caption = painter.fontMetrics().elidedText(
            title, Qt.TextElideMode.ElideRight, int(rect.width())
        )
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignVCenter), caption)

    def _draw_feed(
        self,
        painter: QPainter,
        rect: QRectF,
        empty: QRectF,
        *,
        camera: bool,
        clip_radius: int = 4,
        excluded: QRectF | None = None,
        show_hint: bool = True,
    ) -> None:
        frame = self._camera if camera else self._window
        if frame.isNull():
            self._empty_text(
                painter, empty, self._camera_status if camera else self._window_status
            )
            return
        self._draw_frame(
            painter,
            rect,
            frame,
            self._hands if camera else (),
            clip_radius=clip_radius,
            camera=camera,
            excluded=excluded,
            show_hint=show_hint,
        )

    @staticmethod
    def _rounded_fill(painter: QPainter, rect: QRectF, fill: str, radius: int) -> None:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(fill))
        painter.drawRoundedRect(rect, radius, radius)

    @staticmethod
    def _empty_text(painter: QPainter, rect: QRectF, text: str) -> None:
        painter.setFont(QFont("Microsoft JhengHei UI", 9))
        painter.setPen(QColor("#cbb39c"))
        painter.drawText(
            rect, int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), text
        )

    def _draw_frame(
        self,
        painter: QPainter,
        rect: QRectF,
        image: QImage,
        hands: tuple[Hand, ...] = (),
        *,
        clip_radius: int = 4,
        camera: bool = False,
        excluded: QRectF | None = None,
        show_hint: bool = True,
    ) -> None:
        fitted = PictureInPicture._fit(rect, image)
        # Side reservation may center the image on a fractional device pixel.
        # Align its origin so whole-pixel spans remain fully covered.
        dpr = painter.device().devicePixelRatioF()
        fitted.moveTopLeft(
            QPointF(round(fitted.left() * dpr) / dpr, round(fitted.top() * dpr) / dpr)
        )
        painter.save()
        if clip_radius:
            clip = QPainterPath()
            clip.addRoundedRect(rect, clip_radius, clip_radius)
            painter.setClipPath(clip)
        painter.drawImage(fitted, image)
        painter.setClipRect(fitted, Qt.ClipOperation.IntersectClip)
        if camera:
            self._path_renderer.paint(painter, fitted, self.drawing)
            if self._ink_transition.kind == "fill" and not self.drawing.fill_faces:
                self._ink_transition.reset()
            self._ink_transition.paint(painter, fitted)
        for hand, tint in zip(hands, ("#8dfbd5", "#ffcf86"), strict=False):
            PictureInPicture._draw_hand(painter, fitted, hand, QColor(tint))
        if camera and self.drawing.recording:
            painter.setPen(QPen(QColor("#412237"), 1))
            painter.setBrush(QColor("#ff79b8"))
            painter.drawEllipse(fitted.topLeft() + QPointF(10, 10), 4, 4)
        if camera and show_hint and self._drawing_hint:
            self._paint_drawing_hint(painter, fitted, hands, excluded)
        painter.restore()

    def _paint_drawing_hint(
        self,
        painter: QPainter,
        fitted: QRectF,
        hands: tuple[Hand, ...],
        excluded: QRectF | None,
    ) -> None:
        if fitted.width() < 43 or fitted.height() < 24:
            return

        font = QFont("Microsoft JhengHei UI", weight=QFont.Weight.DemiBold)
        font.setPixelSize(11 if fitted.width() < 220 else 15)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        padding = 7
        margin = 5
        label_width = min(
            metrics.horizontalAdvance(self._drawing_hint),
            int(fitted.width()) - 2 * (margin + padding),
        )
        label = metrics.elidedText(
            self._drawing_hint, Qt.TextElideMode.ElideRight, label_width
        )
        width = label_width + 2 * padding
        height = metrics.height() + 10
        left, right = fitted.left() + margin, fitted.right() - margin - width
        top, bottom = fitted.top() + margin, fitted.bottom() - margin - height
        candidates = [
            QRectF(x, y, width, height)
            for x, y in ((right, top), (left, bottom), (right, bottom), (left, top))
        ]
        points = [
            point
            for hand in hands
            for point in landmark_points(hand, fitted)
            if point is not None
        ]

        def overlaps(rect: QRectF) -> int:
            padded = rect.adjusted(-4, -4, 4, 4)
            inset_overlap = excluded is not None and padded.intersects(excluded)
            recording_overlap = self.drawing.recording and padded.contains(
                fitted.topLeft() + QPointF(10, 10)
            )
            return (
                100 * int(inset_overlap)
                + 10 * int(recording_overlap)
                + sum(padded.contains(point) for point in points)
            )

        badge = min(candidates, key=overlaps)
        painter.setPen(QPen(QColor("#db79ad"), 1))
        painter.setBrush(QColor("#24151e"))
        painter.drawRoundedRect(badge, 6, 6)
        text_rect = badge.adjusted(padding, 0, -padding, -4)
        painter.setPen(QColor("#fff0f7"))
        painter.drawText(text_rect, int(Qt.AlignmentFlag.AlignVCenter), label)
        track = QRectF(badge.left() + padding, badge.bottom() - 5, label_width, 2)
        self._paint_drawing_progress(painter, track)

    def _paint_drawing_progress(self, painter: QPainter, track: QRectF) -> None:
        self._rounded_fill(painter, track, "#68435a", 1)
        if self._drawing_progress:
            track.setWidth(track.width() * self._drawing_progress)
            self._rounded_fill(painter, track, "#ffb6df", 1)

    @staticmethod
    def _draw_hand(painter: QPainter, fitted: QRectF, hand: Hand, tint: QColor) -> None:
        points = landmark_points(hand, fitted)
        if not points:
            return
        bones = QPainterPath()
        for origin, endpoint in HAND_BONES:
            start, end = points[origin], points[endpoint]
            if start is not None and end is not None:
                bones.moveTo(start)
                bones.lineTo(end)
        outline = QColor("#171e20")
        weight = 2.2 if fitted.width() >= 215 else 1.2
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for ink, width in ((outline, weight + 2.4), (tint, weight)):
            pen = QPen(ink, width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawPath(bones)
        painter.setPen(QPen(outline, 1.1))
        radius = weight + 0.6
        for index, point in enumerate(points):
            if point is not None:
                painter.setBrush(
                    QColor("#f9fffc") if index and index % 4 == 0 else tint
                )
                painter.drawEllipse(point, radius, radius)
