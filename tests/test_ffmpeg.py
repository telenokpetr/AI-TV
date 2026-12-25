import shutil
import subprocess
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
    assert "-q:v" in command
    assert "-global_quality" not in command


def test_qsv_slate_uses_supported_constant_quantizer():
    command = FFmpegCommandBuilder().slate("Kids", "qsv")

    assert "h264_qsv" in command
    assert "-q:v" in command
    assert "-global_quality" not in command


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

@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg is unavailable")
def test_slate_produces_transport_stream():
    command = FFmpegCommandBuilder().slate("kids", "software")
    command[command.index("-t") + 1] = "0.5"
    output = subprocess.run(command, capture_output=True, timeout=15, check=True).stdout
    assert len(output) >= 188 * 3
    assert all(output[offset] == 0x47 for offset in range(0, len(output), 188))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg unavailable")
def test_independent_decoders_preserve_frames_across_codecs(tmp_path):
    import json
    from iptv_manager.supervisor import TransportTracks
    streams = []
    for index, codec in enumerate(["libx264", "mpeg4"]):
        clip = tmp_path / f"{index}.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=128x72:rate=25", "-f", "lavfi", "-i",
                        "anullsrc=r=48000:cl=stereo", "-t", "1",
                        "-c:v", codec, "-c:a", "aac", str(clip)], check=True)
        entry = ScheduleEntry(str(index), str(index), clip, index, 1)
        result = subprocess.run(FFmpegCommandBuilder().play_entry(entry, 0, "software"),
                                capture_output=True, timeout=15, check=True)
        tracks = TransportTracks()
        tracks.feed(result.stdout)
        assert tracks.last["video"] is not None
        assert tracks.last["audio"] is not None
        streams.append(result.stdout)
    result = subprocess.run(["ffprobe", "-v", "quiet", "-f", "mpegts", "-count_frames",
                             "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames",
                             "-of", "json", "pipe:0"], input=b"".join(streams),
                            capture_output=True, timeout=10, check=True)
    assert int(json.loads(result.stdout)["streams"][0]["nb_read_frames"]) == 50
