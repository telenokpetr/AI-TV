from __future__ import annotations

from ai_tv_agent.youtube_account import (
    history_next_token,
    parse_duration,
    parse_history_page,
    parse_lockup,
    parse_recommendation_page,
    parse_subscriptions,
)


def lockup(video_id: str, title: str, *, progress: int | None = 20, channel: str = "Канал", dur: str = "51:07") -> dict:
    overlays = [{"thumbnailBottomOverlayViewModel": {"badges": [{"thumbnailBadgeViewModel": {"text": dur}}]}}]
    if progress is not None:
        overlays[0]["thumbnailBottomOverlayViewModel"]["progressBar"] = {
            "thumbnailOverlayProgressBarViewModel": {"startPercent": progress}
        }
    return {
        "lockupViewModel": {
            "contentId": video_id,
            "metadata": {
                "lockupMetadataViewModel": {
                    "title": {"content": title},
                    "metadata": {"contentMetadataViewModel": {"metadataRows": [{"metadataParts": [
                        {"text": {"content": channel}}, {"text": {"content": "66 тыс."}}
                    ]}]}},
                }
            },
            "contentImage": {"thumbnailViewModel": {"overlays": overlays}},
            "rendererContext": {"commandContext": {"onTap": {"innertubeCommand": {
                "commandMetadata": {"webCommandMetadata": {"url": f"/watch?v={video_id}&t=631s"}},
                "watchEndpoint": {"videoId": video_id, "startTimeSeconds": 631},
            }}}},
        }
    }


def test_parse_duration_and_lockup() -> None:
    assert parse_duration("51:07") == 3067
    assert parse_duration("1:03:48") == 3828
    assert parse_duration("LIVE") is None
    record = parse_lockup(lockup("abc12345678", "Тестовое видео", progress=70, channel="Varlamov Travel", dur="1:03:48")["lockupViewModel"])
    assert record["video_id"] == "abc12345678"
    assert record["title"] == "Тестовое видео"
    assert record["channel"] == "Varlamov Travel"
    assert record["progress_percent"] == 70
    assert record["duration_seconds"] == 3828
    assert record["url"].startswith("https://www.youtube.com/watch?v=abc12345678")
    assert record["is_short"] is False


def test_history_parser_keeps_only_direct_watched_items_and_date_sections() -> None:
    short = {
        "videoRenderer": {
            "videoId": "short123456",
            "title": {"runs": [{"text": "Short watched"}]},
            "longBylineText": {"runs": [{"text": "Канал Shorts"}]},
            "navigationEndpoint": {"commandMetadata": {"webCommandMetadata": {"url": "/shorts/short123456"}}},
            "thumbnailOverlays": [
                {"thumbnailOverlayResumePlaybackRenderer": {"percentDurationWatched": 100}},
                {"thumbnailOverlayTimeStatusRenderer": {"style": "SHORTS"}},
            ],
        }
    }
    shelf = {"shortsLockupViewModel": {"entityId": "shorts-shelf-item-suggested123", "overlayMetadata": {"primaryText": {"content": "Не история"}}, "onTap": {"innertubeCommand": {"reelWatchEndpoint": {"videoId": "suggested123"}}}}}
    data = {
        "contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {"content": {"sectionListRenderer": {"contents": [
            {"itemSectionRenderer": {"header": {"itemSectionHeaderRenderer": {"title": {"simpleText": "Вчера"}}}, "contents": [lockup("vid12345678", "Видео 1", progress=62), short, shelf]}},
            {"continuationItemRenderer": {"continuationEndpoint": {"continuationCommand": {"token": "next-token"}}}},
        ]}}}}]}}
    }
    records = parse_history_page(data)
    assert [r["video_id"] for r in records] == ["vid12345678", "short123456"]
    assert all(r["watched_date_label"] == "Вчера" for r in records)
    assert records[0]["progress_percent"] == 62
    assert records[1]["progress_percent"] == 100 and records[1]["is_short"] is True
    assert records[1]["url"] == "https://www.youtube.com/shorts/short123456"
    assert history_next_token(data) == "next-token"


def test_recommendation_parser_and_continuation() -> None:
    data = {"responseContext": {"visitorData": "ignored"}, "contents": {"grid": {"contents": [
        lockup("rec12345678", "Рекомендация", progress=None, channel="Канал A"),
        {"shortsLockupViewModel": {"entityId": "shorts-shelf-item-shot1234567", "overlayMetadata": {"primaryText": {"content": "Shorts recommendation"}, "secondRow": {"metadataParts": [{"text": {"content": "36 тыс. просмотров"}}]}}, "onTap": {"innertubeCommand": {"reelWatchEndpoint": {"videoId": "shot1234567"}}}}},
        {"continuationItemRenderer": {"continuationEndpoint": {"continuationCommand": {"token": "home-next"}}}},
    ]}}}
    regular, shorts = parse_recommendation_page(data)
    assert [r["video_id"] for r in regular] == ["rec12345678"]
    assert regular[0]["progress_percent"] is None
    assert [s["video_id"] for s in shorts] == ["shot1234567"]
    assert shorts[0]["is_short"] is True and shorts[0]["title"] == "Shorts recommendation"
    assert history_next_token(data) == "home-next"


def test_parse_subscriptions_maps_handle_and_subscriber_count() -> None:
    data = {"contents": {"items": [{"channelRenderer": {
        "channelId": "UCabc",
        "title": {"simpleText": "Канал"},
        "navigationEndpoint": {"browseEndpoint": {"canonicalBaseUrl": "/@kanal"}},
        "subscriberCountText": {"simpleText": "@kanal"},
        "videoCountText": {"simpleText": "10 тыс. подписчиков"},
    }}]}}
    subscriptions = parse_subscriptions(data)
    assert subscriptions == [{
        "channel_id": "UCabc", "title": "Канал", "handle": "/@kanal", "handle_text": "@kanal",
        "subscriber_count_text": "10 тыс. подписчиков", "subscribed": True,
    }]
