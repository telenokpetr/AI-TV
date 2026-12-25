import hashlib
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from iptv_manager.domain import MediaItem, SourceSpec
from iptv_manager.media import MediaInfo, MediaValidationError
from iptv_manager.sources import DownloadService, SourceVideo, YtDlpGateway


def factory_for(ydl, captured=None):
    context = MagicMock()
    context.__enter__.return_value = ydl
    context.__exit__.return_value = False

    def factory(options):
        if captured is not None:
            captured.append(options)
        return context

    return factory


def test_playlist_discovery_returns_canonical_entries(tmp_path):
    source = SourceSpec(
        1, "my", "youtube_playlist", "https://youtube.com/playlist?list=abc"
    )
    ydl = Mock()
    ydl.extract_info.return_value = {
        "entries": [
            {"id": "one", "title": "One", "url": "https://youtu.be/one"},
            None,
            {"id": "two", "title": "Two"},
        ]
    }
    gateway = YtDlpGateway(tmp_path, ydl_factory=factory_for(ydl))

    videos = gateway.discover(source)

    assert videos == [
        SourceVideo("https://youtu.be/one", "One", "youtube"),
        SourceVideo("https://www.youtube.com/watch?v=two", "Two", "youtube"),
    ]
    ydl.extract_info.assert_called_once_with(source.url, download=False)


def test_vk_origin_is_preserved(tmp_path):
    source = SourceSpec(1, "relax", "vk_video", "https://vk.com/video-123_456")
    ydl = Mock()
    ydl.extract_info.return_value = {
        "id": "-123_456",
        "title": "VK film",
        "webpage_url": source.url,
    }
    gateway = YtDlpGateway(tmp_path, ydl_factory=factory_for(ydl))

    assert gateway.discover(source) == [SourceVideo(source.url, "VK film", "vk")]


def test_cookie_file_is_passed_as_snapshot_without_being_logged(tmp_path):
    source = SourceSpec(1, "my", "youtube_video", "https://youtu.be/private")
    ydl = Mock()
    ydl.extract_info.return_value = {"webpage_url": source.url, "title": "Private"}
    captured = []
    cookie = tmp_path / "cookies.txt"
    cookie.write_text("# Netscape HTTP Cookie File\n")
    gateway = YtDlpGateway(
        tmp_path / "cache", cookie, ydl_factory=factory_for(ydl, captured)
    )

    gateway.discover(source)

    snapshot = Path(captured[0]["cookiefile"])
    assert snapshot != cookie
    assert not snapshot.exists()
    assert "cookiefile" not in repr(ydl.extract_info.call_args)


def test_ytdlp_cookie_rewrite_does_not_touch_original_cookie_file(tmp_path):
    source = SourceSpec(1, "my", "youtube_video", "https://youtu.be/private")
    cookie = tmp_path / "cookies.txt"
    cookie.write_text("LOGIN_INFO=keep-me\n")
    ydl = Mock()
    ydl.extract_info.return_value = {"webpage_url": source.url, "title": "Private"}

    def factory(options):
        Path(options["cookiefile"]).write_text("rewritten by yt-dlp\n")
        return factory_for(ydl)(options)

    gateway = YtDlpGateway(tmp_path / "cache", cookie, ydl_factory=factory)

    gateway.discover(source)

    assert cookie.read_text() == "LOGIN_INFO=keep-me\n"


def test_download_uses_actual_requested_filepath(tmp_path):
    cache = tmp_path / "cache"
    video = SourceVideo("https://youtu.be/film", "Film", "youtube")
    output = cache / "abc.mkv"
    ydl = Mock()
    captured = []

    def extract(url, download):
        output.parent.mkdir(parents=True, exist_ok=True)
        output.touch()
        return {"requested_downloads": [{"filepath": str(output)}]}

    ydl.extract_info.side_effect = extract
    gateway = YtDlpGateway(cache, ydl_factory=factory_for(ydl, captured))

    item = gateway.download(video, "my", 4)

    assert item.path == output
    assert item.status == "pending"
    assert item.position == 4
    assert item.id == hashlib.sha256(video.url.encode()).hexdigest()[:24]
    assert captured[0]["format"] == (
        "bestvideo[height<=1080][vcodec^=avc][fps<=30]+bestaudio[acodec^=mp4a]/"
        "bestvideo[height<=1080][vcodec^=avc]+bestaudio[acodec^=mp4a]/"
        "bestvideo[height<=1080][vcodec^=avc]+bestaudio/"
        "best[height<=1080][vcodec^=avc]/"
        "bestvideo[height<=1080]+bestaudio[acodec^=mp4a]/"
        "bestvideo[height<=1080]+bestaudio/"
        "best[height<=1080]/best"
    )


def test_download_falls_back_to_produced_file(tmp_path):
    cache = tmp_path / "cache"
    video = SourceVideo("https://vk.com/video-1_2", "VK", "vk")
    ydl = Mock()
    key = hashlib.sha256(video.url.encode()).hexdigest()[:24]
    output = cache / f"{key}.webm"

    def extract(url, download):
        output.parent.mkdir(parents=True, exist_ok=True)
        output.touch()
        return {"id": key}

    ydl.extract_info.side_effect = extract
    ydl.prepare_filename.return_value = str(cache / f"{key}.unknown")
    gateway = YtDlpGateway(cache, ydl_factory=factory_for(ydl))

    assert gateway.download(video, "relax", 0).path == output


