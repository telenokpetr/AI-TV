from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from ai_tv_agent.config import ChannelProfile
from ai_tv_agent.store import Store
from ai_tv_agent.youtube_channel import (
    YouTubeChannelError,
    connect_youtube_channel,
    normalize_channel_url,
    parse_feed,
    sync_connected_youtube,
)

CHANNEL_ID = "UCBR8-60-B28hp2BmDPdntcQ"
FEED = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
  <title>Тестовый канал</title>
  <entry>
    <id>yt:video:abc123XYZ_1</id>
    <yt:videoId>abc123XYZ_1</yt:videoId>
    <title>Первый смешной ролик</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=abc123XYZ_1"/>
    <published>2026-12-30T10:00:00+00:00</published>
    <author><name>Тестовый канал</name></author>
    <media:group>
      <media:description>Короткое описание ролика.</media:description>
      <media:community><media:statistics views="1234"/></media:community>
    </media:group>
  </entry>
</feed>
"""


def test_normalize_channel_url_accepts_handles_ids_and_rejects_videos() -> None:
    assert normalize_channel_url("@mychannel") == "https://www.youtube.com/@mychannel"
    assert (
        normalize_channel_url(f"https://www.youtube.com/channel/{CHANNEL_ID}")
        == f"https://www.youtube.com/channel/{CHANNEL_ID}"
    )
    assert normalize_channel_url(f"https://youtube.com/channel/{CHANNEL_ID}/videos") == (
        f"https://www.youtube.com/channel/{CHANNEL_ID}"
    )
    assert normalize_channel_url(f"{CHANNEL_ID}") == (
        f"https://www.youtube.com/channel/{CHANNEL_ID}"
    )
    with pytest.raises(ValueError, match="канал"):
        normalize_channel_url("https://www.youtube.com/watch?v=abc")
    with pytest.raises(ValueError, match="youtube.com"):
        normalize_channel_url("https://example.com/@mychannel")


def test_parse_feed_returns_candidate_metadata() -> None:
    videos = parse_feed(FEED, channel_id=CHANNEL_ID)
    assert len(videos) == 1
    video = videos[0]
    assert video["id"] == "youtube:abc123XYZ_1"
    assert video["title"] == "Первый смешной ролик"
    assert video["kind"] == "youtube"
    assert video["date"] == "2026-12-30"
    assert video["views"] == 1234
    assert video["channel_id"] == CHANNEL_ID
    assert video["localized_overview"] == "Короткое описание ролика."
    assert video["youtube_group"] == "connected"
    assert video["url"] == "https://www.youtube.com/watch?v=abc123XYZ_1"


def _mock_client() -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/@mychannel":
            return httpx.Response(
                200,
                text=(
                    '<meta property="og:title" content="Тестовый канал - YouTube">'
                    f'"channelId":"{CHANNEL_ID}"'
                ),
            )
        if request.url.path == "/feeds/videos.xml":
            return httpx.Response(200, text=FEED)
        return httpx.Response(404)

    return httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
        headers={"User-Agent": "test"},
    )


def test_connect_youtube_imports_public_videos_and_returns_profile(tmp_path: Path) -> None:
    profile = ChannelProfile(title="Тест", description="Описание")
    with Store(tmp_path / "agent.db") as store, _mock_client() as client:
        outcome = connect_youtube_channel(
            store, "vitya", profile, "@mychannel", client=client
        )
        assert outcome["channel_id"] == CHANNEL_ID
        assert outcome["channel_title"] == "Тестовый канал"
        assert outcome["url"] == f"https://www.youtube.com/channel/{CHANNEL_ID}"
        assert outcome["videos"] == {"selected": 1, "new": 1, "changed": 0}
        assert outcome["profile"].youtube_channel_id == CHANNEL_ID
        candidates = store.list_candidates("vitya")
        assert [item["candidate_id"] for item in candidates] == ["youtube:abc123XYZ_1"]
        assert candidates[0]["origin"] == "youtube"
        store.save_channel_profile("vitya", outcome["profile"])
        saved = store.get_channel_profile("vitya")
        assert saved["profile"]["youtube_url"].endswith(CHANNEL_ID)

        # A second sync is idempotent and reports no new cards.
        again = sync_connected_youtube(
            store, "vitya", outcome["profile"], client=client
        )
        assert again["videos"] == {"selected": 1, "new": 0, "changed": 0}
    with Store(tmp_path / "agent.db") as reopened:
        assert len(reopened.list_candidates("vitya")) == 1


def test_connect_youtube_rejects_non_channel_page() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>no channel id</html>")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        from ai_tv_agent.youtube_channel import resolve_channel

        with pytest.raises(YouTubeChannelError, match="ID канала"):
            resolve_channel(client, "@missing")
