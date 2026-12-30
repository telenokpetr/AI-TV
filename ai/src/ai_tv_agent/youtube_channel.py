"""Connect a public YouTube channel by URL and import its latest uploads.

This intentionally uses only public pages and the channel RSS feed.  No
Google OAuth token, password or private analytics data is requested or stored.
"""
from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx

from .config import ChannelProfile
from .store import Store

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}
CHANNEL_ID = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
HANDLE = re.compile(r"^@[A-Za-z0-9._-]{2,100}$")
PAGE_CHANNEL_ID = re.compile(
    r'(?:<link rel="canonical" href="https://www\.youtube\.com/channel/'
    r'|"channelId":"|"externalId":")(UC[A-Za-z0-9_-]{22})'
)
PAGE_TITLE = re.compile(
    r'<meta property="og:title" content="([^"]+)"', re.I
)
ATOM = "http://www.w3.org/2005/Atom"
MEDIA = "http://search.yahoo.com/mrss/"
YOUTUBE = "http://www.youtube.com/xml/schemas/2015"


class YouTubeChannelError(RuntimeError):
    """The connected channel could not be resolved or its feed read."""


def normalize_channel_url(value: str) -> str:
    """Return a canonical YouTube channel URL or raise a safe user error."""
    text = str(value or "").strip()
    if not text:
        raise ValueError("Укажите ссылку на YouTube-канал или его ID")
    if CHANNEL_ID.match(text):
        return f"https://www.youtube.com/channel/{text}"
    if text.startswith("@"):
        if not HANDLE.match(text):
            raise ValueError("Некорректный @handle YouTube-канала")
        return f"https://www.youtube.com/{text}"
    if "://" not in text:
        text = "https://" + text
    parsed = urlsplit(text)
    host = (parsed.hostname or "").lower()
    if host not in YOUTUBE_HOSTS:
        raise ValueError("Нужна ссылка именно на youtube.com (канал, @handle или /c/...)")
    path = re.sub(r"/+", "/", parsed.path or "/").rstrip("/")
    if path.startswith("/channel/"):
        channel_id = path.split("/", 2)[2].split("/", 1)[0]
        if not CHANNEL_ID.match(channel_id):
            raise ValueError("Некорректный ID YouTube-канала")
        return f"https://www.youtube.com/channel/{channel_id}"
    if path.startswith("/@") and HANDLE.match(path[1:]):
        return f"https://www.youtube.com{path}"
    if path.startswith(("/c/", "/user/")):
        name = path.split("/", 2)[2]
        if not re.fullmatch(r"[A-Za-z0-9._-]{2,100}", name):
            raise ValueError("Некорректное имя YouTube-канала")
        return f"https://www.youtube.com{path}"
    if path in {"/watch", "/shorts", "/live", "/playlist"} or host == "youtu.be":
        raise ValueError("Укажите ссылку на канал, а не на отдельное видео или плейлист")
    raise ValueError(
        "Поддерживается ссылка вида https://www.youtube.com/@handle "
        "или https://www.youtube.com/channel/UC…"
    )


def _page_title(page: str) -> str:
    match = PAGE_TITLE.search(page)
    if not match:
        return ""
    title = html.unescape(match.group(1)).strip()
    return re.sub(r"\s+-\s+YouTube$", "", title).strip()[:200]


def resolve_channel(
    client: httpx.Client, value: str
) -> tuple[str, str, str]:
    """Resolve a handle/vanity URL to (channel_id, title, canonical_url)."""
    url = normalize_channel_url(value)
    path = urlsplit(url).path
    direct = re.fullmatch(r"/channel/(UC[A-Za-z0-9_-]{22})", path)
    if direct:
        channel_id = direct.group(1)
        title = ""
        try:
            response = client.get(
                url, headers={"Accept-Language": "ru-RU,ru;q=0.9"}
            )
            if response.status_code == 200:
                title = _page_title(response.text)
        except httpx.HTTPError:
            title = ""
        return channel_id, title, url
    try:
        response = client.get(url, headers={"Accept-Language": "ru-RU,ru;q=0.9"})
    except httpx.HTTPError as error:
        raise YouTubeChannelError(
            f"YouTube недоступен: {type(error).__name__}"
        ) from error
    if response.status_code >= 400:
        raise YouTubeChannelError(
            f"YouTube вернул HTTP {response.status_code} для ссылки на канал"
        )
    match = PAGE_CHANNEL_ID.search(response.text)
    if not match:
        raise YouTubeChannelError("Не удалось определить ID канала по ссылке")
    channel_id = match.group(1)
    return (
        channel_id,
        _page_title(response.text),
        f"https://www.youtube.com/channel/{channel_id}",
    )


