"""Offline Mandarin command recognition through Windows desktop System.Speech."""

from __future__ import annotations

import base64
import json
import os
import unicodedata
from binascii import Error as Base64Error
from pathlib import Path
from subprocess import CREATE_NO_WINDOW, DEVNULL, PIPE, Popen
from threading import Event, Lock
from typing import Literal

from PySide6.QtCore import QThread, Signal

VoiceCommand = Literal[
    "start", "stop", "new", "fill", "clear", "confirm_clear", "cancel"
]

PHRASES: dict[VoiceCommand, tuple[str, ...]] = {
    "start": ("開始畫圖", "開始畫線", "开始画图", "开始画线"),
    "stop": ("停止畫圖", "停止畫線", "停止画图", "停止画线"),
    "new": ("另起一筆", "新筆畫", "另起一笔", "新笔画"),
    "fill": ("轉成面", "填滿", "转成面", "填满"),
    "clear": ("清除筆跡", "清除畫布", "清除笔迹", "清除画布"),
    "confirm_clear": ("確認清除", "确认清除"),
    "cancel": ("取消",),
}

ENGLISH_PHRASES: dict[VoiceCommand, tuple[str, ...]] = {
    "start": ("start drawing",),
    "stop": ("stop drawing",),
    "new": ("new stroke",),
    "fill": ("fill shape",),
    "clear": ("clear canvas", "clear the canvas"),
    "confirm_clear": ("confirm clear",),
    "cancel": ("cancel",),
}

_SAFETY_COMMANDS: tuple[VoiceCommand, ...] = ("clear", "confirm_clear")


def _normalize(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).strip().rstrip("。.!！")
    return "".join(normalized.casefold().split())


