import json
import math
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, replace
from pathlib import Path

from iptv_manager.domain import MediaItem
from iptv_manager.media import MediaInfo, MediaValidationError, MediaValidator

SCALE = "scale=w='min(iw,1920)':h='min(ih,1080)':force_original_aspect_ratio=decrease:force_divisible_by=2"
COMPRESSOR = "acompressor=threshold=-18dB:ratio=4:attack=20:release=250:makeup=1"
LIMITER = "alimiter=limit=0.891250938:attack=5:release=50:level=false"


@dataclass(frozen=True)
class Loudness:
    integrated: float
    true_peak: float
    loudness_range: float
    threshold: float
    offset: float


class MediaNormalizer:
    def __init__(self, cache_dir: Path, validator: MediaValidator, runner=subprocess.run,
                 timeout: int = 14400, min_free_bytes: int = 0):
        self.cache_dir = cache_dir
        self.validator = validator
        self.runner = runner
        self.timeout = timeout
        self.min_free_bytes = min_free_bytes

    def ensure(self, item: MediaItem, info: MediaInfo | None = None) -> MediaItem:
        info = info or self.validator.validate(item.path)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        output = self.cache_dir / f"{item.id}.mkv"
        metadata = self.cache_dir / f"{item.id}.normalization.json"
        signature = self._signature(item)
        if self._cache_valid(output, metadata, signature):
            return replace(item, path=output, has_audio=True)
        if shutil.disk_usage(self.cache_dir).free < self.min_free_bytes:
            raise MediaValidationError("insufficient free space for media normalization")

        pending = output.with_name(output.stem + ".pending.mkv")
        pending_metadata = metadata.with_name(metadata.name + ".pending")
        deadline = time.monotonic() + self.timeout
        try:
            loudness = None
            if info.has_audio:
                analysis = self._run(self._analysis_command(item.path), deadline)
                loudness = self._parse_loudness(analysis.stderr)
            self._run(self._output_command(item.path, pending, info, loudness), deadline)
            normalized = self.validator.validate(pending)
            if normalized.video_codec != "h264" or normalized.audio_codec != "aac" or not normalized.has_audio:
                raise MediaValidationError("normalized media must contain H264 video and AAC audio")
            pending.replace(output)
            pending_metadata.write_text(json.dumps(signature, sort_keys=True), encoding="utf-8")
            pending_metadata.replace(metadata)
            return replace(item, path=output, has_audio=True)
        except subprocess.TimeoutExpired as error:
            raise MediaValidationError("media normalization timed out") from error
        finally:
            pending.unlink(missing_ok=True)
            pending_metadata.unlink(missing_ok=True)

    def _run(self, command: list[str], deadline: float):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(command, self.timeout)
        result = self.runner(command, capture_output=True, text=True, timeout=remaining)
        if result.returncode:
            raise MediaValidationError(f"media normalization failed: {result.stderr.strip()}")
        return result

    def _cache_valid(self, output: Path, metadata: Path, signature: dict) -> bool:
        try:
            if not output.is_file() or json.loads(metadata.read_text(encoding="utf-8")) != signature:
                return False
            info = self.validator.inspect(output)
            return info.video_codec == "h264" and info.audio_codec == "aac" and info.has_audio
        except (OSError, ValueError, MediaValidationError, subprocess.TimeoutExpired):
            return False

    def _signature(self, item: MediaItem) -> dict:
        stat = item.path.stat()
        return {
            "algorithm": "h264-qsv-aac-ebu-r128-v1",
            "source": {"path": str(item.path.resolve()), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns},
            "video": {"codec": "h264", "q": 23, "preset": "medium", "gop": 50, "max_width": 1920, "max_height": 1080},
            "audio": {"codec": "aac", "bitrate": "128k", "rate": 48000, "channels": 2,
                      "integrated": -23, "true_peak": -1, "loudness_range": 11,
                      "compressor": COMPRESSOR, "limiter": LIMITER},
        }

    @staticmethod
    def _analysis_command(path: Path) -> list[str]:
        return ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info",
                "-threads", "2", "-i", str(path), "-map", "0:a:0", "-vn",
                "-filter_threads", "1", "-af", f"{COMPRESSOR},loudnorm=I=-23:TP=-1:LRA=11:print_format=json",
                "-f", "null", "-"]

    @staticmethod
    def _parse_loudness(stderr: str) -> Loudness | None:
        matches = re.findall(r'\{\s*"input_i".*?\}', stderr, re.DOTALL)
        if not matches:
            raise MediaValidationError("loudness analysis returned no measurements")
        data = json.loads(matches[-1])
        values = [float(data[key]) for key in
                  ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")]
        if not all(math.isfinite(value) for value in values):
            return None
        return Loudness(*values)

    @staticmethod
    def _audio_filter(loudness: Loudness | None) -> str:
        loudnorm = "loudnorm=I=-23:TP=-1:LRA=11"
        if loudness:
            loudnorm += (
                f":measured_I={loudness.integrated}:measured_TP={loudness.true_peak}"
                f":measured_LRA={loudness.loudness_range}:measured_thresh={loudness.threshold}"
                f":offset={loudness.offset}:linear=true:print_format=summary"
            )
        return f"{COMPRESSOR},{loudnorm},{LIMITER}"

    def _output_command(self, source: Path, output: Path, info: MediaInfo,
                        loudness: Loudness | None) -> list[str]:
        transcode = info.video_codec != "h264"
        command = ["ffmpeg", "-y", "-hide_banner", "-nostats", "-loglevel", "warning"]
        if transcode:
            command += ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"]
        command += ["-threads", "2", "-i", str(source)]
        if not info.has_audio:
            command += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        command += ["-map", "0:v:0", "-map", "0:a:0" if info.has_audio else "1:a:0", "-filter_threads", "1"]
        if transcode:
            command += ["-vf", f"{SCALE},format=nv12,hwupload=extra_hw_frames=64",
                        "-c:v", "h264_qsv", "-q:v", "23", "-preset", "medium", "-g", "50"]
        else:
            command += ["-c:v", "copy"]
        if info.has_audio:
            command += ["-af", self._audio_filter(loudness)]
        command += ["-c:a", "aac", "-b:a", "128k", "-ac", "2", "-ar", "48000"]
        if not info.has_audio:
            command += ["-shortest"]
        command += ["-f", "matroska", str(output)]
        return command
