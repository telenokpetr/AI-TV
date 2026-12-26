"""Pure parsers for the owner's signed-in YouTube pages.

Raw account data is fetched by scripts/youtube_account_sync.py. This module only
turns YouTube's internal JSON into a small, comparable schema; it never needs
cookies or secrets.
"""
from __future__ import annotations

import re
from typing import Any, Iterator


def iter_dicts(node: Any) -> Iterator[dict]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from iter_dicts(value)
    elif isinstance(node, list):
        for value in node:
            yield from iter_dicts(value)


def text_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return ""
    if value.get("simpleText"):
        return str(value["simpleText"])
    if value.get("content"):
        return str(value["content"])
    runs = value.get("runs")
    if isinstance(runs, list):
        return "".join(str(run.get("text") or "") for run in runs)
    return ""


def parse_duration(text: str | None) -> int | None:
    if not text:
        return None
    parts = str(text).strip().split(":")
    if len(parts) < 2 or len(parts) > 3 or not all(part.isdigit() for part in parts):
        return None
    total = 0
    for part in parts:
        total = total * 60 + int(part)
    return total


def _first_int(node: Any, keys: tuple[str, ...]) -> int | None:
    for item in iter_dicts(node):
        for key in keys:
            value = item.get(key)
            if isinstance(value, (int, float)):
                return int(value)
    return None


def _find_click_url(node: Any) -> str:
    for item in iter_dicts(node):
        command = item.get("innertubeCommand")
        if isinstance(command, dict):
            url = command.get("commandMetadata", {}).get("webCommandMetadata", {}).get("url")
            if isinstance(url, str) and url:
                return url
    return ""


def _normal_url(url: str, video_id: str) -> str:
    if url.startswith("/shorts/"):
        return "https://www.youtube.com" + url
    if url.startswith("/watch"):
        return "https://www.youtube.com" + url
    if url.startswith("http"):
        return url
    return f"https://www.youtube.com/watch?v={video_id}"


def parse_lockup(lockup: dict) -> dict:
    content_id = str(lockup.get("contentId") or "")
    metadata = lockup.get("metadata", {}).get("lockupMetadataViewModel", {})
    rows = metadata.get("metadata", {}).get("contentMetadataViewModel", {}).get("metadataRows", [])
    parts = []
    for row in rows:
        for part in row.get("metadataParts", []):
            value = text_value(part.get("text"))
            if value:
                parts.append(value)
    channel = parts[0] if parts else ""
    aliases = [p for p in parts[1:] if p.startswith("и ") and len(p) < 100]
    views_text = ""
    for part in parts[1:]:
        if re.search(r"просмотр|тыс|млн|млрд|views|\bview", part, re.I):
            views_text = part
    # title and duration come from the thumbnail overlay; channel and views are in metadata rows.
    thumb = lockup.get("contentImage", {}).get("thumbnailViewModel", {})
    badge_texts = []
    for badge in iter_dicts(thumb.get("overlays", [])):
        vm = badge.get("thumbnailBadgeViewModel")
        if isinstance(vm, dict) and vm.get("text"):
            badge_texts.append(str(vm["text"]))
    duration_text = next((b for b in badge_texts if parse_duration(b) is not None), "")
    command = lockup.get("rendererContext", {}).get("commandContext", {}).get("onTap", {}).get("innertubeCommand", {})
    watch = command.get("watchEndpoint", {})
    video_id = str(watch.get("videoId") or content_id)
    started = watch.get("startTimeSeconds")
    progress = _first_int(thumb, ("startPercent", "percentDurationWatched"))
    url = _normal_url(_find_click_url(lockup), video_id)
    return {
        "video_id": video_id,
        "title": text_value(metadata.get("title")).strip(),
        "url": url,
        "channel": channel,
        "channel_aliases": aliases,
        "duration_text": duration_text,
        "duration_seconds": parse_duration(duration_text),
        "views_text": views_text,
        "progress_percent": progress,
        "start_time_seconds": int(started) if isinstance(started, (int, float)) else None,
        "is_short": "/shorts/" in url,
    }


def parse_video_renderer(renderer: dict) -> dict:
    video_id = str(renderer.get("videoId") or "")
    title = text_value(renderer.get("title")).strip()
    channel = text_value(renderer.get("longBylineText") or renderer.get("ownerText") or renderer.get("shortBylineText")).strip()
    duration_text = text_value(renderer.get("lengthText")).strip()
    views_text = text_value(renderer.get("viewCountText")).strip()
    progress = _first_int(renderer.get("thumbnailOverlays", []), ("percentDurationWatched", "startPercent"))
    raw_url = renderer.get("navigationEndpoint", {}).get("commandMetadata", {}).get("webCommandMetadata", {}).get("url") or _find_click_url(renderer)
    url = _normal_url(raw_url, video_id)
    is_short = raw_url.startswith("/shorts/") or any(
        str(item.get("thumbnailOverlayTimeStatusRenderer", {}).get("style") or "") == "SHORTS"
        for item in renderer.get("thumbnailOverlays", [])
        if isinstance(item, dict)
    )
    return {
        "video_id": video_id,
        "title": title,
        "url": url,
        "channel": channel,
        "channel_aliases": [],
        "duration_text": duration_text,
        "duration_seconds": parse_duration(duration_text),
        "views_text": views_text,
        "progress_percent": progress,
        "start_time_seconds": None,
        "is_short": is_short,
    }


