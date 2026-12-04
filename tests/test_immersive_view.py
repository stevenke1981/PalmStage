from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from palmstage.gestures import Hand
from palmstage.pip_view import PictureInPicture, landmark_points


def frame(width: int, height: int, fill: str) -> QImage:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor(fill))
    return image


@pytest.fixture
def view(qt: QApplication) -> Iterator[PictureInPicture]:
    widget = PictureInPicture()
    widget.resize(960, 540)
    widget.set_camera_main(True)
    widget.set_immersive(True)
    widget.set_window_frame(frame(480, 360, "#407ec8"))
    widget.set_camera_frame(frame(640, 480, "#905b82"))
    yield widget
    widget.close()
    widget.deleteLater()
    qt.processEvents()


def test_full_height_camera_with_untinted_black_letterbox(
    view: PictureInPicture,
) -> None:
    image = view.grab().toImage()
    assert image.pixelColor(0, 0).name() == "#000000"
    assert image.pixelColor(480, 0).name() == "#905b82"
    assert image.pixelColor(480, 539).name() == "#905b82"
    assert image.pixelColor(0, 270).name() == "#000000"
    covered = [x for x in range(960) if image.pixelColor(x, 270).name() == "#905b82"]
    assert len(covered) == 720
    assert covered == list(range(covered[0], covered[-1] + 1))


def test_pip_uses_black_bar_when_it_fits(view: PictureInPicture) -> None:
    view.resize(1400, 540)
    main, inset = view._immersive_layout()
    assert main == QRectF(view.rect())
    fitted = view._fit(main, view._camera)
    assert not fitted.intersects(inset)
    assert inset.bottom() > view.height() * 0.8


def test_corner_switches_away_from_hand_and_stays_there(
    view: PictureInPicture,
) -> None:
    same_as_screen = frame(960, 540, "#905b82")
    initially = view._immersive_layout()[1]
    lower_right = Hand(tuple((0.85, 0.83, 0.0) for _ in range(21)))
    view.set_camera_frame(same_as_screen, hands=(lower_right,))
    main, inset = view._immersive_layout()
    assert main == QRectF(view.rect())
    assert inset != initially
    assert all(
        point is not None and not inset.contains(point)
        for point in landmark_points(lower_right, main)
    )
    view.set_camera_frame(same_as_screen)
    assert view._immersive_layout()[1] == inset


def test_when_all_corners_overlap_fit_makes_a_small_reservation(
    view: PictureInPicture,
) -> None:
    image = frame(960, 540, "#905b82")
    occluding_hand = Hand(
        tuple(((0.03, 0.97)[i % 2], (0.03, 0.97)[i // 2 % 2], 0.0) for i in range(21))
    )
    view.set_camera_frame(image, hands=(occluding_hand,))
    main, inset = view._immersive_layout()
    fitted = view._fit(main, image)
    assert fitted.width() > 0.70 * view.width()
    assert not fitted.intersects(inset)


def test_inset_click_swaps_signal_and_main_click_reveals_controls(
    qt: QApplication, view: PictureInPicture
) -> None:
    signals: list[str] = []
    view.inset_clicked.connect(lambda: signals.append("swap"))
    view.controls_requested.connect(lambda: signals.append("reveal"))
    view.show()
    qt.processEvents()
    inset = view._immersive_layout()[1].center().toPoint()
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=inset)
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(400, 250))
    QTest.mouseMove(view, QPoint(400, 4))
    qt.processEvents()
    assert signals == ["swap", "reveal", "reveal"]
    view.set_immersive(False)
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(400, 250))
    assert signals == ["swap", "reveal", "reveal"]


def test_window_update_only_repaints_disjoint_inset(
    qt: QApplication, view: PictureInPicture, monkeypatch: pytest.MonkeyPatch
) -> None:
    view.resize(1280, 720)
    view.show()
    qt.processEvents()
    main, inset = view._immersive_layout()
    fitted = view._fit(main, view._camera)
    assert fitted.size().toTuple() == (960.0, 720.0)
    assert not fitted.intersects(inset)
    draw = Mock(wraps=view._draw_frame)
    monkeypatch.setattr(view, "_draw_frame", draw)
    view.set_window_frame(frame(480, 360, "#cc5242"))
    qt.processEvents()
    draw.assert_called_once()
    assert draw.call_args.kwargs["camera"] is False

    draw.reset_mock()
    view.set_window_frame(frame(720, 480, "#408e55"))
    qt.processEvents()
    assert [call.kwargs["camera"] for call in draw.call_args_list] == [True, False]