def parse_feed(
    xml_text: str, *, channel_id: str = "", fallback_title: str = ""
) -> list[dict[str, Any]]:
    """Parse YouTube's Atom/RSS feed into AI-TV candidate metadata."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as error:
        raise YouTubeChannelError("YouTube вернул некорректную RSS-ленту") from error
    feed_title = _text(root.find(f"{{{ATOM}}}title")) or fallback_title
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    results: list[dict[str, Any]] = []
    for entry in root.findall(f"{{{ATOM}}}entry"):
        video_id = _text(entry.find(f"{{{YOUTUBE}}}videoId")) or _text(
            entry.find(f"{{{ATOM}}}id")
        ).removeprefix("yt:video:")
        title = _text(entry.find(f"{{{ATOM}}}title"))
        if not video_id or not title:
            continue
        published = _text(entry.find(f"{{{ATOM}}}published"))
        group = entry.find(f"{{{MEDIA}}}group")
        description = _text(
            group.find(f"{{{MEDIA}}}description") if group is not None else None
        )
        author = _text(entry.find(f"{{{ATOM}}}author/{{{ATOM}}}name")) or feed_title
        views = 0
        if group is not None:
            community = group.find(f"{{{MEDIA}}}community")
            stats = (
                community.find(f"{{{MEDIA}}}statistics")
                if community is not None
                else None
            )
            try:
                views = int(str(stats.attrib.get("views") or 0)) if stats is not None else 0
            except ValueError:
                views = 0
        results.append(
            {
                "active": True,
                "adult": False,
                "age": None,
                "channel": author,
                "channel_id": channel_id,
                "date": published[:10],
                "duration": 0,
                "eligible": True,
                "excluded": False,
                "files": 0,
                "id": f"youtube:{video_id}",
                "kind": "youtube",
                "localized_overview": description[:900],
                "original_title": "",
                "provider_id": video_id,
                "rating": None,
                "romance": False,
                "score": float(views),
                "source": f"YouTube / {author}",
                "title": title[:250],
                "updated": now,
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "views": views,
                "votes": None,
                "youtube_group": "connected",
            }
        )
    return results


def _text(element: ET.Element | None) -> str:
    if element is None or element.text is None:
        return ""
    return " ".join(element.text.split()).strip()


def fetch_channel_videos(
    client: httpx.Client, channel_id: str, *, fallback_title: str = ""
) -> list[dict[str, Any]]:
    if not CHANNEL_ID.match(channel_id):
        raise ValueError("Некорректный ID YouTube-канала")
    try:
        response = client.get(
            "https://www.youtube.com/feeds/videos.xml",
            params={"channel_id": channel_id},
            headers={"Accept-Language": "ru-RU,ru;q=0.9"},
        )
    except httpx.HTTPError as error:
        raise YouTubeChannelError(
            f"Не удалось получить RSS-ленту YouTube: {type(error).__name__}"
        ) from error
    if response.status_code >= 400:
        raise YouTubeChannelError(
            f"RSS-лента YouTube вернула HTTP {response.status_code}"
        )
    return parse_feed(
        response.text, channel_id=channel_id, fallback_title=fallback_title
    )


def import_videos(
    store: Store, channel: str, videos: list[dict[str, Any]]
) -> dict[str, int]:
    if not videos:
        return {"selected": 0, "new": 0, "changed": 0}
    result = store.upsert_candidates(
        channel, videos, origin="youtube", deactivate_missing=False
    )
    return {
        "selected": len(videos),
        "new": int(result["new"]),
        "changed": int(result["changed"]),
    }


def connect_youtube_channel(
    store: Store,
    channel: str,
    profile: ChannelProfile,
    value: str,
    *,
    client: httpx.Client | None = None,
    max_videos: int = 25,
) -> dict[str, Any]:
    """Resolve a public channel, import recent videos and return new profile."""
    owned = client is None
    if client is None:
        client = httpx.Client(
            timeout=httpx.Timeout(20.0, connect=8.0),
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        )
    try:
        channel_id, title, canonical = resolve_channel(client, value)
        videos = fetch_channel_videos(
            client, channel_id, fallback_title=title
        )[:max_videos]
    finally:
        if owned:
            client.close()
    imported = import_videos(store, channel, videos)
    updated = profile.model_copy(
        update={
            "youtube_url": canonical,
            "youtube_channel_id": channel_id,
            "youtube_title": title,
        }
    )
    return {
        "profile": updated,
        "channel_id": channel_id,
        "channel_title": title,
        "url": canonical,
        "videos": imported,
    }


def sync_connected_youtube(
    store: Store,
    channel: str,
    profile: ChannelProfile,
    *,
    client: httpx.Client | None = None,
    max_videos: int = 25,
) -> dict[str, Any]:
    """Refresh the latest public videos for an already connected channel."""
    if not profile.youtube_channel_id:
        if not profile.youtube_url:
            raise YouTubeChannelError("YouTube-канал не подключён")
        return connect_youtube_channel(
            store, channel, profile, profile.youtube_url, client=client,
            max_videos=max_videos,
        )
    owned = client is None
    if client is None:
        client = httpx.Client(
            timeout=httpx.Timeout(20.0, connect=8.0),
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        )
    try:
        videos = fetch_channel_videos(
            client, profile.youtube_channel_id, fallback_title=profile.youtube_title
        )[:max_videos]
    finally:
        if owned:
            client.close()
    imported = import_videos(store, channel, videos)
    return {
        "profile": profile,
        "channel_id": profile.youtube_channel_id,
        "channel_title": profile.youtube_title,
        "url": profile.youtube_url,
        "videos": imported,
    }
