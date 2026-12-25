import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest

from iptv_manager.domain import MediaItem, Program, ScheduleEntry
from iptv_manager.epg import render_xmltv
from iptv_manager.ffmpeg import build_ffconcat
from iptv_manager.media import LocalScanner, MediaValidationError
from iptv_manager.scheduling import build_program, remaining_entries
from scripts.generate_samples import generate_samples
from scripts.smoke_test import check_deployment, find_mpegts_sync


def test_generated_program_can_be_rendered_for_ffmpeg(tmp_path):
    items = [
        MediaItem("a", "my", "A", tmp_path / "a.mp4", 3, "local"),
        MediaItem("b", "my", "B", tmp_path / "b.mp4", 3, "local"),
    ]
    start = datetime(2026, 12, 20, 6, tzinfo=timezone.utc)

    program = build_program("my", items, start)
    text = build_ffconcat(remaining_entries(program, start))

    assert text.count("file '") == 28_800
    assert text.count("inpoint") == 28_800
    assert sum(entry.duration for entry in program.entries) == 86_400


def test_program_switches_atomically_at_six(repo):
    start = datetime(2026, 12, 20, 6, tzinfo=timezone.utc)
    path = Path("/film.mkv")
    old = Program("my", start - timedelta(days=1), (ScheduleEntry("old", "Старая", path, 0, 86_400),))
    new = Program("my", start, (ScheduleEntry("new", "Новая", path, 0, 86_400),))
    repo.save_program(old)
    repo.save_program(new)

    assert repo.latest_program("my", start - timedelta(seconds=1)).entries[0].item_id == "old"
    assert repo.latest_program("my", start).entries[0].item_id == "new"


def test_xmltv_has_current_and_next_entries():
    start = datetime(2026, 12, 20, 6, tzinfo=timezone.utc)
    program = Program(
        "kids",
        start,
        (
            ScheduleEntry("a", "Первая", Path("/a.mkv"), 0, 60),
            ScheduleEntry("b", "Вторая", Path("/b.mkv"), 60, 60),
        ),
    )

    root = ElementTree.fromstring(render_xmltv([program]))

    assert [node.text for node in root.findall("programme/title")] == ["Первая", "Вторая"]


def test_published_xmltv_keeps_current_day_and_adds_next_day(repo, tmp_path):
    from iptv_manager.preparation import PreparationService

    start = datetime(2026, 12, 20, 6, tzinfo=timezone.utc)
    old = Program("my", start - timedelta(days=1), (ScheduleEntry("old", "Вчера", Path("/old.mkv"), 0, 86_400),))
    repo.save_program(old)
    repo.upsert_media(MediaItem("new", "my", "Завтра", Path("/new.mkv"), 3600, "local"))
    normalizer = Mock()
    normalizer.ensure.side_effect = lambda item, info=None: item
    preparation = PreparationService(
        repo, Mock(), Mock(), Mock(), tmp_path / "normalized",
        min_free_bytes=0, normalizer=normalizer,
    )

    result = preparation.prepare_all(start)

    assert not isinstance(result["my"], Exception)
    root = ElementTree.parse(tmp_path / "epg.xml").getroot()
    titles = [node.text for node in root.findall("programme/title")]
    assert len(root.findall("channel")) == 1
    assert titles[0] == "Вчера"
    assert "Завтра" in titles


def test_broken_local_original_is_rejected_but_not_modified(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a movie")
    validator = Mock()
    validator.validate.side_effect = MediaValidationError("invalid")
    scanner = LocalScanner(validator)

    assert scanner.scan("my", tmp_path) == []
    assert broken.read_bytes() == b"not a movie"
    assert scanner.errors == [(broken, "invalid")]


def test_sample_generator_creates_two_clips_for_each_channel(tmp_path):
    runner = Mock(return_value=subprocess.CompletedProcess([], 0))

    root = generate_samples(tmp_path / "samples", runner=runner)

    assert root == tmp_path / "samples"
    assert runner.call_count == 6
    assert {Path(call.args[0][-1]).parent.name for call in runner.call_args_list} == {"My", "Kids", "Relax"}
    assert all(call.args[0][0] == "ffmpeg" for call in runner.call_args_list)


def test_mpegts_sync_is_found_after_partial_packet():
    payload = b"partial" + b"".join(bytes([0x47]) + b"x" * 187 for _ in range(7))

    assert find_mpegts_sync(payload) == 7
    with pytest.raises(AssertionError, match="sync"):
        find_mpegts_sync(b"\x00" * (188 * 7))


def test_smoke_checker_reads_three_channels_and_playlist():
    packet_stream = b"".join(bytes([0x47]) + bytes([channel]) * 187 for channel in range(1, 8))
    playlist = "#EXTM3U\n" + "#EXTINF\n" * 3
    calls = []

    class Response:
        def __init__(self, data):
            self.data = data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self, size=-1):
            return self.data if size < 0 else self.data[:size]

    def opener(url, timeout):
        calls.append(url)
        return Response(playlist.encode() if url.endswith("channels.m3u") else packet_stream)

    result = check_deployment("http://nas:8080", opener=opener)

    assert result == {"streams": ["my", "kids", "relax"], "channels": 3}
    assert calls == [
        "http://nas:8080/streams/my",
        "http://nas:8080/streams/kids",
        "http://nas:8080/streams/relax",
        "http://nas:8080/tvheadend/channels.m3u",
    ]
