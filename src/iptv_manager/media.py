import hashlib
import json
import subprocess
import math
from dataclasses import dataclass, replace
from pathlib import Path

from iptv_manager.domain import MediaItem


@dataclass(frozen=True)
class MediaInfo:
    duration: float
    size: int
    has_audio: bool
    video_codec: str = ""
    audio_codec: str = ""


class MediaValidationError(RuntimeError):
    pass


class MediaValidator:
    def __init__(self, runner=subprocess.run):
        self.runner = runner
        self._validated = {}

    def inspect(self, path: Path) -> MediaInfo:
        result = self.runner(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration,size:stream=codec_type,codec_name",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode:
            raise MediaValidationError(f"ffprobe failed: {result.stderr.strip()}")
        data = json.loads(result.stdout)
        duration = float(data.get("format", {}).get("duration", 0))
        streams = data.get("streams", [])
        if not any(stream.get("codec_type") == "video" for stream in streams):
            raise MediaValidationError("no video stream")
        if not math.isfinite(duration) or duration <= 0:
            raise MediaValidationError("duration must be positive")
        size_value = data["format"].get("size")
        size = int(size_value) if size_value is not None else path.stat().st_size
        has_audio = any(stream.get("codec_type") == "audio" for stream in streams)
        video = next((stream for stream in streams if stream.get("codec_type") == "video"), {})
        audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), {})
        return MediaInfo(
            duration, size, has_audio,
            video.get("codec_name") or "", audio.get("codec_name") or "",
        )

    def validate(self, path: Path) -> MediaInfo:
        stat = path.stat() if path.is_file() else None
        key = (str(path.absolute()), stat.st_size, stat.st_mtime_ns) if stat else None
        if key is not None and key in self._validated:
            return self._validated[key]
        info = self.inspect(path)
        result = self.runner(
            [
                "ffmpeg",
                "-v",
                "error",
                "-xerror",
                "-i",
                str(path),
                "-t",
                "2",
                "-map",
                "0:v:0",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode:
            raise MediaValidationError(
                f"initial decode failed: {result.stderr.strip()}"
            )
        if key is not None:
            self._validated[key] = info
        return info


class LocalScanner:
    extensions = {".mp4", ".mkv", ".mov", ".avi", ".m4v", ".webm", ".ts"}

    def __init__(self, validator: MediaValidator):
        self.validator = validator
        self.errors: list[tuple[Path, str]] = []

    def scan(self, channel: str, folder: Path) -> list[MediaItem]:
        result = []
        self.errors.clear()
        for index, path in enumerate(sorted(folder.rglob("*"))):
            if (
                not path.is_file()
                or path.suffix.lower() not in self.extensions
                or any(
                    part.startswith(".")
                    for part in path.relative_to(folder).parts
                )
            ):
                continue
            try:
                info = self.validator.validate(path)
            except (MediaValidationError, OSError, subprocess.TimeoutExpired, ValueError) as error:
                self.errors.append((path, str(error)))
                continue
            key = hashlib.sha256(str(path).encode()).hexdigest()[:24]
            result.append(
                MediaItem(
                    key,
                    channel,
                    path.stem,
                    path,
                    info.duration,
                    "local",
                    None,
                    info.has_audio,
                    "ready",
                    index,
                )
            )
        return result


def ensure_audio_track(
    item: MediaItem, cache_dir: Path, runner=subprocess.run
) -> MediaItem:
    if item.has_audio:
        return item
    cache_dir.mkdir(parents=True, exist_ok=True)
    output = cache_dir / f"{item.id}.mkv"
    temporary = output.with_name(output.stem + ".pending.mkv")
    result = runner(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(item.path),
            "-f",
            "lavfi",
            "-i",
            "anullsrc=channel_layout=stereo:sample_rate=48000",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-t",
            str(item.duration),
            "-shortest",
            str(temporary),
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if result.returncode:
        raise MediaValidationError(
            f"audio normalization failed: {result.stderr.strip()}"
        )
    temporary.replace(output)
    return replace(item, path=output, has_audio=True)
