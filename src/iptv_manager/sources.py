import hashlib
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlparse

from yt_dlp import YoutubeDL

from iptv_manager.domain import MediaItem, Origin, SourceSpec
from iptv_manager.media import MediaValidator


@dataclass(frozen=True)
class SourceVideo:
    url: str
    title: str
    origin: Origin


class YtDlpGateway:
    def __init__(
        self,
        cache_dir: Path,
        cookie_file: Path | None = None,
        ydl_factory=YoutubeDL,
    ):
        self.cache_dir = cache_dir
        self.cookie_file = cookie_file
        self.ydl_factory = ydl_factory

    def _options(self, download: bool) -> dict:
        options = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": False,
            "extract_flat": not download,
            "skip_download": not download,
        }
        if self.cookie_file:
            options["cookiefile"] = str(self.cookie_file)
        return options

    def discover(self, source: SourceSpec) -> list[SourceVideo]:
        with self.ydl_factory(self._options(False)) as ydl:
            data = ydl.extract_info(source.url, download=False)
        origin: Origin = (
            "vk"
            if source.kind == "vk_video" or "vk" in urlparse(source.url).netloc
            else "youtube"
        )
        entries = data.get("entries") or [data]
        result = []
        for entry in entries:
            if not entry:
                continue
            url = entry.get("webpage_url") or entry.get("url")
            if (not url or not url.startswith("http")) and entry.get("id"):
                url = (
                    f"https://www.youtube.com/watch?v={entry['id']}"
                    if origin == "youtube"
                    else source.url
                )
            if url and url.startswith("http"):
                result.append(
                    SourceVideo(
                        url,
                        entry.get("title") or entry.get("id") or "Untitled",
                        origin,
                    )
                )
        return result

    def download(
        self, video: SourceVideo, channel: str, position: int
    ) -> MediaItem:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(video.url.encode()).hexdigest()[:24]
        options = self._options(True)
        options.update(
            {
                "outtmpl": str(self.cache_dir / f"{key}.%(ext)s"),
                "merge_output_format": "mkv",
                "format": "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
                "noplaylist": True,
                "extract_flat": False,
                "skip_download": False,
            }
        )
        with self.ydl_factory(options) as ydl:
            data = ydl.extract_info(video.url, download=True)
            requested = data.get("requested_downloads") or []
            if requested and requested[0].get("filepath"):
                path = Path(requested[0]["filepath"])
            else:
                path = Path(ydl.prepare_filename(data))
                candidates = [
                    candidate
                    for candidate in self.cache_dir.glob(f"{key}.*")
                    if candidate.is_file()
                ]
                if len(candidates) == 1:
                    path = candidates[0]
        if not path.exists():
            raise FileNotFoundError(f"yt-dlp did not produce {path}")
        return MediaItem(
            key,
            channel,
            video.title,
            path,
            0.0,
            video.origin,
            video.url,
            True,
            "pending",
            position,
        )


class DownloadService:
    def __init__(
        self,
        repo,
        gateway: YtDlpGateway,
        validator: MediaValidator,
        quarantine: Path,
    ):
        self.repo = repo
        self.gateway = gateway
        self.validator = validator
        self.quarantine = quarantine

    def ingest(self, source: SourceSpec):
        for position, video in enumerate(self.gateway.discover(source)):
            key = hashlib.sha256(video.url.encode()).hexdigest()[:24]
            attempts_path = self.quarantine / f"{key}.attempts"
            attempts = int(attempts_path.read_text()) if attempts_path.exists() else 0
            if attempts >= 3:
                self.repo.record_event(
                    source.channel,
                    "download_skipped",
                    f"Retry limit reached: {video.url}",
                )
                continue

            existing = self.repo.media_by_source_url(video.url)
            if (
                existing
                and existing.status in {"ready", "excluded"}
                and existing.path.is_file()
            ):
                self.repo.attach_media(source.channel, existing.id)
                continue

            item = self.gateway.download(video, source.channel, position)
            try:
                info = self.validator.validate(item.path)
            except Exception as error:
                self.quarantine.mkdir(parents=True, exist_ok=True)
                item.path.replace(self.quarantine / item.path.name)
                attempts_path.write_text(str(attempts + 1))
                self.repo.record_event(
                    source.channel, "media_invalid", f"{video.url}: {error}"
                )
                continue

            attempts_path.unlink(missing_ok=True)
            self.repo.upsert_media(
                replace(
                    item,
                    duration=info.duration,
                    has_audio=info.has_audio,
                    status="ready",
                )
            )
