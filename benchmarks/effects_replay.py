"""Render a deterministic air-drawing and Stage replay at 640 × 480."""

import argparse
import json
import math
import shutil
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterator
from contextlib import ExitStack
from importlib.util import find_spec
from itertools import pairwise
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import Mock, patch

import cv2
import numpy as np
from numpy.typing import NDArray
from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from palmstage import app, visuals
from palmstage.gestures import Hand
from palmstage.native import NativeController
from palmstage.tracking import CameraSample

WIDTH, HEIGHT, FPS = 640, 480, 30
PHASE_LABELS = {
    "Baseline camera": "畫線示範・合成測試畫面",
    "Draw: index-tip path": "跟著食指畫出筆跡",
    "Fill: one thumb up, hold 0.7 s": "單手比讚停留 0.7 秒",
    "Filled area": "半透明填色",
    "Clear: two fists, hold 1.2 s": "雙手握拳停留 1.2 秒",
    "Cleared canvas": "畫布已清空",
    "Stage: charge": "示範舞台・蓄力",
    "Stage: cast": "示範舞台・釋放脈衝",
}
LANDMARKS = (
    (0.00, 0.09),
    (-0.03, 0.05),
    (-0.05, 0.03),
    (-0.07, 0.01),
    (-0.09, -0.02),
    (-0.045, -0.015),
    (-0.045, -0.055),
    (-0.045, -0.075),
    (-0.045, -0.095),
    (-0.015, -0.025),
    (-0.015, -0.075),
    (-0.015, -0.095),
    (-0.015, -0.12),
    (0.015, -0.02),
    (0.015, -0.065),
    (0.015, -0.09),
    (0.015, -0.11),
    (0.045, -0.01),
    (0.045, -0.05),
    (0.045, -0.07),
    (0.045, -0.09),
)
VERTICES = (
    (0.55, 0.43),
    (0.73, 0.30),
    (0.80, 0.69),
    (0.51, 0.78),
    (0.20, 0.69),
    (0.34, 0.30),
    (0.55, 0.43),
)


def hand(x: float, y: float, pose: str = "open", side: str = "Right") -> Hand:
    points = list(LANDMARKS)
    if pose != "open":
        for base, tip in ((5, 8), (9, 12), (13, 16), (17, 20)):
            points[tip] = points[base]
        if pose == "thumbs_up":
            for joint, height in ((2, 0.0), (3, -0.07), (4, -0.14)):
                points[joint] = (-0.08, height)
        else:
            points[4] = points[8]
    return Hand(tuple((x + dx, y + dy, 0.0) for dx, dy in points), side)


def drawing_frames() -> Iterator[tuple[str, tuple[Hand, ...]]]:
    for _ in range(12):
        yield "Baseline camera", ()
    for (x0, y0), (x1, y1) in pairwise(VERTICES):
        for step in range(12):
            f = step / 12
            yield (
                "Draw: index-tip path",
                (hand(x0 + (x1 - x0) * f + 0.045, y0 + (y1 - y0) * f + 0.095),),
            )
    yield (
        "Draw: index-tip path",
        (hand(VERTICES[-1][0] + 0.045, VERTICES[-1][1] + 0.095),),
    )
    for _ in range(22):
        yield "Fill: one thumb up, hold 0.7 s", (hand(0.9, 0.75, "thumbs_up"),)
    for _ in range(30):
        yield "Filled area", ()
    for _ in range(37):
        yield (
            "Clear: two fists, hold 1.2 s",
            (
                hand(0.15, 0.55, "fist", "Left"),
                hand(0.85, 0.55, "fist"),
            ),
        )
    for _ in range(49):
        yield "Cleared canvas", ()


