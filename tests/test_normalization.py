import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from iptv_manager.domain import MediaItem
from iptv_manager.media import MediaInfo, MediaValidationError
from iptv_manager.normalization import MediaNormalizer

LOUDNESS = json.dumps({
    "input_i": "-12.5", "input_tp": "0.5", "input_lra": "8.2",
    "input_thresh": "-22.5", "target_offset": "-0.2"
})


def completed(stderr="", code=0):
    return subprocess.CompletedProcess([], code, "", stderr)


def source(tmp_path, codec="av1", audio=True):
    path = tmp_path / "source.mkv"
    path.write_bytes(b"original")
    item = MediaItem("film", "my", "Film", path, 60, "local", has_audio=audio)
    return item, MediaInfo(60, 8, audio, codec)


def successful_runner():
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[-1] == "-":
            return completed(stderr="measurements\n" + LOUDNESS + "\n")
        Path(command[-1]).write_bytes(b"normalized")
        return completed()

    return Mock(side_effect=run), calls


def ready_validator():
    validator = Mock()
    validator.validate.return_value = MediaInfo(60, 10, True, "h264", "aac")
    validator.inspect.return_value = MediaInfo(60, 10, True, "h264", "aac")
    return validator


def test_av1_uses_qsv_and_two_pass_audio(tmp_path):
    item, info = source(tmp_path)
    runner, calls = successful_runner()
    normalizer = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner)

    result = normalizer.ensure(item, info)

    assert len(calls) == 2
    assert "-threads" in calls[0] and calls[0][calls[0].index("-threads") + 1] == "2"
    assert "-vn" in calls[0]
    output = calls[1]
    assert output[output.index("-c:v") + 1] == "h264_qsv"
    assert "h264_qsv" in output and "hwupload=extra_hw_frames=64" in " ".join(output)
    assert output[output.index("-filter_threads") + 1] == "1"
    audio_filter = output[output.index("-af") + 1]
    assert "I=-23:TP=-1:LRA=11" in audio_filter
    assert "measured_I=-12.5" in audio_filter
    assert "alimiter=limit=0.891250938" in audio_filter
    assert result.path.read_bytes() == b"normalized"
    assert item.path.read_bytes() == b"original"


def test_h264_copies_video_while_normalizing_audio(tmp_path):
    item, info = source(tmp_path, codec="h264")
    runner, calls = successful_runner()
    result = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner).ensure(item, info)

    output = calls[1]
    assert output[output.index("-c:v") + 1] == "copy"
    assert "h264_qsv" not in output
    assert result.has_audio is True


def test_silent_av1_adds_audio_without_loudness_pass(tmp_path):
    item, info = source(tmp_path, audio=False)
    runner, calls = successful_runner()
    MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner).ensure(item, info)

    assert len(calls) == 1
    output = calls[0]
    assert output[output.index("-map", output.index("-map") + 1) + 1] == "1:a:0"
    assert "-af" not in output
    assert "-shortest" in output


def test_matching_cache_skips_all_ffmpeg_runs(tmp_path):
    item, info = source(tmp_path)
    runner, calls = successful_runner()
    normalizer = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner)
    first = normalizer.ensure(item, info)
    runner.reset_mock()

    second = normalizer.ensure(item, info)

    assert second == first
    runner.assert_not_called()


def test_changed_source_invalidates_cache(tmp_path):
    item, info = source(tmp_path)
    runner, calls = successful_runner()
    normalizer = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner)
    normalizer.ensure(item, info)
    item.path.write_bytes(b"changed original")

    normalizer.ensure(item, info)

    assert len(calls) == 4
    assert item.path.read_bytes() == b"changed original"


def test_failed_output_removes_pending_and_preserves_original(tmp_path):
    item, info = source(tmp_path)

    def run(command, **kwargs):
        if command[-1] == "-":
            return completed(stderr=LOUDNESS)
        Path(command[-1]).write_bytes(b"broken")
        return completed(stderr="qsv failed", code=1)

    runner = Mock(side_effect=run)
    normalizer = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner)
    with pytest.raises(MediaValidationError, match="qsv failed"):
        normalizer.ensure(item, info)

    assert not (tmp_path / "normalized" / "film.pending.mkv").exists()
    assert item.path.read_bytes() == b"original"


def test_timeout_and_free_space_are_enforced(tmp_path, monkeypatch):
    item, info = source(tmp_path)
    runner = Mock(side_effect=subprocess.TimeoutExpired("ffmpeg", 1))
    normalizer = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner, timeout=1)
    with pytest.raises(MediaValidationError, match="timed out"):
        normalizer.ensure(item, info)

    runner.reset_mock()
    monkeypatch.setattr("iptv_manager.normalization.shutil.disk_usage", lambda path: type("Usage", (), {"free": 0})())
    normalizer = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner, min_free_bytes=1)
    with pytest.raises(MediaValidationError, match="insufficient free space"):
        normalizer.ensure(item, info)
    runner.assert_not_called()
