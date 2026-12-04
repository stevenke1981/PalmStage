from __future__ import annotations

import json
from pathlib import Path

import pytest

from palmstage.diagnostics import Diagnostics, FrameRate


def test_frame_rate_counts_intervals_instead_of_averaging_instant_rates() -> None:
    meter = FrameRate()
    assert meter.record(10.0) is None
    assert meter.record(10.02) == pytest.approx(50.0)
    assert meter.record(10.1) == pytest.approx(20.0)
    assert meter.record(11.08) == pytest.approx(1 / 0.98)
    meter.clear()
    assert meter.record(11.1) is None


def test_diagnostics_distinguishes_window_capture_and_camera_counters(
    tmp_path: Path,
) -> None:
    output = tmp_path / "report.json"
    diagnostics = Diagnostics(output)
    diagnostics.pip(0.9, True)
    diagnostics.camera(1, 20, 60, 640, 480, ("open",), True)
    diagnostics.pip(1.05, True)
    diagnostics.camera(1.1, 24, 68, 640, 480, (), False)
    diagnostics.pause()
    diagnostics.camera(15.0, 4, 9, 640, 480, ("pinch",), True)
    assert diagnostics.finish(15.99, True, True) is None
    assert not output.exists()
    assert diagnostics.finish(16, True, True) == "已儲存診斷報告。"
    report = json.loads(output.read_text(encoding="utf-8"))

    assert report["duration_seconds"] == 15
    assert report["camera_frames_consumed"] == 3
    assert report["camera_sequence_delta"] == 4
    assert report["camera_capture_sequence_delta"] == 8
    assert (report["camera_width"], report["camera_height"]) == (640, 480)
    assert report["pip_frames"] == 1
    assert report["pip_frames_with_camera"] == 1
    assert report["camera_frames_with_pip"] == 1
    assert report["simultaneous_camera_and_pip"]
    assert report["hands_counts"] == {"0": 1, "1": 2}
    assert report["pose_counts"] == {"open": 1, "pinch": 1}
    assert report["paused_during_window"] and report["hotkey_registered"]
    assert diagnostics.finish(31, False, False) is None