_COMMANDS = {
    _normalize(phrase): command
    for phrases_by_command in (PHRASES, ENGLISH_PHRASES)
    for command, phrases in phrases_by_command.items()
    for phrase in phrases
}

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
function Send-Message([string] $kind, [string] $detail) {
    [Console]::WriteLine($kind + [char]9 + $detail)
    [Console]::Out.Flush()
}
function Test-ClearRequest($recognizer, $candidate, [string[]] $expected) {
    # The small command grammar can confidently guess a longer phrase from a prefix.
    # Independently verify the full destructive command with local dictation.
    $validator = $null
    $wave = [IO.MemoryStream]::new()
    try {
        $validator = [System.Speech.Recognition.SpeechRecognitionEngine]::new($recognizer)
        $validator.LoadGrammar([System.Speech.Recognition.DictationGrammar]::new())
        $candidate.Audio.WriteToWaveStream($wave)
        $wave.Position = 0
        $validator.SetInputToWaveStream($wave)
        $dictated = $validator.Recognize()
        if ($null -eq $dictated -or $dictated.Confidence -lt 0.45) { return $false }
        $normalized = $dictated.Text.ToLowerInvariant() -replace '[\s。.!！]', ''
        return $expected -contains $normalized
    } catch {
        return $false
    } finally {
        if ($null -ne $validator) { $validator.Dispose() }
        $wave.Dispose()
    }
}
try {
    Add-Type -AssemblyName System.Speech
    $recognized = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers()
    $selected = $null
    foreach ($culture in @('zh-TW', 'zh-CN')) {
        $selected = $recognized | Where-Object { $_.Culture.Name -eq $culture } | Select-Object -First 1
        if ($null -ne $selected) { break }
    }
    if ($null -eq $selected) {
        $selected = $recognized | Where-Object { $_.Culture.Name -like 'en-*' } | Select-Object -First 1
    }
    if ($null -eq $selected) {
        Send-Message 'problem' 'recognizer'
        exit 2
    }
    $engine = [System.Speech.Recognition.SpeechRecognitionEngine]::new($selected)
    try {
        $grammar = ConvertFrom-Json -InputObject $env:PALMSTAGE_LOCAL_VOICE_GRAMMAR
        $phrases = if ($selected.Culture.Name -like 'en-*') { $grammar.english } else { $grammar.mandarin }
        $clearPhrases = @($phrases.clear | ForEach-Object { $_ -replace '\s+', '' })
        $confirmPhrases = @($phrases.confirm | ForEach-Object { $_ -replace '\s+', '' })
        $choices = [System.Speech.Recognition.Choices]::new()
        $choices.Add([string[]] @($phrases.commands + $phrases.reject))
        $builder = [System.Speech.Recognition.GrammarBuilder]::new()
        $builder.Culture = $selected.Culture
        $builder.Append($choices)
        $engine.LoadGrammar([System.Speech.Recognition.Grammar]::new($builder))
        # Dictation absorbs unrelated or negated utterances before a short
        # command grammar can match only their suffix. The parser still
        # accepts an exact command and independently verifies clear actions.
        $dictation = [System.Speech.Recognition.DictationGrammar]::new()
        $engine.LoadGrammar($dictation)
        $engine.EndSilenceTimeout = [TimeSpan]::FromMilliseconds(450)
        $engine.EndSilenceTimeoutAmbiguous = [TimeSpan]::FromMilliseconds(650)
        if ($env:PALMSTAGE_LOCAL_VOICE_WAVE) {
            $engine.SetInputToWaveFile($env:PALMSTAGE_LOCAL_VOICE_WAVE)
        } else {
            try {
                $engine.SetInputToDefaultAudioDevice()
            } catch {
                Send-Message 'problem' 'microphone'
                exit 3
            }
        }
        Send-Message 'ready' $selected.Culture.Name
        while ($true) {
            $result = $engine.Recognize([TimeSpan]::FromSeconds(1))
            if ($null -ne $result -and $result.Confidence -ge 0.70) {
                $normalized = $result.Text.ToLowerInvariant() -replace '\s+', ''
                $expected = @()
                if ($clearPhrases -contains $normalized) { $expected = $clearPhrases }
                if ($confirmPhrases -contains $normalized) { $expected = $confirmPhrases }
                if ($expected.Count -eq 0 -or (Test-ClearRequest $selected $result $expected)) {
                    $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($result.Text))
                    Send-Message 'result' $encoded
                }
            }
            if ($env:PALMSTAGE_LOCAL_VOICE_WAVE -and $engine.AudioState -eq 'Stopped') { break }
        }
    } finally {
        $engine.Dispose()
    }
} catch {
    Send-Message 'problem' 'runtime'
    exit 4
}
"""

_PROBLEMS = {
    "recognizer": "找不到 Windows 離線語音辨識器。請在 Windows 語言設定安裝中文或英文語音。",
    "microphone": "無法開啟預設麥克風。請檢查 Windows 音訊裝置與麥克風權限。",
    "runtime": "Windows 離線語音辨識無法啟動。",
}


def recognize_command(text: str) -> VoiceCommand | None:
    """Match one complete utterance to an explicit command."""
    return _COMMANDS.get(_normalize(text))


def _launch(*, wave_path: Path | None = None) -> Popen[str]:
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    powershell = windows / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    encoded_script = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode("ascii")
    env = os.environ.copy()
    env["PALMSTAGE_LOCAL_VOICE_GRAMMAR"] = json.dumps(
        {
            "mandarin": {
                "commands": [
                    phrase for phrases in PHRASES.values() for phrase in phrases
                ],
                "clear": PHRASES["clear"],
                "confirm": PHRASES["confirm_clear"],
                "reject": (
                    "清除",
                    "清除筆",
                    "清除笔",
                    "清除畫",
                    "清除画",
                    "確認",
                    "确认",
                    *(
                        prefix + phrase
                        for prefix in ("不要", "請勿", "请勿", "不用", "不想")
                        for command in _SAFETY_COMMANDS
                        for phrase in PHRASES[command]
                    ),
                ),
            },
            "english": {
                "commands": [
                    phrase for phrases in ENGLISH_PHRASES.values() for phrase in phrases
                ],
                "clear": ENGLISH_PHRASES["clear"],
                "confirm": ENGLISH_PHRASES["confirm_clear"],
                "reject": (
                    "clear",
                    "clear the",
                    "clear all",
                    "confirm",
                    *(
                        prefix + phrase
                        for prefix in ("do not ", "don't ", "never ", "please do not ")
                        for command in _SAFETY_COMMANDS
                        for phrase in ENGLISH_PHRASES[command]
                    ),
                ),
            },
        },
        ensure_ascii=False,
    )
    env.pop("PALMSTAGE_LOCAL_VOICE_WAVE", None)
    if wave_path is not None:
        env["PALMSTAGE_LOCAL_VOICE_WAVE"] = str(wave_path)
    return Popen(
        [
            str(powershell),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            encoded_script,
        ],
        stdin=DEVNULL,
        stdout=PIPE,
        stderr=DEVNULL,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )


class VoiceListener(QThread):
    """Own one Windows speech recognizer process and its microphone input."""

    ready = Signal()
    command = Signal(str)
    problem = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.language = ""
        self._stopping = Event()
        self._lock = Lock()
        self._process: Popen[str] | None = None

    def stop(self) -> None:
        self._stopping.set()
        with self._lock:
            if self._process is not None:
                self._terminate(self._process)

    @staticmethod
    def _terminate(process: Popen[str]) -> None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass

    def run(self) -> None:
        if self._stopping.is_set():
            return
        try:
            process = _launch()
        except OSError:
            if not self._stopping.is_set():
                self.problem.emit(_PROBLEMS["runtime"])
            return
        with self._lock:
            self._process = process
            if self._stopping.is_set():
                self._terminate(process)

        try:
            output = process.stdout
            assert output is not None
            for line in output:
                if self._stopping.is_set():
                    return
                kind, _, value = line.rstrip("\r\n").partition("\t")
                if kind == "ready":
                    self.language = value
                    self.ready.emit()
                elif kind == "result":
                    try:
                        phrase = base64.b64decode(value, validate=True).decode("utf-8")
                    except (Base64Error, UnicodeDecodeError):
                        continue
                    command = recognize_command(phrase)
                    if command is not None:
                        self.command.emit(command)
                elif kind == "problem":
                    self.problem.emit(_PROBLEMS.get(value, _PROBLEMS["runtime"]))
                    return
            if not self._stopping.is_set():
                self.problem.emit("Windows 離線語音辨識已中止。")
        finally:
            self._terminate(process)
            process.wait()
            if process.stdout is not None:
                process.stdout.close()
            with self._lock:
                self._process = None
