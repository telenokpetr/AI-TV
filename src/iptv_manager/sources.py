import hashlib
import os
import tempfile
from contextlib import contextmanager
import re
import time
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlparse

from yt_dlp import YoutubeDL

from iptv_manager.domain import MediaItem, Origin, SourceSpec
from iptv_manager.media import MediaValidator


DOWNLOAD_FORMAT = (
    "bestvideo[height<=1080][vcodec^=avc][fps<=30]+bestaudio[acodec^=mp4a]/"
    "bestvideo[height<=1080][vcodec^=avc]+bestaudio[acodec^=mp4a]/"
    "bestvideo[height<=1080][vcodec^=avc]+bestaudio/"
    "best[height<=1080][vcodec^=avc]/"
    "bestvideo[height<=1080]+bestaudio[acodec^=mp4a]/"
    "bestvideo[height<=1080]+bestaudio/"
    "best[height<=1080]/best"
)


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
        repo=None,
    ):
        self.cache_dir = cache_dir
        self.cookie_file = cookie_file
        self.ydl_factory = ydl_factory
        self.repo = repo

    def _options(self, download: bool) -> dict:
        options = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": False,
            "extract_flat": not download,
            "skip_download": not download,
        }
        deno = self.cache_dir.parent / "bin" / "deno"
        if deno.is_file():
            options["remote_components"] = {"ejs:github"}
            options["js_runtimes"] = {"deno": {"path": str(deno)}}
        if self.cookie_file:
            options["cookiefile"] = self._cookie_snapshot()
        return options

    @contextmanager
    def _session(self, options):
        try:
            with self.ydl_factory(options) as ydl:
                yield ydl
        finally:
            cookie = options.get("cookiefile")
            if cookie:
                Path(cookie).unlink(missing_ok=True)

    def _cookie_snapshot(self, cookie_file: Path | None = None) -> str:
        # yt-dlp saves its cookie jar on close; never let it rewrite the
        # user's original export (it drops session/login cookies there).
        source = Path(cookie_file or self.cookie_file)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".cookies-", suffix=".txt", dir=self.cache_dir)
        os.close(fd)
        target = Path(name)
        target.write_bytes(source.read_bytes())
        target.chmod(0o600)
        return str(target)

    def discover(self, source: SourceSpec) -> list[SourceVideo]:
        if source.kind == "youtube_recommendations":
            return self.recommendations()
        if source.kind == "vk_community":
            return self.community_videos(source.url)
        with self._session(self._options(False)) as ydl:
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

    def community_videos(self, url: str) -> list[SourceVideo]:
        parsed = urlparse(url)
        match = re.fullmatch(r"/(?:video/)?@?([A-Za-z0-9_.-]+)(?:/all)?/?", parsed.path)
        if parsed.hostname not in {"vk.com", "www.vk.com", "m.vk.com", "vkvideo.ru"} or not match:
            raise ValueError("Укажите ссылку на паблик VK или его раздел видео")
        feed = f"https://vk.com/video/@{match[1]}?section=uploaded"
        options = {**self._options(False), "extract_flat": False, "playlistend": 24,
                   "ignoreerrors": True}
        with self._session(options) as ydl:
            data = ydl.extract_info(feed, download=False)
            if not data:
                raise ValueError("Не удалось получить видео паблика VK")
            cutoff = time.time() - 7 * 86400
            recent = {}
            for entry in data.get("entries") or []:
                if not entry or (entry.get("timestamp") or 0) < cutoff or entry.get("is_live"):
                    continue
                video_id = entry.get("id") or ""
                if re.fullmatch(r"-?\d+_\d+", video_id):
                    recent[video_id] = entry
        ordered = sorted(recent.values(), key=lambda entry: entry["timestamp"], reverse=True)
        return [SourceVideo("https://vk.com/video" + entry["id"], entry["title"], "vk")
                for entry in ordered[:12]]

    @staticmethod
    def _follow_feed(ydl, url: str) -> dict:
        # The :ytrec and :ythis shortcuts return a URL result for the tab
        # extractor rather than the entries themselves; follow it explicitly.
        data = ydl.extract_info(url, download=False)
        seen = set()
        while isinstance(data, dict) and data.get("_type") == "url" and data.get("url"):
            if data["url"] in seen:
                break
            seen.add(data["url"])
            data = ydl.extract_info(data["url"], download=False)
        return data or {}

    def recommendations(self) -> list[SourceVideo]:
        cookie = self.cookie_file or self.cache_dir.parent / "cookies.txt"
        if not cookie.is_file() or not cookie.stat().st_size:
            raise ValueError("Для рекомендаций нужен файл cookies аккаунта YouTube")
        options = {
            **self._options(False), "lazy_playlist": True,
            "extractor_args": {"youtubetab": {"approximate_date": ["true"]}},
        }
        with self._session({
            **options, "cookiefile": options.get("cookiefile") or self._cookie_snapshot(cookie), "playlistend": 60,
        }) as ydl:
            feed = self._follow_feed(ydl, ":ytrec")
            candidates = {}
            for entry in feed.get("entries") or []:
                if not entry or not re.fullmatch(r"[A-Za-z0-9_-]{11}", entry.get("id") or ""):
                    continue
                if entry.get("live_status") in {"is_live", "is_upcoming"}:
                    continue
                candidates.setdefault(entry["id"], entry)
        if not candidates:
            return []
        with self._session({**options, "cookiefile": self._cookie_snapshot(cookie)}) as ydl:
            try:
                history = self._follow_feed(ydl, ":ythis")
            except Exception:
                # A disabled or unavailable watch history must not discard
                # otherwise usable recommendations.
                history = {"entries": []}
            for entry in history.get("entries") or []:
                if entry:
                    candidates.pop(entry.get("id"), None)
                if not candidates:
                    return []
        cutoff = time.time() - 7 * 86400
        # Stable sort keeps YouTube's relative order for the older and undated videos.
        ordered = sorted(candidates.values(), key=lambda e:
                         -(e["timestamp"] if (e.get("timestamp") or 0) >= cutoff else 0))
        return [
            SourceVideo("https://www.youtube.com/watch?v=" + entry["id"],
                        entry.get("title") or entry["id"], "youtube")
            for entry in ordered[:12]
        ]

    def gaming_candidates(self, queries, games, unsuitable):
        result = {}
        options = {**self._options(False), "playlistend": 20, "socket_timeout": 10,
                   "retries": 1, "extractor_retries": 1, "ignoreerrors": True}
        with self._session(options) as ydl:
            for query in queries:
                data = ydl.extract_info("ytsearch20:" + query, download=False)
                if data is None:
                    raise RuntimeError("YouTube: не удалось получить каталог")
                for entry in data.get("entries") or []:
                    if not entry:
                        continue
                    title = entry.get("title") or ""
                    key = entry.get("id") or ""
                    duration = entry.get("duration") or 0
                    views = entry.get("view_count") or 0
                    if (not re.fullmatch(r"[A-Za-z0-9_-]{11}", key) or entry.get("is_live")
                            or entry.get("live_status") in {"is_live", "is_upcoming"}
                            or (entry.get("age_limit") or 0) > 0 or not 300 <= duration <= 2700
                            or views < 10000 or not games.search(title) or unsuitable.search(title)):
                        continue
                    result[key] = {"id": "youtube:" + key, "provider_id": key, "title": title,
                                   "original_title": "", "kind": "gaming", "source": "YouTube",
                                   "url": "https://www.youtube.com/watch?v=" + key,
                                   "rating": None, "votes": None, "views": views, "duration": duration,
                                   "score": views, "date": "", "age": None}
        return sorted(result.values(), key=lambda item: item["score"], reverse=True)[:32]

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
                "format": DOWNLOAD_FORMAT,
                "noplaylist": True,
                "extract_flat": False,
                "skip_download": False,
            }
        )
        if self.repo:
            last_update = 0.0
            def progress(data):
                nonlocal last_update
                if data["status"] == "downloading" and time.monotonic() - last_update < 1:
                    return
                last_update = time.monotonic()
                self.repo.update_download(
                    f"video:{channel}:{key}", channel, video.origin, video.title,
                    "downloading" if data["status"] == "downloading" else "processing",
                    data.get("downloaded_bytes") or 0,
                    data.get("total_bytes") or data.get("total_bytes_estimate"),
                    data.get("speed"), data.get("eta"),
                )
            options["progress_hooks"] = [progress]
            options["noprogress"] = True
        with self._session(options) as ydl:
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
        recommended = source.kind in {"youtube_recommendations", "vk_community"}
        selected = []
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

            job = f"video:{source.channel}:{key}"
            def report(state, **values):
                self.repo.update_download(job, source.channel, video.origin, video.title, state, **values)
            existing = self.repo.media_by_source_url(video.url)
            if (
                existing
                and existing.status in {"ready", "excluded"}
                and existing.path.is_file()
            ):
                self.repo.attach_media(source.channel, existing.id, recommended=recommended)
                selected.append(existing.id)
                report("ready", downloaded=existing.path.stat().st_size, total=existing.path.stat().st_size)
                continue

            report("starting")
            try:
                item = self.gateway.download(video, source.channel, position)
            except Exception as error:
                report("error", error=str(error))
                if not recommended:
                    raise
                self.repo.record_event(source.channel, "source_error", f"{video.url}: {error}")
                continue
            report("checking")
            try:
                info = self.validator.validate(item.path)
            except Exception as error:
                report("error", error=str(error))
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
                ), recommended=recommended,
            )
            report("ready", downloaded=item.path.stat().st_size, total=item.path.stat().st_size)
            selected.append(item.id)
        return selected