def test_download_requires_output_file(tmp_path):
    ydl = Mock()
    ydl.extract_info.return_value = {}
    ydl.prepare_filename.return_value = str(tmp_path / "missing.mkv")
    gateway = YtDlpGateway(tmp_path / "cache", ydl_factory=factory_for(ydl))

    with pytest.raises(FileNotFoundError, match="did not produce"):
        gateway.download(SourceVideo("https://youtu.be/missing", "Missing", "youtube"), "my", 0)


def test_ready_cached_url_is_not_downloaded(tmp_path):
    repo = Mock()
    existing = Mock(status="ready", path=tmp_path / "ready.mkv")
    existing.path.touch()
    repo.media_by_source_url.return_value = existing
    gateway = Mock()
    video = SourceVideo("https://youtu.be/cached", "Cached", "youtube")
    gateway.discover.return_value = [video]
    service = DownloadService(repo, gateway, Mock(), tmp_path / "quarantine")

    service.ingest(SourceSpec(1, "my", "youtube_video", video.url))

    gateway.download.assert_not_called()


def test_invalid_download_is_quarantined_and_event_recorded(tmp_path):
    repo = Mock()
    repo.media_by_source_url.return_value = None
    gateway = Mock()
    video = SourceVideo("https://vk.com/video-1_2", "Bad", "vk")
    downloaded = Mock(id="bad", path=tmp_path / "bad.mp4", source_url=video.url)
    gateway.download.return_value = downloaded
    downloaded.path.touch()
    validator = Mock()
    validator.validate.side_effect = MediaValidationError("broken")
    quarantine = tmp_path / "quarantine"
    service = DownloadService(repo, gateway, validator, quarantine)
    source = SourceSpec(1, "my", "vk_video", video.url)
    gateway.discover.return_value = [video]

    service.ingest(source)

    assert not downloaded.path.exists()
    assert (quarantine / "bad.mp4").exists()
    assert (quarantine / f"{hashlib.sha256(video.url.encode()).hexdigest()[:24]}.attempts").read_text() == "1"
    repo.upsert_media.assert_not_called()
    repo.record_event.assert_called_once()


def test_retry_limit_prevents_repeated_broken_download(tmp_path):
    repo = Mock()
    gateway = Mock()
    video = SourceVideo("https://youtu.be/broken", "Broken", "youtube")
    gateway.discover.return_value = [video]
    quarantine = tmp_path / "quarantine"
    quarantine.mkdir()
    key = hashlib.sha256(video.url.encode()).hexdigest()[:24]
    (quarantine / f"{key}.attempts").write_text("3")
    service = DownloadService(repo, gateway, Mock(), quarantine)

    service.ingest(SourceSpec(1, "my", "youtube_video", video.url))

    gateway.download.assert_not_called()
    repo.media_by_source_url.assert_not_called()
    repo.record_event.assert_called_once()


def test_valid_download_is_saved_and_attempt_marker_removed(tmp_path):
    repo = Mock()
    repo.media_by_source_url.return_value = None
    gateway = Mock()
    video = SourceVideo("https://youtu.be/good", "Good", "youtube")
    key = hashlib.sha256(video.url.encode()).hexdigest()[:24]
    downloaded = MediaItem(
        key,
        "my",
        "Good",
        tmp_path / "good.mkv",
        0,
        "youtube",
        video.url,
        status="pending",
    )
    downloaded.path.touch()
    gateway.discover.return_value = [video]
    gateway.download.return_value = downloaded
    validator = Mock()
    validator.validate.return_value = MediaInfo(15, 100, True)
    quarantine = tmp_path / "quarantine"
    quarantine.mkdir()
    marker = quarantine / f"{key}.attempts"
    marker.write_text("1")
    service = DownloadService(repo, gateway, validator, quarantine)

    service.ingest(SourceSpec(1, "my", "youtube_video", video.url))

    saved = repo.upsert_media.call_args.args[0]
    assert saved.duration == 15
    assert saved.status == "ready"
    assert saved.has_audio is True
    assert not marker.exists()


def test_two_channels_share_one_download_even_after_exclusion(repo, tmp_path):
    video = SourceVideo("https://youtu.be/shared", "Shared", "youtube")
    file = tmp_path / "shared.mp4"
    file.touch()
    gateway = Mock()
    gateway.discover.return_value = [video]
    gateway.download.return_value = MediaItem("shared", "my", "Shared", file, 0, "youtube", video.url)
    validator = Mock()
    validator.validate.return_value = MediaInfo(60, 100, True)
    service = DownloadService(repo, gateway, validator, tmp_path / "quarantine")
    service.ingest(SourceSpec(None, "my", "youtube_video", video.url))
    repo.set_media_status("shared", "excluded", "my")
    for channel in ("kids", "my", "kids"):
        service.ingest(SourceSpec(None, channel, "youtube_video", video.url))

    gateway.download.assert_called_once()
    validator.validate.assert_called_once()
    assert [item.path for item in repo.list_ready_media("kids")] == [file]
    assert repo.list_ready_media("my") == []
