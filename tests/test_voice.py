import base64
from io import StringIO
from unittest.mock import Mock

import pytest

from palmstage import voice


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (" 開始 畫圖。 ", "start"),
        ("开始画线", "start"),
        ("停止畫圖", "stop"),
        ("另起一笔", "new"),
        ("轉成面", "fill"),
        ("清除筆跡", "clear"),
        ("確認清除", "confirm_clear"),
        ("确认清除", "confirm_clear"),
        ("取消", "cancel"),
        ("Start drawing!", "start"),
        ("stop drawing", "stop"),
        ("NEW STROKE", "new"),
        ("fill shape", "fill"),
        ("clear the canvas", "clear"),
        ("confirm clear", "confirm_clear"),
        ("cancel", "cancel"),
        ("清除", None),
        ("clear", None),
        ("不要清除筆跡", None),
        ("不要確認清除", None),
        ("don't clear the canvas", None),
        ("never confirm clear", None),
        ("開始畫圖然後停止畫圖", None),
    ],
)
def test_complete_utterance_matches_a_single_command(
    text: str, expected: voice.VoiceCommand | None
) -> None:
    assert voice.recognize_command(text) == expected


def test_worker_ignores_partial_results_and_releases_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    full = base64.b64encode("清除筆跡".encode()).decode()
    process = Mock(
        stdout=StringIO(
            f"ready\tzh-TW\npartial\t{full}\nresult\t%%%%\n"
            f"result\t{full}\nproblem\tmicrophone\n"
        )
    )
    monkeypatch.setattr(voice, "_launch", lambda: process)
    listener = voice.VoiceListener()
    ready: list[str] = []
    commands: list[str] = []
    problems: list[str] = []
    listener.ready.connect(lambda: ready.append(listener.language))
    listener.command.connect(commands.append)
    listener.problem.connect(problems.append)
    listener.run()
    assert ready == ["zh-TW"]
    assert commands == ["clear"]
    assert len(problems) == 1 and "麥克風" in problems[0]
    process.terminate.assert_called_once()
    process.wait.assert_called_once()
    assert process.stdout.closed


def test_explicit_stop_prevents_queued_commands_and_ends_own_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    encoded = base64.b64encode(b"clear canvas").decode()
    process = Mock(stdout=StringIO(f"ready\ten-US\nresult\t{encoded}\n"))
    monkeypatch.setattr(voice, "_launch", lambda: process)
    listener = voice.VoiceListener()
    command = Mock()
    problem = Mock()
    listener.command.connect(command)
    listener.problem.connect(problem)
    listener.ready.connect(listener.stop)
    listener.run()
    command.assert_not_called()
    problem.assert_not_called()
    assert process.terminate.call_count >= 1
    process.wait.assert_called_once()
