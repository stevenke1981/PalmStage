"""PalmStage application entry point and mode lifecycle."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
from collections.abc import Mapping
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic, perf_counter
from typing import TYPE_CHECKING, SupportsInt, cast

from PySide6.QtCore import QAbstractNativeEventFilter, QByteArray, QRect, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QFont,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import VoidPtr

from .bindings import SkillBinding, parse_bindings, send_shortcut
from .diagnostics import Diagnostics, FrameRate
from .dismiss_gesture import DismissGesture
from .drawing_gestures import DrawingGestureEngine
from .fullscreen import ImmersivePreview
from .gestures import Event, GestureEngine
from .native import NativeController, enable_dpi_awareness, monitors
from .path_controls import PathControls
from .pip_view import PictureInPicture
from .visuals import Effects, Overlay, Stage
from .voice import VoiceListener

if TYPE_CHECKING:
    from .tracking import CameraSample, CameraTracker
    from .window_preview import WindowPreview

ROOT = Path(__file__).resolve().parent.parent
ACTIONS = {
    "drag": "拖曳視窗",
    "resize": "調整大小",
    "cast": "釋放脈衝",
    "snap_left": "貼齊左側",
    "snap_right": "貼齊右側",
    "minimize": "最小化",
    "off": "停用",
}
GESTURES = {
    "drag": "單手捏合",
    "resize": "雙手捏合",
    "snap_left": "向左揮手",
    "snap_right": "向右揮手",
    "minimize": "向下揮手",
    "cast": "張掌停留 0.4 秒，再向鏡頭推出",
}
SWIPES = ("snap_left", "snap_right", "minimize")
STYLE = """
QWidget { background: #211c18; color: #f5eadf; }
QLabel#wordmark {font-family: 'Segoe UI Variable Display', 'Segoe UI'; font-size: 43px; font-weight: 700; }
QLabel#eyebrow {color: #fbc084; font-size: 11px; font-weight: 700;}
QLabel#subtitle {color: #d1bcaa; font-size: 13px;}
QLabel#section {font-size: 16px; font-weight: 700;}
QLabel#muted {color: #c7b39f;}
QLabel#status {background: #37291e; color: #ffcc93; border-radius: 6px; padding: 6px 10px; font-weight: 700;}
QFrame#rule {background: #4b3f34;}
QPushButton, QComboBox {background: #302720; border: 1px solid #605043; border-radius: 6px; padding: 5px 9px;}
QPushButton {min-height: 24px; font-weight: 600;}
QPushButton#primary {background: #fbc084; border-color: #fbc084; color: #24180f;}
QPushButton:hover, QComboBox:hover {background: #49382b;}
QPushButton#primary:hover {background: #ffcf9f;}
QPushButton:focus, QComboBox:focus, QCheckBox:focus {border: 2px solid #ffcf9f;}
QPushButton:disabled, QComboBox:disabled {color: #958273; border-color: #514338;}
QComboBox {min-height: 19px;}
QComboBox QAbstractItemView {background: #302720; color: #f5eadf; selection-background-color: #61462e;}
"""


@dataclass
class Config:
    camera_index: int = 0
    style: str = "amber"
    sound: bool = False
    gestures: dict[str, str] = field(
        default_factory=lambda: {key: key for key in GESTURES}
    )
    skills: Mapping[str, SkillBinding] = field(default_factory=dict)

    @classmethod
    def read(cls, path: Path) -> tuple[Config, str]:
        config = cls()
        if not path.exists():
            return config, ""
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise TypeError("設定必須為 JSON 物件")
            index = data.get("camera_index", 0)
            style = data.get("style", "amber")
            sound = data.get("sound", False)
            mapping = data.get("gestures", {})
            if type(index) is not int or index < 0:
                raise ValueError("camera_index 必須為非負整數")
            if (
                style not in ("amber", "ice")
                or type(sound) is not bool
                or not isinstance(mapping, dict)
            ):
                raise ValueError("請檢查 style、sound 和 gestures")
            for key, action in mapping.items():
                if key not in GESTURES or action not in allowed_actions(key):
                    raise ValueError(f"無法套用手勢設定 {key}")
            config.skills = parse_bindings(data.get("skills", {}))
            config.camera_index = index
            config.style = style
            config.sound = sound
            config.gestures.update(mapping)
            return config, ""
        except (OSError, TypeError, ValueError) as error:
            return config, f"設定讀取失敗，已使用預設值（{error}）"


def allowed_actions(key: str) -> tuple[str, ...]:
    if key in SWIPES:
        return (*SWIPES, "off")
    return (key, "off")


class Hotkey(QAbstractNativeEventFilter):
    def __init__(self, action: QAction) -> None:
        super().__init__()
        self.action = action
        self.registered = False

    def register(self) -> bool:
        if sys.platform == "win32":
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            self.registered = bool(user32.RegisterHotKey(None, 0x4A10, 0x4003, 0x48))
        return self.registered

    def close(self) -> None:
        if self.registered:
            ctypes.WinDLL("user32", use_last_error=True).UnregisterHotKey(None, 0x4A10)
            self.registered = False

    def nativeEventFilter(
        self,
        event_type: QByteArray | bytes | bytearray | memoryview,
        message: int | VoidPtr,
    ) -> tuple[bool, int]:
        name = (
            event_type.data()
            if isinstance(event_type, QByteArray)
            else bytes(event_type)
        )
        if name in (b"windows_dispatcher_MSG", b"windows_generic_MSG"):
            address = int(cast(SupportsInt, message))
            incoming = wintypes.MSG.from_address(address)
            if incoming.message == 0x0312 and incoming.wParam == 0x4A10:
                QTimer.singleShot(0, self.action.trigger)
                return True, 0
        return False, 0


def label(content: str, role: str = "") -> QLabel:
    widget = QLabel(content)
    widget.setObjectName(role)
    return widget


def icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#211914"))
    painter.setPen(QPen(QColor("#fbc084"), 3))
    painter.drawRoundedRect(4, 4, 56, 56, 14, 14)
    painter.drawEllipse(16, 16, 32, 32)
    painter.drawEllipse(27, 27, 10, 10)
    painter.end()
    return QIcon(pixmap)


class Panel(QWidget):
    def __init__(
        self,
        config: Config,
        message: str,
        native: NativeController,
        diagnostics: Diagnostics | None = None,
    ) -> None:
        super().__init__()
        self.config = config
        self.native = native
        self.diagnostics = diagnostics
        self.engine = GestureEngine()
        self.drawing_gestures = DrawingGestureEngine()
        self.dismiss_gesture = DismissGesture()
        self.dismiss_test = False
        self.dismiss_phase = "idle"
        self.dismiss_count = 0
        self.command_active = False
        self.command_message = ""
        self.command_message_until = 0.0
        self.was_recording = False
        self.voice_listener: VoiceListener | None = None
        self.voice_clear_deadline = 0.0
        self.effects = Effects(config.style)
        self.stage = Stage(self.effects)
        self.overlay = Overlay(self.effects)
        self.tracker: CameraTracker | None = None
        self.window_preview: WindowPreview | None = None
        self.next_preview = 0.0
        self.preview_active = False
        self.mode = "idle"
        self.sequence = -1
        self.last_seen = 0.0
        self.charge_started: float | None = None
        self.pointer = (0.58, 0.43)
        self.sound = config.sound
        self.bypass_tray = False
        self.last_hand_count = -1
        self.frame_rate = FrameRate()
        self.last_readout = 0.0
        self.hotkey_available = False
        self.camera_enabled_once = False
        self.overlay_positioned = False
        self.immersive = False
        self.restore_maximized = False
        self.restore_geometry = QRect()

        self.setWindowTitle("PalmStage · 手勢舞台")
        self.setWindowIcon(icon())
        self.setMinimumSize(640, 560)
        self.resize(900, 594)
        self.setStyleSheet(STYLE)
        self.setFont(QFont("Microsoft JhengHei UI", 10))
        self._build_ui(message)
        self._build_tray()
        self._build_shortcuts()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    def _build_ui(self, message: str) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        self.pages = QStackedWidget(self)
        main_layout.addWidget(self.pages)
        self.normal_page = QWidget()
        self.pages.addWidget(self.normal_page)
        self.fullscreen = ImmersivePreview(self.pages)
        self.pages.addWidget(self.fullscreen)
        self.fullscreen.settings_requested.connect(self._leave_immersive)
        self.fullscreen.exit_requested.connect(self._leave_immersive)
        self.fullscreen.pause_requested.connect(self.toggle_camera)
        self.fullscreen.swap_requested.connect(self._swap_preview)
        self.fullscreen.quit_requested.connect(self.quit)
        layout = QVBoxLayout(self.normal_page)
        layout.setContentsMargins(27, 23, 27, 20)
        layout.setSpacing(14)
        header = QHBoxLayout()
        title = QVBoxLayout()
        title.setSpacing(1)
        title.addWidget(label("手勢桌面控制", "eyebrow"))
        title.addWidget(label("PalmStage", "wordmark"))
        subtitle = label("用手勢拖曳、貼齊視窗，或蓄力釋放脈衝。", "subtitle")
        title.addWidget(subtitle)
        header.addLayout(title)
        header.addStretch()
        self.status = label("●  相機關閉", "status")
        header.addWidget(self.status, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)
        rule = QFrame()
        rule.setObjectName("rule")
        rule.setFixedHeight(1)
        layout.addWidget(rule)

        content = QHBoxLayout()
        content.setSpacing(22)
        stage_layout = QVBoxLayout()
        stage_layout.setSpacing(8)
        stage_header = QHBoxLayout()
        self.stage_heading = label("舞台", "section")
        stage_header.addWidget(self.stage_heading, 1)
        self.fullscreen_button = QPushButton("全螢幕")
        self.fullscreen_button.setToolTip("全螢幕預覽（F11）")
        self.fullscreen_button.clicked.connect(self.toggle_immersive)
        self.fullscreen_button.hide()
        stage_header.addWidget(self.fullscreen_button)
        self.swap_preview = QPushButton("放大相機")
        self.swap_shortcut = QShortcut(QKeySequence("Ctrl+M"), self)
        self.swap_shortcut.activated.connect(self._swap_preview)
        self.swap_shortcut.setEnabled(False)
        self.swap_preview.setToolTip("切換主畫面（Ctrl+M）")
        self.swap_preview.clicked.connect(self._swap_preview)
        self.swap_preview.hide()
        stage_header.addWidget(self.swap_preview)
        self.pin_preview = QCheckBox("保持置頂")
        self.pin_preview.toggled.connect(self._pin_preview)
        self.pin_preview.hide()
        stage_header.addWidget(self.pin_preview)
        stage_layout.addLayout(stage_header)
        self.preview = PictureInPicture()
        self.preview.inset_clicked.connect(self._swap_preview)
        self.preview.controls_requested.connect(self._reveal_immersive)
        self.views = QStackedWidget()
        self.views.setMinimumHeight(240)
        self.views.addWidget(self.stage)
        self.views.addWidget(self.preview)
        stage_layout.addWidget(self.views, 1)
        self.stage_note = label("相機畫面僅在本機處理。", "muted")
        self.stage_note.setWordWrap(True)
        stage_layout.addWidget(self.stage_note)
        self.demo_controls = QWidget()
        demo_layout = QHBoxLayout(self.demo_controls)
        demo_layout.setContentsMargins(0, 0, 0, 0)
        demo_layout.setSpacing(5)
        for command, title_text in (
            ("snap_left", "靠左"),
            ("snap_right", "靠右"),
            ("minimize", "縮小"),
            ("restore", "還原"),
            ("cast", "脈衝"),
        ):
            button = QPushButton(title_text)
            button.clicked.connect(
                lambda checked=False, kind=command: self.demo_command(kind)
            )
            demo_layout.addWidget(button)
        stage_layout.addWidget(self.demo_controls)
        self.demo_controls.hide()
        content.addLayout(stage_layout, 3)
        content.addLayout(self._build_settings(), 2)
        layout.addLayout(content, 1)

        footer = QHBoxLayout()
        self.detail = label(message or "相機會在你按下「開啟相機」後啟動。", "muted")
        self.detail.setWordWrap(True)
        footer.addWidget(self.detail, 1)
        self.path_controls = PathControls(
            self,
            self.preview.drawing,
            self._drawing_changed,
            self.detail.setText,
            self.preview.play_ink_transition,
        )
        menu = self.path_controls.menu
        menu.addSeparator()
        self.voice_action = menu.addAction("啟用語音控制")
        self.voice_action.setCheckable(True)
        self.voice_action.setEnabled(False)
        self.voice_action.toggled.connect(self._toggle_voice)
        self.voice_help = menu.addAction(
            "開始畫圖 · 另起一筆 · 停止畫圖 · 轉成面 · 清除筆跡"
        )
        self.voice_help.setEnabled(False)
        footer.addWidget(self.path_controls.button(self.normal_page))
        self.fullscreen.add_control(self.path_controls.button(self.fullscreen.controls))
        self.demo_button = QPushButton("試用示範")
        self.demo_button.clicked.connect(self.toggle_demo)
        footer.addWidget(self.demo_button)
        self.camera_button = QPushButton("開啟相機")
        self.camera_button.setObjectName("primary")
        self.camera_button.clicked.connect(self.toggle_camera)
        footer.addWidget(self.camera_button)
        layout.addLayout(footer)

        self.stage.moved.connect(self.demo_pointer)
        self.stage.interaction.connect(self.dispatch_demo_event)

    def _build_settings(self) -> QVBoxLayout:
        settings = QVBoxLayout()
        settings.setSpacing(5)
        settings.addWidget(label("手勢與動作", "section"))
        for key, caption in GESTURES.items():
            row = QHBoxLayout()
            title = label(caption)
            title.setWordWrap(True)
            row.addWidget(title, 1)
            combo = QComboBox()
            combo.setAccessibleName(caption)
            binding = self.config.skills.get(key)
            if binding and binding.shortcut:
                shortcut_label = binding.shortcut.label
                mapped = self.config.gestures[key]
                combo.addItem(shortcut_label, key if mapped == "off" else mapped)
                combo.addItem(ACTIONS["off"], "off")
                combo.setToolTip(f"傳送 {shortcut_label} 至作用中的應用程式")
            else:
                for action in allowed_actions(key):
                    combo.addItem(ACTIONS[action], action)
            combo.setCurrentIndex(combo.findData(self.config.gestures[key]))
            combo.currentIndexChanged.connect(
                lambda _, item=combo, kind=key: self.select_action(
                    kind, item.currentData()
                )
            )
            combo.setMinimumWidth(100)
            row.addWidget(combo)
            settings.addLayout(row)

        settings.addSpacing(7)
        settings.addWidget(label("顯示與音效", "section"))
        settings.addWidget(self._monitor_picker())
        appearance = QHBoxLayout()
        swatches = QComboBox()
        swatches.setAccessibleName("特效色彩")
        swatches.addItem("琥珀光", "amber")
        swatches.addItem("冰藍光", "ice")
        swatches.setCurrentIndex(swatches.findData(self.config.style))
        swatches.currentIndexChanged.connect(
            lambda _: self.set_style(swatches.currentData())
        )
        appearance.addWidget(swatches, 1)
        sound = QCheckBox("手勢音效")
        sound.setChecked(self.sound)
        sound.toggled.connect(self.set_sound)
        appearance.addWidget(sound)
        settings.addLayout(appearance)
        settings.addStretch()
        return settings

    def _monitor_picker(self) -> QComboBox:
        displays = QComboBox()
        displays.setAccessibleName("手勢作用螢幕")
        for monitor_index, monitor in enumerate(monitors(), start=1):
            suffix = "（主要）" if monitor.primary else ""
            displays.addItem(f"螢幕 {monitor_index}{suffix}", monitor)
            displays.setItemData(
                displays.count() - 1, monitor.name, Qt.ItemDataRole.ToolTipRole
            )
            if monitor == self.native.monitor:
                displays.setCurrentIndex(displays.count() - 1)
        displays.currentIndexChanged.connect(lambda _: self.select_monitor(displays))
        return displays

    def _build_tray(self) -> None:
        self.pause_action = QAction("啟動相機")
        self.pause_action.triggered.connect(self.toggle_camera)
        self.hotkey_action = QAction(self)
        self.hotkey_action.triggered.connect(self.toggle_hotkey)
        self.restore_action = QAction("開啟控制台")
        self.restore_action.triggered.connect(self.restore_panel)
        self.immersive_action = QAction("全螢幕預覽", self)
        self.immersive_action.triggered.connect(self.toggle_immersive)
        self.immersive_action.setEnabled(False)
        quit_action = QAction("結束 PalmStage", self)
        quit_action.triggered.connect(self.quit)
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip("PalmStage · 手勢舞台")
        self.tray_menu = QMenu(self)
        self.tray_menu.addAction(self.restore_action)
        self.tray_menu.addAction(self.pause_action)
        self.tray_menu.addAction(self.immersive_action)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction(quit_action)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(self.tray_clicked)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def _build_shortcuts(self) -> None:
        self.fullscreen_shortcut = QShortcut(QKeySequence("F11"), self)
        self.fullscreen_shortcut.activated.connect(self.toggle_immersive)
        self.fullscreen_shortcut.setEnabled(False)
        self.leave_fullscreen_shortcut = QShortcut(QKeySequence("Esc"), self)
        self.leave_fullscreen_shortcut.activated.connect(self._leave_immersive)
        self.leave_fullscreen_shortcut.setEnabled(False)
        self.fullscreen_controls_shortcut = QShortcut(QKeySequence("F1"), self)
        self.fullscreen_controls_shortcut.activated.connect(
            self._focus_immersive_controls
        )
        self.fullscreen_controls_shortcut.setEnabled(False)
        self.demo_shortcuts = []
        for key, command in (
            ("Left", "snap_left"),
            ("Right", "snap_right"),
            ("Down", "minimize"),
            ("Up", "restore"),
        ):
            shortcut = QShortcut(QKeySequence(key), self.stage)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(lambda kind=command: self.demo_command(kind))
            self.demo_shortcuts.append(shortcut)
        self.stage.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.stage.space_pressed.connect(self.demo_key_press)
        self.stage.space_released.connect(self.demo_key_release)

    def select_action(self, kind: str, action: str) -> None:
        self.native.reset()
        self.effects.clear()
        self.engine.reset()
        self.config.gestures[kind] = action

    def select_monitor(self, combo: QComboBox) -> None:
        self.native.monitor = combo.currentData()
        self.engine.reset()
        self.effects.clear()
        if self.mode == "live":
            self.position_overlay()

    def set_style(self, style: str) -> None:
        self.effects.style = style
        self.stage.update()
        self.overlay.update()

    def set_sound(self, enabled: bool) -> None:
        self.sound = enabled

    def demo_key_press(self) -> None:
        if self.charge_started is None:
            self.charge_started = monotonic()

    def demo_key_release(self) -> None:
        if self.charge_started is not None:
            self.charge_started = None
            self.demo_command("cast")

    def restore_panel(self) -> None:
        if self.immersive:
            self.showFullScreen()
            self._reveal_immersive()
        else:
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def tray_clicked(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.restore_panel()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.tray.isVisible() and not self.bypass_tray:
            self.hide()
            event.ignore()
        else:
            event.accept()
            QApplication.quit()

    def quit(self) -> None:
        self.bypass_tray = True
        self.close()

    def shutdown(self) -> None:
        self.timer.stop()
        self.stop_camera()
        if self.voice_listener is not None:
            self.voice_listener.stop()
            self.voice_listener.wait()
        self.tray.hide()
        if self.tracker is not None:
            if not self.tracker.wait(1500):
                # Qt must never destroy a running QThread. OS teardown reclaims
                # the capture handle if the underlying driver won't return.
                print(
                    "PalmStage：相機驅動程式未及時釋放，程式已結束。",
                    file=sys.stderr,
                    flush=True,
                )
                os._exit(1)
            self.tracker = None

    def toggle_hotkey(self) -> None:
        if self.mode == "demo" or not self.camera_enabled_once:
            self.restore_panel()
            return
        self.toggle_camera()

    def position_overlay(self) -> None:
        target = self.native.monitor
        screens = QApplication.screens()
        screen = next(
            (
                item
                for item in screens
                if target
                and (item.geometry().x(), item.geometry().y())
                == (target.left, target.top)
            ),
            None,
        )
        self.overlay_positioned = screen is not None
        if screen is not None:
            self.overlay.setGeometry(screen.geometry())
        else:
            self.overlay.hide()

    def _set_mode(self, mode: str) -> None:
        if mode != "live":
            self.voice_action.setChecked(False)
        self.voice_action.setEnabled(
            mode == "live" and not self.dismiss_test and self.voice_listener is None
        )
        self.path_controls.active = mode == "live"
        self.path_controls.refresh()
        self.mode = mode
        if mode != "live":
            self.set_immersive(False)
        self.stage.set_demo(mode == "demo")
        self.demo_controls.setVisible(mode == "demo")
        self.views.setCurrentWidget(self.preview if mode == "live" else self.stage)
        self.stage_heading.setText(
            {"idle": "舞台", "demo": "示範舞台", "live": "即時預覽"}[mode]
        )
        self.pin_preview.setVisible(mode == "live")
        self.swap_preview.setVisible(mode == "live")
        self.swap_shortcut.setEnabled(mode == "live")
        self.fullscreen_button.setVisible(mode == "live")
        self.fullscreen_shortcut.setEnabled(mode == "live")
        self.immersive_action.setEnabled(mode == "live")
        self._pin_preview(self.pin_preview.isChecked())
        self.status.setText(
            {"idle": "●  相機關閉", "demo": "●  示範模式", "live": "●  相機啟動中"}[
                mode
            ]
        )
        self.camera_button.setText("暫停相機" if mode == "live" else "開啟相機")
        self.demo_button.setText("結束示範" if mode == "demo" else "試用示範")
        self.pause_action.setText(self.camera_button.text())
        self.stage_note.setText(
            "拖曳視窗、用滾輪縮放，或按住空白鍵蓄力再放開。"
            if mode == "demo"
            else "等待相機畫面…"
            if mode == "live"
            else "相機畫面僅在本機處理。"
        )
        if mode != "live":
            self.overlay.hide()
        if mode != "demo":
            self.charge_started = None

    def toggle_demo(self) -> None:
        self.stop_camera()
        if self.mode == "demo":
            self._set_mode("idle")
            self.detail.setText(self.hotkey_note())
            return
        self._set_mode("demo")
        self.stage.reset()
        self.stage.setFocus()
        self.detail.setText("相機保持關閉，動作只影響舞台上的視窗。")

    def stop_camera(self) -> None:
        self.voice_action.setChecked(False)
        self.preview.drawing.stop()
        self.was_recording = False
        self._reset_drawing_commands()
        self.path_controls.refresh()
        self.frame_rate.clear()
        if self.diagnostics is not None and self.mode == "live":
            self.diagnostics.pause()
        self.engine.reset()
        self.native.reset()
        self.effects.clear()
        if self.tracker is not None:
            self.tracker.stop()
        if self.mode == "live":
            self._set_mode("idle")
        if self.window_preview is not None:
            self.window_preview.stop()
        self.preview_active = False
        self.preview.clear()

    def _pin_preview(self, enabled: bool) -> None:
        flag = Qt.WindowType.WindowStaysOnTopHint
        pinned = self.immersive or (enabled and self.mode == "live")
        if bool(self.windowFlags() & flag) == pinned:
            return
        visible = self.isVisible()
        self.setWindowFlag(flag, pinned)
        if visible:
            self.show()

    def _swap_preview(self) -> None:
        self.set_camera_main(not self.preview.camera_main)

    def set_camera_main(self, enabled: bool) -> None:
        self.preview.set_camera_main(enabled)
        title = "放大視窗" if enabled else "放大相機"
        self.swap_preview.setText(title)
        self.fullscreen.swap_button.setText(title)

    def toggle_immersive(self) -> None:
        self.set_immersive(not self.immersive)

    def _leave_immersive(self) -> None:
        self.set_immersive(False)

    def _reveal_immersive(self, *, focus: bool = False) -> None:
        if self.immersive:
            self.fullscreen.status.setText(self.status.text())
            self.fullscreen.reveal(focus=focus)

    def _focus_immersive_controls(self) -> None:
        self._reveal_immersive(focus=True)

    def set_immersive(self, enabled: bool) -> None:
        if enabled == self.immersive or (enabled and self.mode != "live"):
            return
        self.immersive = enabled
        if self.diagnostics is not None:
            self.diagnostics.fullscreen = enabled
        self.preview.set_immersive(enabled)
        self.leave_fullscreen_shortcut.setEnabled(enabled)
        self.fullscreen_controls_shortcut.setEnabled(enabled)
        self.immersive_action.setText("退出全螢幕" if enabled else "全螢幕預覽")
        flag = Qt.WindowType.WindowStaysOnTopHint
        if enabled:
            self.restore_maximized = self.isMaximized()
            self.restore_geometry = (
                self.normalGeometry() if self.restore_maximized else self.geometry()
            )
            self.views.removeWidget(self.preview)
            self.fullscreen.feed_layout.addWidget(self.preview)
            self.pages.setCurrentWidget(self.fullscreen)
            self.setWindowFlag(flag, True)
            self.showFullScreen()
            self.preview.show()
            self.fullscreen.conceal()
            return

        self.fullscreen.conceal()
        self.fullscreen.feed_layout.removeWidget(self.preview)
        self.views.addWidget(self.preview)
        self.views.setCurrentWidget(self.preview if self.mode == "live" else self.stage)
        self.pages.setCurrentWidget(self.normal_page)
        self.setWindowFlag(flag, self.mode == "live" and self.pin_preview.isChecked())
        if self.bypass_tray:
            return
        self.showNormal()
        if self.restore_geometry.isValid():
            self.setGeometry(self.restore_geometry)
        if self.restore_maximized:
            self.showMaximized()

    def hotkey_note(self) -> str:
        return (
            "Ctrl + Alt + H 可暫停或繼續相機。"
            if self.hotkey_available
            else "可從控制台或系統匣啟動與暫停相機。"
        )

    def prepare_window_preview(self) -> WindowPreview:
        from .window_preview import WindowPreview

        if self.window_preview is None:
            self.window_preview = WindowPreview(self)
            self.window_preview.frame_ready.connect(self._set_window_frame)
            self.window_preview.status_changed.connect(self.preview.set_window_status)
            self.window_preview.title_changed.connect(self.preview.set_window_title)
        return self.window_preview

    def toggle_camera(self) -> None:
        if self.mode == "live":
            self.stop_camera()
            self.detail.setText(self.hotkey_note())
            return
        if self.tracker is not None and self.tracker.isRunning():
            self.detail.setText("等待相機釋放後再試。")
            return
        from .tracking import CameraTracker

        self.engine.reset()
        self.effects.clear()
        self.sequence = -1
        self.last_seen = 0.0
        self.last_hand_count = -1
        self.frame_rate.clear()
        self.last_readout = 0.0
        self.tracker = CameraTracker(camera_index=self.config.camera_index)
        self.prepare_window_preview()
        self.next_preview = 0.0
        self._set_mode("live")
        self.position_overlay()
        self.preview.clear()
        self.detail.setText(self.hotkey_note())
        self.tracker.start()
        self.camera_enabled_once = True

    def demo_pointer(self, x: float, y: float) -> None:
        self.pointer = (x, y)
        self.effects.event("track", x, y, 0)
        self.stage.update()

    def dispatch_demo_event(self, kind: str, x: float, y: float, value: float) -> None:
        self.effects.event(kind, x, y, value)
        self.stage.update()

    def demo_command(self, kind: str) -> None:
        if self.mode != "demo":
            return
        if kind == "cast":
            self.effects.event("cast", *self.pointer, 0)
            if self.sound:
                QApplication.beep()
        else:
            self.stage.command(kind)
        self.stage.setFocus()

    def dispatch_live(self, event: Event) -> None:
        kind: str = event.kind
        key = (
            kind.split("_", maxsplit=1)[0]
            if kind.startswith(("drag_", "resize_"))
            else kind
        )
        mapped = self.config.gestures.get(key, key)
        if mapped == "off" or (
            kind == "charge" and self.config.gestures["cast"] == "off"
        ):
            return
        binding = self.config.skills.get("cast" if kind == "charge" else kind)
        style = binding.effect if binding else None
        if kind == "charge" and style == "none":
            return
        self.effects.event(kind, event.x, event.y, event.value, effect=style)
        if kind in SWIPES and style in ("amber", "ice"):
            self.effects.pulse(event.x, event.y, style)
        gesture_sound = (
            binding.sound if binding and binding.sound is not None else kind == "cast"
        )
        if kind in (*SWIPES, "cast") and self.sound and gesture_sound:
            QApplication.beep()
        if binding and binding.shortcut and kind != "charge":
            result = send_shortcut(binding.shortcut)
            self.detail.setText(result.message)
            return
        if kind in SWIPES:
            kind = mapped
        if kind in SWIPES or key in {"drag", "resize"}:
            result = self.native.handle(kind, event.x, event.y, event.value)
            if kind in SWIPES or kind.endswith("_start"):
                self.detail.setText(
                    ACTIONS[mapped] if result.applied else result.message
                )

    def tick(self) -> None:
        if self.diagnostics is not None:
            result = self.diagnostics.finish(
                perf_counter(), self.mode == "live", self.hotkey_available
            )
            if result is not None:
                print(result, file=sys.stderr)
        if self.mode == "demo":
            needs_painting = bool(
                self.effects.trail or self.effects.bursts or self.effects.charge
            )
            if not self.stage.hasFocus():
                self.charge_started = None
                self.effects.charge = 0
            if self.charge_started is not None:
                self.effects.event(
                    "charge",
                    *self.pointer,
                    min(1, (monotonic() - self.charge_started) / 1.2),
                )
            if needs_painting or self.charge_started is not None:
                self.stage.update()
        if self.mode != "live" or self.tracker is None:
            return
        self._poll_camera()
        if self.mode == "live":
            self._poll_window_preview()
        if (
            self.mode == "live"
            and self.overlay_positioned
            and (
                self.effects.cursor is not None
                or self.effects.trail
                or self.effects.bursts
            )
        ):
            if not self.overlay.isVisible():
                self.overlay.show()
            self.overlay.update()
        elif self.overlay.isVisible():
            self.overlay.hide()

    def _poll_window_preview(self) -> None:
        preview = self.window_preview
        if preview is None:
            return
        if not self.isVisible() or self.isMinimized():
            if self.preview_active:
                preview.stop()
                self.preview_active = False
                self.preview.clear()
            return
        now = monotonic()
        if not self.preview_active or now >= self.next_preview:
            self.preview_active = True
            self.next_preview = now + 0.25
            preview.refresh(self.native.active_hwnd)

    def _set_window_frame(self, frame: QImage) -> None:
        self.preview.set_window_frame(frame)
        if self.diagnostics is not None:
            self.diagnostics.pip(
                perf_counter(),
                not frame.isNull() and self.isVisible() and not self.isMinimized(),
            )

    def _poll_camera(self) -> None:
        tracker = self.tracker
        if tracker is None:
            return
        if tracker.error:
            error = tracker.error
            if self.diagnostics is not None:
                self.diagnostics.camera_errors += 1
            self.stop_camera()
            self.detail.setText(error)
            return
        sample = tracker.latest()
        now = monotonic()
        if (
            sample is not None
            and sample.sequence != self.sequence
            and now - sample.timestamp < 0.45
        ):
            self.sequence = sample.sequence
            if sample.image.isNull():
                self._reset_drawing_commands()
                self.preview.drawing.break_stroke()
                self.preview.set_camera_frame(QImage(), "無法讀取相機")
                self.frame_rate.clear()
                self.last_readout = 0.0
                self.stage_note.setText("等待相機訊號恢復。")
                if self.diagnostics is not None:
                    self.diagnostics.camera_empty_frames += 1
                    self.diagnostics.last_camera = None
            else:
                self._accept_camera_frame(sample, now)
            self.last_seen = now
            count = len(sample.hands)
            if count != self.last_hand_count:
                self.status.setText(
                    f"●  偵測到 {count} 隻手" if count else "●  等待手勢"
                )
                self.last_hand_count = count
            drawing = self.preview.drawing
            if sample.image.isNull():
                self.engine.reset()
                self.native.reset()
                self.effects.clear()
                return
            if self._handle_drawing_command(sample):
                return
            if drawing.recording:
                drawing.update(sample.hands, sample.timestamp)
                if not drawing.recording:
                    self._drawing_changed()
                    self.path_controls.refresh()
            else:
                for event in self.engine.update(sample.hands, sample.timestamp):
                    self.dispatch_live(event)
            if count == 0:
                self.effects.cursor = None
                self.effects.charge = 0.0
            return
        if self.last_seen and now - self.last_seen >= 0.45:
            self._reset_drawing_commands()
            self.preview.drawing.break_stroke()
            self.engine.reset()
            self.native.reset()
            self.effects.clear()
            self.last_seen = 0.0
            self.last_hand_count = -1
            self.frame_rate.clear()
            self.last_readout = 0.0
            self.preview.set_camera_frame(QImage(), "等待訊號…")
            self.status.setText("●  訊號暫停")
            self.stage_note.setText("等待相機訊號恢復。")

    def _reset_drawing_commands(self) -> None:
        self.drawing_gestures.reset()
        self.dismiss_gesture.reset()
        self.dismiss_phase = "idle"
        self.command_active = False
        self.command_message = ""
        self.command_message_until = 0.0
        self.preview.set_drawing_hint("", 0.0)

    def _handle_drawing_command(self, sample: CameraSample) -> bool:
        drawing = self.preview.drawing
        if self.dismiss_test:
            state_x = self.dismiss_gesture.update(sample.hands, sample.timestamp)
            self.dismiss_phase = state_x.phase
            if state_x.fired:
                self.path_controls.clear()
                self.dismiss_count += 1
                self.command_message = "收到「不要」：已清除筆跡"
                self.command_message_until = sample.timestamp + 1.5
            if sample.timestamp < self.command_message_until:
                self.preview.set_drawing_hint(self.command_message, 1.0)
            elif state_x.phase == "armed":
                self.preview.set_drawing_hint(
                    "已看到 X，現在用同一隻手朝鏡頭推", state_x.progress
                )
            else:
                self.preview.set_drawing_hint("單手食指畫 X → 同手朝鏡頭推", 0.0)
            if state_x.phase in ("armed", "fired"):
                drawing.break_stroke()
            # In this isolated test, only the index path and dismissal run.
            return state_x.phase in ("armed", "fired") or not drawing.recording
        if not (drawing.recording or drawing.strokes or self.command_active):
            if sample.timestamp >= self.command_message_until:
                self.preview.set_drawing_hint("", 0.0)
            return False
        state = self.drawing_gestures.update(sample.hands, sample.timestamp)
        if state.suppress_drawing and not self.command_active:
            drawing.break_stroke()
            self.engine.reset()
            self.native.reset()
            self.effects.clear()
        self.command_active = state.suppress_drawing
        if state.action == "fill":
            filled = self.path_controls.fill_completed_strokes()
            self.command_message = "已轉成面" if filled else "請先畫出三個不共線的點"
        elif state.action == "clear":
            self.path_controls.clear()
            self.command_message = "已清除全部筆跡"
        if state.action:
            self.command_message_until = sample.timestamp + 1.3
        if state.candidate and state.progress < 1:
            hint = (
                "保持比讚以轉成面"
                if state.candidate == "fill"
                else "保持雙拳以清除筆跡"
            )
            self.preview.set_drawing_hint(hint, state.progress)
        elif sample.timestamp < self.command_message_until:
            self.preview.set_drawing_hint(self.command_message, 1.0)
        else:
            self.preview.set_drawing_hint("", 0.0)
        return state.suppress_drawing

    def _drawing_changed(self) -> None:
        self.voice_clear_deadline = 0.0
        if self.was_recording != self.preview.drawing.recording:
            self.was_recording = self.preview.drawing.recording
            self._reset_drawing_commands()
        self.engine.reset()
        self.native.reset()
        self.effects.clear()
        self.preview.update()
        if self.preview.drawing.limit_reached:
            self.detail.setText("已達筆跡容量。請儲存後清除筆跡再繼續。")

    def _show_voice_status(self, message: str, duration: float = 2.0) -> None:
        self.detail.setText(message)
        self.command_message = message
        self.command_message_until = monotonic() + duration
        self.preview.set_drawing_hint(message, 1.0)

    def _toggle_voice(self, enabled: bool) -> None:
        self.voice_clear_deadline = 0.0
        if not enabled:
            if self.diagnostics is not None:
                self.diagnostics.voice_listening = False
            if self.voice_listener is not None:
                self.voice_action.setEnabled(False)
                self.voice_listener.stop()
            self.voice_action.setText("啟用語音控制")
            return
        if self.mode != "live" or self.dismiss_test or self.voice_listener is not None:
            self.voice_action.setChecked(False)
            return
        listener = VoiceListener()
        self.voice_listener = listener
        listener.command.connect(self._voice_command)
        listener.problem.connect(self._voice_problem)
        listener.ready.connect(self._voice_ready)
        listener.finished.connect(self._voice_finished)
        self.voice_action.setText("正在開啟麥克風…")
        listener.start()

    def _voice_ready(self) -> None:
        if (
            self.sender() is not self.voice_listener
            or not self.voice_action.isChecked()
        ):
            return
        assert self.voice_listener is not None
        language = self.voice_listener.language
        if self.diagnostics is not None:
            self.diagnostics.voice_listening = True
            self.diagnostics.voice_language = language
        self.voice_action.setText(f"語音聆聽中（{language}）")
        if language.lower().startswith("en"):
            self.voice_help.setText(
                "Start drawing · New stroke · Stop drawing · Fill shape · Clear canvas"
            )
            self._show_voice_status("語音已開啟，可說 Start drawing")
        else:
            self.voice_help.setText(
                "開始畫圖 · 另起一筆 · 停止畫圖 · 轉成面 · 清除筆跡"
            )
            self._show_voice_status("語音已開啟，可說「開始畫圖」")

    def _voice_problem(self, message: str) -> None:
        if self.sender() is self.voice_listener and self.voice_action.isChecked():
            self.voice_action.setChecked(False)
            self._show_voice_status(message)

    def _voice_finished(self) -> None:
        listener = self.voice_listener
        if listener is not None and self.sender() is listener:
            self.voice_listener = None
            self.voice_action.setChecked(False)
            self.voice_action.setText("啟用語音控制")
            self.voice_action.setEnabled(self.mode == "live" and not self.dismiss_test)
            listener.deleteLater()

    def _voice_command(self, command: str) -> None:
        if self.mode != "live" or not self.voice_action.isChecked():
            return
        if self.sender() is not None and self.sender() is not self.voice_listener:
            return
        controls = self.path_controls
        drawing = self.preview.drawing
        now = monotonic()
        pending_clear = now < self.voice_clear_deadline
        self.voice_clear_deadline = 0.0
        if command in ("start", "stop"):
            if drawing.recording != (command == "start"):
                controls.toggle()
            if command == "start" and not drawing.recording:
                self._show_voice_status("已達筆跡容量，請先儲存或清除")
                return
            message = "已開始畫圖" if drawing.recording else "已停止畫圖"
        elif command == "new" and drawing.recording:
            controls.new_stroke()
            message = "已另起一筆"
        elif command == "fill":
            message = (
                "已轉成面"
                if controls.fill_completed_strokes()
                else "請先畫出三個不共線的點"
            )
        elif command == "clear":
            if not drawing.strokes:
                self._show_voice_status("畫布上沒有筆跡")
                return
            self.voice_clear_deadline = now + 5.0
            english = (
                self.voice_listener
                and self.voice_listener.language.lower().startswith("en")
            )
            prompt = (
                "請在 5 秒內說 Confirm clear"
                if english
                else "請在 5 秒內說「確認清除」"
            )
            self._show_voice_status(prompt, 5.0)
            return
        elif command == "confirm_clear" and pending_clear:
            controls.clear()
            message = "已清除全部筆跡"
        elif command == "cancel" and pending_clear:
            message = "已取消清除"
        else:
            return
        self._show_voice_status(message)

    def _accept_camera_frame(self, sample: CameraSample, now: float) -> None:
        observed_at = perf_counter()
        visible = self.isVisible() and not self.isMinimized()
        if visible:
            self.preview.set_camera_frame(sample.image, hands=sample.hands)
        sample_rate = self.frame_rate.record(observed_at)
        if self.diagnostics is not None:
            self.diagnostics.camera(
                observed_at,
                sample.valid_sequence,
                sample.capture_sequence,
                sample.image.width(),
                sample.image.height(),
                tuple(hand.pose for hand in sample.hands),
                visible,
            )
        if sample_rate is None:
            self.stage_note.setText("正在量測辨識速率…")
        elif now - self.last_readout >= 0.3:
            pose_names = {
                "open": "張手",
                "pinch": "捏合",
                "fist": "握拳",
                "thumbs_up": "比讚",
                "other": "辨識中",
            }
            poses = "、".join(pose_names[hand.pose] for hand in sample.hands)
            self.stage_note.setText(
                f"辨識 {sample_rate:.1f} FPS  ·  {poses or '等待手勢'}"
            )
            self.last_readout = now


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PalmStage 手勢控制台")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="直接開啟相機關閉的示範舞台")
    mode.add_argument("--live", action="store_true", help="啟動相機及操作視窗即時預覽")
    parser.add_argument(
        "--pin", action="store_true", help="即時模式下將預覽控制台保持置頂"
    )
    parser.add_argument("--config", type=Path, default=ROOT / "settings.json")
    parser.add_argument("--diagnostics", type=Path, help="輸出前 15 秒的統計 JSON")
    parser.add_argument(
        "--voice", action="store_true", help="即時模式中開啟本機語音繪圖指令"
    )
    parser.add_argument(
        "--camera-main", action="store_true", help="在主畫面放大顯示相機與手部骨架"
    )
    parser.add_argument(
        "--fullscreen",
        action="store_true",
        help="以全螢幕開啟即時預覽（需加上 --live）",
    )
    parser.add_argument(
        "--test-dismiss", action="store_true", help="全螢幕單測單手畫 X 再前推清除筆跡"
    )
    arguments = parser.parse_args(argv)
    if arguments.test_dismiss:
        if arguments.demo or arguments.voice:
            parser.error(
                "--test-dismiss 使用真實相機單測手勢，不能搭配 --demo 或 --voice"
            )
        arguments.live = arguments.camera_main = arguments.fullscreen = True
    if arguments.fullscreen and not arguments.live:
        parser.error("--fullscreen 需要搭配 --live")
    if arguments.voice and not arguments.live:
        parser.error("--voice 需要搭配 --live")
    enable_dpi_awareness()
    app = QApplication([])
    app.setApplicationName("PalmStage")
    app.setQuitOnLastWindowClosed(False)
    config, message = Config.read(arguments.config)
    diagnostics = Diagnostics(arguments.diagnostics) if arguments.diagnostics else None
    panel = Panel(config, message, NativeController(), diagnostics)
    panel.dismiss_test = arguments.test_dismiss
    panel.set_camera_main(arguments.camera_main)
    if arguments.fullscreen:
        panel.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    panel.pin_preview.setChecked(arguments.pin)
    hotkey = Hotkey(panel.hotkey_action)
    app.installNativeEventFilter(hotkey)
    panel.hotkey_available = hotkey.register()
    if not panel.hotkey_available:
        panel.detail.setText(
            message or "Ctrl + Alt + H 無法註冊，請使用控制台或系統匣。"
        )
        # A preserved drawing session may temporarily own the global shortcut.
        retry_hotkey = QTimer(panel)
        retry_hotkey.setInterval(3000)

        def retry_registration() -> None:
            if hotkey.register():
                panel.hotkey_available = True
                retry_hotkey.stop()

        retry_hotkey.timeout.connect(retry_registration)
        retry_hotkey.start()
    app.aboutToQuit.connect(hotkey.close)
    app.aboutToQuit.connect(panel.shutdown)
    if arguments.live:
        panel.prepare_window_preview().remember_foreground()
    panel.show()
    if arguments.demo:
        panel.toggle_demo()
    elif arguments.live:

        def start_live() -> None:
            panel.toggle_camera()
            if (
                panel.dismiss_test
                and panel.mode == "live"
                and not panel.preview.drawing.recording
            ):
                panel.path_controls.record.trigger()
            if arguments.fullscreen:
                panel.set_immersive(True)
            if arguments.voice:
                panel.voice_action.setChecked(True)

        QTimer.singleShot(0, start_live)
    return app.exec()