def camera_fixture() -> QImage:
    frame = QImage(WIDTH, HEIGHT, QImage.Format.Format_RGB32)
    frame.fill(QColor("#182932"))
    with QPainter(frame) as painter:
        painter.fillRect(WIDTH // 2, 0, WIDTH // 2, HEIGHT, QColor("#b4c7c9"))
        painter.setPen(QColor("#63848c"))
        for x in range(27, WIDTH, 54):
            for y in range(25, HEIGHT, 48):
                painter.drawPoint(x, y)
    return frame


def rgb_array(image: QImage) -> NDArray[np.uint8]:
    decoded = image.convertToFormat(QImage.Format.Format_RGB888)
    return (
        np.frombuffer(decoded.constBits(), dtype=np.uint8)
        .reshape(HEIGHT, WIDTH, 3)
        .copy()
    )


def label_frame(frame: QImage, label: str) -> None:
    with QPainter(frame) as painter:
        painter.setPen(QColor("#fff1df"))
        painter.setFont(QFont("Microsoft JhengHei UI", 10))
        width = painter.fontMetrics().horizontalAdvance(label)
        painter.fillRect(QRectF(12, 12, width + 20, 30), QColor("#171413"))
        painter.drawText(
            QRectF(22, 12, width + 2, 30), int(Qt.AlignmentFlag.AlignVCenter), label
        )


def summarize(values: list[float]) -> dict[str, float | int]:
    ordered = sorted(values)
    return {
        "n": len(values),
        "median_ms": round(median(values), 3),
        "p95_ms": round(ordered[math.ceil(len(values) * 0.95) - 1], 3),
        "max_ms": round(max(values), 3),
    }


def visible_colors(
    active: NDArray[np.uint8], settled: NDArray[np.uint8]
) -> dict[str, int]:
    delta = np.abs(active.astype(np.int16) - settled.astype(np.int16)).max(axis=2)
    hsv = cv2.cvtColor(active, cv2.COLOR_RGB2HSV)
    hues = hsv[:, :, 0][(delta >= 24) & (hsv[:, :, 1] >= 68) & (hsv[:, :, 2] >= 142)]
    hue_bins = ((hues.astype(np.int16) + 7) // 15) % 12
    count = np.bincount(hue_bins, minlength=12)
    sectors = (
        "red",
        "orange",
        "yellow",
        "chartreuse",
        "green",
        "spring_green",
        "cyan",
        "azure",
        "blue",
        "violet",
        "magenta",
        "rose",
    )
    return {name: int(n) for name, n in zip(sectors, count, strict=True) if n >= 8}


def run(out: Path, tag: str, intermediate_video: Path) -> dict[str, object]:
    writer = cv2.VideoWriter(
        str(intermediate_video), cv2.VideoWriter.fourcc(*"mp4v"), FPS, (WIDTH, HEIGHT)
    )
    if not writer.isOpened():
        raise RuntimeError("無法建立 640×480 MPEG-4 預覽")
    qt = QApplication([])
    native = Mock(spec=NativeController)
    native.active_hwnd = None
    tracker = Mock(error=None)
    clock = Mock(return_value=10.0)
    times: dict[str, list[float]] = defaultdict(list)
    probes: dict[str, list[list[int]]] = {}
    snapshot: dict[str, str] = {}
    sequence = 0
    first_filled: int | None = None
    first_clear: int | None = None
    outline_probe: list[list[int]] = []
    previous_stroke_count = 0
    fill_intervals: dict[int, NDArray[np.uint8]] = {}
    clear_intervals: dict[int, NDArray[np.uint8]] = {}
    stable_fill: NDArray[np.uint8] | None = None
    stable_clear: NDArray[np.uint8] | None = None
    cast_spread: NDArray[np.uint8] | None = None
    cast_after: NDArray[np.uint8] | None = None
    cast_settled: NDArray[np.uint8] | None = None
    scene = camera_fixture()
    frame = QImage(WIDTH, HEIGHT, QImage.Format.Format_RGB32)

    def render(
        widget: QWidget, phase: str, label: str | None = None
    ) -> NDArray[np.uint8]:
        widget.resize(WIDTH, HEIGHT)
        frame.fill(Qt.GlobalColor.black)
        started = perf_counter_ns()
        widget.render(frame, QPoint())
        times[phase].append((perf_counter_ns() - started) / 1e6)
        rgb = rgb_array(frame)
        label_frame(frame, label or PHASE_LABELS[phase])
        writer.write(cv2.cvtColor(rgb_array(frame), cv2.COLOR_RGB2BGR))
        return rgb

    def save_snapshot(name: str) -> None:
        path = out / f"effects-{tag}-{name}.png"
        if not frame.save(str(path)):
            raise OSError(f"無法寫入 {path}")
        snapshot[name] = path.name

    def probe(img: NDArray[np.uint8]) -> list[list[int]]:
        return [img[295, x].tolist() for x in (270, 390)]

    try:
        with (
            ExitStack() as effects_clock,
            patch.object(app, "monitors", return_value=()),
            patch.object(app, "monotonic", clock),
            patch.object(visuals, "monotonic", clock),
        ):
            if find_spec("palmstage.ink_transition"):
                effects_clock.enter_context(
                    patch("palmstage.ink_transition.monotonic", clock)
                )
            panel = app.Panel(app.Config(), "", native)
            panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            panel.timer.stop()
            panel.show()
            panel._set_mode("live")
            panel.set_camera_main(True)
            panel.set_immersive(True)
            panel.tracker = tracker
            panel.preview.set_window_frame(scene)
            panel.preview.set_window_title("模擬視窗")
            qt.processEvents()
            for phase, hands in drawing_frames():
                sequence += 1
                clock.return_value = 10 + sequence / FPS
                if sequence == 13:
                    panel.path_controls.record.trigger()
                    assert panel.preview.drawing.recording
                tracker.latest.return_value = CameraSample(
                    scene, hands, clock.return_value, sequence, sequence, sequence
                )
                panel._poll_camera()
                stroke_count = len(panel.preview.drawing.strokes)
                first_fill_frame = (
                    panel.preview.drawing.fill_faces and first_filled is None
                )
                if first_fill_frame:
                    first_filled = sequence
                if (
                    phase.startswith("Clear:")
                    and not stroke_count
                    and previous_stroke_count
                ):
                    first_clear = sequence
                previous_stroke_count = stroke_count
                label = None
                if first_clear is not None and sequence - first_clear < 22:
                    label = "清除筆跡・碎光散去"
                elif first_filled is not None and sequence - first_filled < 22:
                    label = "筆跡轉成面・掃光填色"
                rgb = render(panel.preview, phase, label)
                samples = probe(rgb)
                # Exclude the progress badge, recording lamp and either inset corner.
                roi = rgb[132:400, 155:475]
                if sequence == 10:
                    probes["reference"] = samples
                if phase.startswith("Fill:") and first_filled is None:
                    outline_probe = samples
                if first_fill_frame:
                    save_snapshot("fill-trigger")
                if first_filled is not None and 0 < sequence - first_filled < 25:
                    fill_intervals[sequence - first_filled] = roi.copy()
                    if sequence - first_filled == 8:
                        save_snapshot("fill-transition")
                if phase == "Filled area":
                    probes["filled"] = samples
                    stable_fill = roi.copy()
                    if first_filled is not None and sequence - first_filled == 29:
                        save_snapshot("filled")
                if first_clear is not None and 0 < sequence - first_clear < 25:
                    clear_intervals[sequence - first_clear] = roi.copy()
                    if sequence - first_clear == 10:
                        save_snapshot("clear-transition")
                if phase == "Cleared canvas":
                    probes["cleared"] = samples
                    stable_clear = roi.copy()
            save_snapshot("cleared")

            panel.toggle_demo()
            panel.demo_pointer(0.58, 0.48)
            panel.demo_key_press()
            with patch.object(panel.stage, "hasFocus", return_value=True):
                for i in range(79):
                    sequence += 1
                    clock.return_value = 10 + sequence / FPS
                    if i == 39:
                        panel.demo_key_release()
                    panel.tick()
                    phase = "Stage: charge" if i < 39 else "Stage: cast"
                    rgb = render(panel.stage, phase)
                    if i == 33:
                        assert panel.effects.charge > 0.8
                        save_snapshot("charge")
                    if i == 48:
                        assert panel.effects.bursts
                        cast_spread = rgb
                        save_snapshot("cast")
                    if i == 75:
                        cast_after = rgb
                    if i == 78:
                        cast_settled = rgb
            panel.shutdown()
    finally:
        writer.release()

    assert stable_fill is not None and stable_clear is not None
    assert (
        cast_spread is not None and cast_after is not None and cast_settled is not None
    )
    fill_changes = {
        offset: int(np.count_nonzero(np.any(rgb != stable_fill, axis=2)))
        for offset, rgb in fill_intervals.items()
    }
    clear_changes = {
        offset: int(np.count_nonzero(np.any(rgb != stable_clear, axis=2)))
        for offset, rgb in clear_intervals.items()
    }
    meaningful_clear_frames = [
        offset for offset, count in clear_changes.items() if count
    ]
    max_clear_changed = max(clear_changes.values(), default=0)
    max_fill_changed = max(fill_changes.values(), default=0)
    reference_left, reference_right = probes["reference"]
    filled_left, filled_right = probes["filled"]
    retained_background = [
        (filled_right[i] - filled_left[i]) / (reference_right[i] - reference_left[i])
        for i in range(3)
    ]
    colors = {
        "fill": visible_colors(fill_intervals[8], stable_fill),
        "clear": visible_colors(clear_intervals[10], stable_clear),
        "cast": visible_colors(cast_spread, cast_settled),
    }
    cast_changed = int(np.count_nonzero(np.any(cast_spread != cast_settled, axis=2)))
    checks = {
        "fill_gesture": first_filled is not None,
        "clear_gesture": first_clear is not None,
        "filled_changes_both_backgrounds": all(
            before != after
            for before, after in zip(probes["reference"], probes["filled"], strict=True)
        ),
        "fill_keeps_backgrounds_distinct": probes["filled"][0] != probes["filled"][1],
        "fill_is_translucent_at_probe_pair": all(
            0.2 < ratio < 0.95 for ratio in retained_background
        ),
        "fill_effect_visible": max_fill_changed > 0,
        "eventually_clears_to_reference": probes["cleared"] == probes["reference"],
        "clear_effect_visible": bool(meaningful_clear_frames),
        "fill_settles_by_0_8_seconds": fill_changes.get(24) == 0,
        "clear_settles_by_0_8_seconds": clear_changes.get(24) == 0,
        "cast_visible": cast_changed > 0,
        "cast_settles_by_1_2_seconds": bool(np.array_equal(cast_after, cast_settled)),
        "all_three_effects_have_multicolor_pixels": all(
            len(sectors) >= 2 for sectors in colors.values()
        ),
    }
    all_times = summarize([value for values in times.values() for value in values])
    checks["raster_p95_le_33_33_ms"] = all_times["p95_ms"] <= 33.33
    return {
        "tag": tag,
        "platform": qt.platformName(),
        "frames": sequence,
        "size_px": [WIDTH, HEIGHT],
        "timeline_fps": FPS,
        "scope": "QWidget.render into a reused RGB32 image; excludes capture, inference, DWM, frame labeling, copies and encoding",
        "all_raster_frames": all_times,
        "phases": {phase: summarize(values) for phase, values in times.items()},
        "checks": checks,
        "first_fill_frame": first_filled,
        "first_clear_frame": first_clear,
        "clear_visible_frame_offsets": meaningful_clear_frames,
        "camera_comparison_roi_xyxy": [155, 132, 475, 400],
        "fill_animation_changed_pixels_per_offset": fill_changes,
        "clear_animation_changed_pixels_per_offset": clear_changes,
        "peak_clear_animation_changed_pixels": max_clear_changed,
        "peak_fill_animation_changed_pixels": max_fill_changed,
        "cast_pixels_different_at_0_30_seconds": cast_changed,
        "effect_snapshot_offset_seconds": {
            "fill": 8 / FPS,
            "clear": 10 / FPS,
            "cast": 9 / FPS,
        },
        "changed_saturated_color_pixels_by_sector": colors,
        "probe_pair_background_retained_ratio_rgb": [
            round(value, 3) for value in retained_background
        ],
        "probes_rgb": {
            **probes,
            "outline": outline_probe,
        },
        "video": f"effects-{tag}.mp4",
        "snapshots": snapshot,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("evidence"))
    parser.add_argument("--tag", choices=("baseline", "final"), required=True)
    args = parser.parse_args()
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        parser.error("需要在 PATH 中提供 FFmpeg 才能輸出 H.264 預覽")
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="effects-replay-", dir=args.output) as scratch:
        intermediate = Path(scratch) / "intermediate.mp4"
        result = run(args.output, args.tag, intermediate)
        subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(intermediate),
                "-an",
                "-c:v",
                "libx264",
                "-crf",
                "17",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(args.output / f"effects-{args.tag}.mp4"),
            ],
            check=True,
            timeout=60,
        )
    data = json.dumps(result, indent=2) + "\n"
    (args.output / f"effects-{args.tag}.json").write_text(data, encoding="utf-8")
    print(data)
    checks = result["checks"]
    assert isinstance(checks, dict)
    return int(args.tag == "final" and not all(checks.values()))


if __name__ == "__main__":
    raise SystemExit(main())
