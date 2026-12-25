import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from iptv_manager.domain import MediaItem
from iptv_manager.media import (
    LocalScanner,
    MediaInfo,
    MediaValidationError,
    MediaValidator,
    ensure_audio_track,
)

PROBE = {
    "format": {"duration": "12.5", "size": "1000"},
    "streams": [
        {"codec_type": "video", "codec_name": "h264", "width": 640, "height": 360}
    ],
}


def completed(stdout: str = "", stderr: str = "", code: int = 0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def test_inspect_parses_ffprobe():
    runner = Mock(return_value=completed(json.dumps(PROBE)))
    info = MediaValidator(runner=runner).inspect(Path("/film.mp4"))
    assert info == MediaInfo(duration=12.5, size=1000, has_audio=False, video_codec="h264")
    entries = runner.call_args.args[0][runner.call_args.args[0].index("-show_entries") + 1]
    assert entries == "format=duration,size:stream=codec_type,codec_name"


def test_inspect_detects_audio_codec():
    data = PROBE | {"streams": [*PROBE["streams"], {"codec_type": "audio", "codec_name": "aac"}]}
    runner = Mock(return_value=completed(json.dumps(data)))
    info = MediaValidator(runner=runner).inspect(Path("/film.mp4"))
    assert info.has_audio is True
    assert info.audio_codec == "aac"


def test_inspect_detects_audio():
    data = PROBE | {"streams": [*PROBE["streams"], {"codec_type": "audio"}]}
    runner = Mock(return_value=completed(json.dumps(data)))
    assert MediaValidator(runner=runner).inspect(Path("/film.mp4")).has_audio


@pytest.mark.parametrize(
    "data,message",
    [
        ({"format": {"duration": "12", "size": "1"}, "streams": []}, "no video"),
        (
            {
                "format": {"duration": "0", "size": "1"},
                "streams": [{"codec_type": "video"}],
            },
            "positive",
        ),
    ],
)
def test_inspect_rejects_invalid_metadata(data, message):
    runner = Mock(return_value=completed(json.dumps(data)))
    with pytest.raises(MediaValidationError, match=message):
        MediaValidator(runner=runner).inspect(Path("/bad.mp4"))


def test_inspect_reports_ffprobe_failure():
    runner = Mock(return_value=completed(stderr="bad container", code=1))
    with pytest.raises(MediaValidationError, match="bad container"):
        MediaValidator(runner=runner).inspect(Path("/bad.mp4"))


def test_validation_runs_short_decode():
    runner = Mock(
        side_effect=[completed(json.dumps(PROBE)), completed()]
    )
    MediaValidator(runner=runner).validate(Path("/film.mp4"))
    decode_command = runner.call_args_list[1].args[0]
    assert decode_command[:5] == ["ffmpeg", "-v", "error", "-xerror", "-i"]
    assert "-t" in decode_command
    assert "2" in decode_command


def test_validation_rejects_decode_error():
    runner = Mock(
        side_effect=[
            completed(json.dumps(PROBE)),
            completed(stderr="bad data", code=1),
        ]
    )
    with pytest.raises(MediaValidationError, match="decode"):
        MediaValidator(runner=runner).validate(Path("/bad.mp4"))


def test_local_scanner_ignores_hidden_and_unsupported(tmp_path):
    (tmp_path / "film.mp4").touch()
    (tmp_path / "notes.txt").touch()
    (tmp_path / ".hidden.mp4").touch()
    validator = Mock()
    validator.validate.return_value = MediaInfo(duration=10, size=0, has_audio=True)

    items = LocalScanner(validator).scan("my", tmp_path)

    assert [media.title for media in items] == ["film"]
    assert items[0].origin == "local"
    assert items[0].channel == "my"


def test_local_scanner_records_invalid_file_without_modifying_it(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_text("not a video")
    validator = Mock()
    validator.validate.side_effect = MediaValidationError("broken")
    scanner = LocalScanner(validator)

    assert scanner.scan("my", tmp_path) == []
    assert scanner.errors == [(broken, "broken")]
    assert broken.read_text() == "not a video"


def test_existing_audio_requires_no_normalization(tmp_path):
    item = MediaItem("film", "my", "Film", tmp_path / "film.mkv", 5, "local")
    runner = Mock()
    assert ensure_audio_track(item, tmp_path / "normalized", runner=runner) == item
    runner.assert_not_called()


def test_silent_media_gets_cached_audio_copy(tmp_path):
    item = MediaItem(
        "silent",
        "my",
        "Silent",
        tmp_path / "silent.mkv",
        5,
        "local",
        has_audio=False,
    )
    def normalize(command, **kwargs):
        Path(command[-1]).touch()
        return completed()
    runner = Mock(side_effect=normalize)

    result = ensure_audio_track(item, tmp_path / "normalized", runner=runner)

    assert result.has_audio is True
    assert result.path == tmp_path / "normalized" / "silent.mkv"
    assert "anullsrc=channel_layout=stereo:sample_rate=48000" in runner.call_args.args[0]
    assert item.path == tmp_path / "silent.mkv"


def test_audio_normalization_failure_is_reported(tmp_path):
    item = MediaItem(
        "silent",
        "my",
        "Silent",
        tmp_path / "silent.mkv",
        5,
        "local",
        has_audio=False,
    )
    runner = Mock(return_value=completed(stderr="invalid video", code=1))
    with pytest.raises(MediaValidationError, match="invalid video"):
        ensure_audio_track(item, tmp_path / "normalized", runner=runner)


def test_real_generated_clip_when_ffmpeg_available(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg is not installed")
    clip = tmp_path / "clip.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440",
            "-t",
            "1",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-shortest",
            str(clip),
        ],
        check=True,
    )

    info = MediaValidator().validate(clip)
    assert 0.9 <= info.duration <= 1.2
    assert info.has_audio