def parse_short_lockup(short: dict) -> dict:
    endpoint = short.get("onTap", {}).get("innertubeCommand", {}).get("reelWatchEndpoint", {})
    video_id = str(endpoint.get("videoId") or "")
    if not video_id:
        entity = str(short.get("entityId") or "")
        video_id = entity.rsplit("-", 1)[-1]
    overlay = short.get("overlayMetadata", {})
    title = text_value(overlay.get("primaryText")).strip()
    views_parts = []
    for part in overlay.get("secondRow", {}).get("metadataParts", []):
        value = text_value(part.get("text"))
        if value:
            views_parts.append(value)
    return {
        "video_id": video_id,
        "title": title,
        "url": f"https://www.youtube.com/shorts/{video_id}",
        "channel": "",
        "channel_aliases": [],
        "duration_text": "",
        "duration_seconds": None,
        "views_text": " / ".join(views_parts),
        "progress_percent": None,
        "start_time_seconds": None,
        "is_short": True,
    }


def _section_title(section: dict) -> str:
    header = section.get("header", {}).get("itemSectionHeaderRenderer", {})
    return text_value(header.get("title")).strip()


def parse_history_page(data: dict) -> list[dict]:
    """Direct history items in document order, with YouTube's date section label."""
    records: list[dict] = []
    for section in (node["itemSectionRenderer"] for node in iter_dicts(data) if "itemSectionRenderer" in node):
        date_label = _section_title(section)
        for content in section.get("contents", []):
            if not isinstance(content, dict):
                continue
            if "lockupViewModel" in content:
                record = parse_lockup(content["lockupViewModel"])
            elif "videoRenderer" in content:
                record = parse_video_renderer(content["videoRenderer"])
            else:
                # Shorts shelves and other insertions on the history page are
                # recommendations, not confirmed watch-history entries.
                continue
            if record.get("video_id") and record.get("title"):
                record["watched_date_label"] = date_label
                records.append(record)
    return records


def history_next_token(data: dict) -> str | None:
    for node in iter_dicts(data):
        if "continuationItemRenderer" in node:
            token = node["continuationItemRenderer"].get("continuationEndpoint", {}).get("continuationCommand", {}).get("token")
            if token:
                return str(token)
    return None


def parse_recommendation_page(data: dict) -> tuple[list[dict], list[dict]]:
    """Return (regular home videos in feed order, Shorts shelf videos in order)."""
    regular: list[dict] = []
    shorts: list[dict] = []
    for node in iter_dicts(data):
        if "lockupViewModel" in node:
            record = parse_lockup(node["lockupViewModel"])
            if record["video_id"] and record["title"]:
                record["surface"] = "home_video"
                regular.append(record)
        elif "videoRenderer" in node:
            record = parse_video_renderer(node["videoRenderer"])
            if record["video_id"] and record["title"]:
                record["surface"] = "home_video"
                regular.append(record)
        elif "shortsLockupViewModel" in node:
            record = parse_short_lockup(node["shortsLockupViewModel"])
            if record["video_id"] and record["title"]:
                record["surface"] = "home_shorts"
                shorts.append(record)
    return regular, shorts


def recommendation_next_token(data: dict) -> str | None:
    return history_next_token(data)


def parse_subscriptions(data: dict) -> list[dict]:
    subscriptions: list[dict] = []
    seen: set[str] = set()
    for node in iter_dicts(data):
        renderer = node.get("channelRenderer")
        if not isinstance(renderer, dict):
            continue
        channel_id = str(renderer.get("channelId") or "")
        if not channel_id or channel_id in seen:
            continue
        seen.add(channel_id)
        nav = renderer.get("navigationEndpoint", {}).get("browseEndpoint", {})
        subscriptions.append(
            {
                "channel_id": channel_id,
                "title": text_value(renderer.get("title")).strip(),
                "handle": str(nav.get("canonicalBaseUrl") or ""),
                "handle_text": text_value(renderer.get("subscriberCountText")).strip(),
                "subscriber_count_text": text_value(renderer.get("videoCountText")).strip(),
                "subscribed": True,
            }
        )
    return subscriptions
