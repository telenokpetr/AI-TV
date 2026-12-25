import json
import re
import shutil
import subprocess

import pytest

from iptv_manager.domain import MediaItem
from iptv_manager.media import MediaValidator
from iptv_manager.normalization import MediaNormalizer

pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="FFmpeg is not installed",
)


def test_real_h264_audio_is_normalized_to_ebu_target(tmp_path):
    source = tmp_path / "loud.mkv"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25",
        "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000",
        "-t", "8", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(source),
    ], check=True)
    validator = MediaValidator()
    item = MediaItem("loud", "my", "Loud", source, 8, "local")

    result = MediaNormalizer(tmp_path / "normalized", validator, timeout=120).ensure(item)

    assert result.path != source
    assert source.is_file()
    assert validator.inspect(result.path).video_codec == "h264"
    probe = subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,sample_rate,channels", "-of", "json", str(result.path),
    ], check=True, capture_output=True, text=True)
    audio = json.loads(probe.stdout)["streams"][0]
    assert audio == {"codec_name": "aac", "sample_rate": "48000", "channels": 2}
    measured = subprocess.run([
        "ffmpeg", "-hide_banner", "-nostats", "-i", str(result.path), "-map", "0:a:0",
        "-af", "loudnorm=I=-23:TP=-1:LRA=11:print_format=json", "-f", "null", "-",
    ], check=True, capture_output=True, text=True)
    matches = re.findall(r'\{\s*"input_i".*?\}', measured.stderr, re.DOTALL)
    loudness = json.loads(matches[-1])
    assert -24.0 <= float(loudness["input_i"]) <= -22.0
    assert float(loudness["input_tp"]) <= 0.2
