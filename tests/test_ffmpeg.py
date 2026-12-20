from pathlib import Path

import pytest

from iptv_manager.domain import ScheduleEntry
from iptv_manager.ffmpeg import FFmpegCommandBuilder, build_ffconcat


def test_ffconcat_contains_offsets_and_escaped_path():
    entry = ScheduleEntry("a", "A", Path("/media/a'b.mkv"), 0, 30, 12)

    text = build_ffconcat([entry])

    assert text.startswith("ffconcat version 1.0")
    assert "inpoint 12.000" in text
    assert "outpoint 42.000" in text
    assert "a'\\''b.mkv" in text


def test_qsv_command_writes_realtime_h264_aac_mpegts_to_stdout(tmp_path):
    command = FFmpegCommandBuilder().build(tmp_path / "list.ffconcat", "qsv")

    assert "h264_qsv" in command
    assert "hwupload" in " ".join(command)
    assert command[-1] == "pipe:1"
    assert "-re" in command
    assert "aac" in command
    assert "mpegts" in command


def test_software_fallback_is_explicit(tmp_path):
    command = FFmpegCommandBuilder().build(tmp_path / "list.ffconcat", "software")

    assert "libx264" in command
    assert "h264_qsv" not in command
    assert "hwupload" not in " ".join(command)


def test_unknown_encoder_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="qsv or software"):
        FFmpegCommandBuilder().build(tmp_path / "list.ffconcat", "auto")


def test_slate_is_finite_and_has_audio():
    command = FFmpegCommandBuilder().slate("Kids", "software")

    assert "libx264" in command
    assert "anullsrc=channel_layout=stereo:sample_rate=48000" in command
    assert command[-1] == "pipe:1"
    assert command[command.index("-t") + 1] == "300"
