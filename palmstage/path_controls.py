"""Shared menu and keyboard actions for desktop and fullscreen air drawing."""

from collections.abc import Callable
from pathlib import Path

from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QFileDialog, QMenu, QPushButton, QWidget

from .airdraw import AirDrawing
from .ink_transition import InkAction


class PathControls:
    def __init__(
        self,
        panel: QWidget,
        drawing: AirDrawing,
        changed: Callable[[], None],
        message: Callable[[str], None],
        transition: Callable[[InkAction], None],
    ) -> None:
        self.drawing = drawing
        self._panel = panel
        self._changed = changed
        self._message = message
        self._transition = transition
        self._buttons: list[QPushButton] = []
        self.menu = QMenu(panel)
        self.menu.setToolTipsVisible(True)
        self.record = self.menu.addAction("開始記錄", self.toggle)
        self.record.setShortcut(QKeySequence("R"))
        panel.addAction(self.record)
        self.cut = self.menu.addAction("另起一筆", self.new_stroke)
        self.cut.setShortcut(QKeySequence("N"))
        panel.addAction(self.cut)
        self.menu.addSeparator()
        for name, field in (
            ("顯示點", "show_points"),
            ("顯示連線", "show_lines"),
            ("轉成面", "fill_faces"),
        ):
            action = self.menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(getattr(drawing, field))
            if field == "fill_faces":
                self.fill_action = action
                action.setToolTip("單手比讚停留 0.7 秒，將筆跡轉成半透明藍色面")
            else:
                action.setToolTip(
                    "金黃色取樣點" if field == "show_points" else "螢光粉紅連線"
                )
            action.toggled.connect(
                lambda checked, key=field: self.set_style(key, checked)
            )
        self.menu.addSeparator()
        self.save = self.menu.addAction("儲存路徑 JSON…", self.save_file)
        self.erase = self.menu.addAction("清除全部筆跡", self.clear)
        self.erase.setToolTip("雙手同時握拳 1.2 秒，清除全部筆跡")
        self.menu.addSeparator()
        self.menu.addAction("比讚 0.7 秒轉面 · 雙拳 1.2 秒清除").setEnabled(False)
        self.menu.aboutToShow.connect(self.refresh)
        self.active = False
        self.refresh()

    def button(self, parent: QWidget) -> QPushButton:
        button = QPushButton("空中繪圖", parent)
        button.setToolTip("R 開始或停止記錄，N 另起一筆")
        button.setMenu(self.menu)
        self._buttons.append(button)
        return button

    def refresh(self) -> None:
        recording = self.drawing.recording
        self.record.setEnabled(self.active)
        self.record.setText("停止記錄" if recording else "開始記錄")
        self.cut.setEnabled(recording)
        has_points = bool(self.drawing.strokes)
        self.save.setEnabled(has_points)
        self.erase.setEnabled(has_points)
        for button in self._buttons:
            button.setText("● 記錄中" if recording else "空中繪圖")

    def toggle(self) -> None:
        if not self.active:
            return
        if self.drawing.recording:
            self.drawing.stop()
        else:
            self.drawing.start()
        self._changed()
        self.refresh()

    def new_stroke(self) -> None:
        self.drawing.break_stroke()
        self._changed()

    def set_style(self, field: str, checked: bool) -> None:
        setattr(self.drawing, field, checked)
        if field == "fill_faces" and checked:
            self._transition("fill")
        self._changed()

    def clear(self) -> None:
        self._transition("clear")
        self.drawing.clear()
        self.refresh()
        self._changed()

    def fill_completed_strokes(self) -> bool:
        self.drawing.break_stroke()
        if not self.drawing.filled_faces:
            return False
        if self.fill_action.isChecked():
            self._transition("fill")
        else:
            self.fill_action.setChecked(True)
        self.refresh()
        self._changed()
        return True

    def save_file(self) -> None:
        if self.drawing.recording:
            self.toggle()
        filename, _ = QFileDialog.getSaveFileName(
            self._panel, "儲存空中路徑", "PalmStage-path.json", "JSON (*.json)"
        )
        if not filename:
            return
        try:
            self.drawing.write_json(Path(filename))
        except (OSError, ValueError) as error:
            self._message(f"無法儲存路徑（{error}）")
        else:
            self._message(f"已儲存路徑至 {filename}")
