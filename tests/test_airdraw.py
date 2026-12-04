import json
from pathlib import Path

import pytest

from palmstage import airdraw
from palmstage.airdraw import AirDrawing
from palmstage.gestures import Hand


def hand(x: float, y: float, label: str = "Right", *, palm: float = 0.4) -> Hand:
    landmarks = [(palm + index * 0.002, 0.5, 0.0) for index in range(21)]
    landmarks[8] = x, y, 0.0
    return Hand(tuple(landmarks), label)


def test_recording_boundaries_gaps_and_loss_never_join_strokes() -> None:
    drawing = AirDrawing()
    drawing.update((hand(0.1, 0.2),), 1.0)
    assert not drawing.strokes
    drawing.start()
    drawing.update((hand(0.2, 0.3),), 1.1)
    drawing.update((hand(0.25, 0.3),), 1.15)
    drawing.update((), 1.2)
    drawing.update((hand(0.4, 0.3),), 1.25)
    drawing.update((hand(0.6, 0.3),), 1.6)
    drawing.stop()
    drawing.update((hand(0.65, 0.3),), 1.7)
    drawing.start()
    drawing.update((hand(0.7, 0.3),), 1.75)
    assert drawing.strokes == [
        [(0.2, 0.3), (0.25, 0.3)],
        [(0.4, 0.3)],
        [(0.6, 0.3)],
        [(0.7, 0.3)],
    ]


def test_hand_switch_jump_and_ambiguity_start_separate_paths() -> None:
    drawing = AirDrawing()
    drawing.start()
    drawing.update((hand(0.1, 0.2),), 1.0)
    drawing.update((hand(0.2, 0.2, "Left"), hand(0.11, 0.21)), 1.03)
    drawing.update((hand(0.3, 0.3, "Left"),), 1.06)
    drawing.update((hand(0.4, 0.4, "Left", palm=0.7),), 1.09)
    drawing.update(
        (hand(0.41, 0.4, "Left", palm=0.69), hand(0.4, 0.4, "Left", palm=0.71)),
        1.12,
    )
    assert drawing.strokes == [
        [(0.1, 0.2), (0.11, 0.21)],
        [(0.3, 0.3)],
        [(0.4, 0.4)],
    ]


def test_decimation_preserves_loop_and_only_completed_strokes_become_faces() -> None:
    drawing = AirDrawing()
    drawing.start()
    for index, point in enumerate(
        ((0.2, 0.2), (0.201, 0.2), (0.4, 0.2), (0.4, 0.4), (0.2, 0.2))
    ):
        drawing.update((hand(*point),), index * 0.035)
    assert drawing.revision == 4
    assert not drawing.filled_faces
    drawing.break_stroke()
    assert drawing.revision == 5
    assert drawing.filled_faces == [[(0.2, 0.2), (0.4, 0.2), (0.4, 0.4), (0.2, 0.2)]]
    for index in range(3):
        drawing.update((hand(0.15 + index * 0.1, 0.3),), 0.2 + index * 0.035)
    drawing.stop()
    assert len(drawing.filled_faces) == 1
    drawing.clear()
    assert not drawing.strokes and not drawing.filled_faces


def test_point_limit_keeps_prior_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(airdraw, "MAX_POINTS", 2)
    drawing = AirDrawing()
    drawing.start()
    for index in range(3):
        drawing.update((hand(0.2 + index * 0.1, 0.4),), index * 0.03)
    assert not drawing.recording and drawing.limit_reached
    assert len(drawing.strokes[0]) == 2
    drawing.start()
    assert not drawing.recording
    drawing.clear()
    drawing.start()
    assert drawing.recording and not drawing.limit_reached


def test_atomic_export_replaces_document_and_keeps_existing_file_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawing = AirDrawing()
    drawing.fill_faces = True
    drawing.start()
    for index, point in enumerate(((0.3, 0.2), (0.4, 0.2), (0.4, 0.3))):
        drawing.update((hand(*point),), index * 0.03)
    drawing.stop()
    destination = tmp_path / "空中畫線.json"
    destination.write_text("old", encoding="utf-8")
    drawing.write_json(destination)
    before = destination.read_bytes()
    document = json.loads(before)
    assert document["coordinates"]["space"] == "normalized_mirrored_camera_image"
    assert document["strokes"] == [[[0.3, 0.2], [0.4, 0.2], [0.4, 0.3]]]
    assert document["closed_face_strokes"] == [0]

    def refuse_replace(*args: object) -> None:
        raise PermissionError("destination locked")

    monkeypatch.setattr("palmstage.airdraw.os.replace", refuse_replace)
    with pytest.raises(PermissionError, match="destination locked"):
        drawing.write_json(destination)
    assert destination.read_bytes() == before
    assert list(tmp_path.iterdir()) == [destination]
