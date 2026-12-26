from __future__ import annotations

import hashlib
import html
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from .config import Settings
from .pipeline import report_rows
from .store import Store

MANIFEST_NAME = "manifest.json"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"
YOUTUBE_ID = re.compile(r"^youtube:([A-Za-z0-9_-]{6,})$")
YT_DESC = re.compile(r'"shortDescription":"((?:\\.|[^"\\])*)","isCrawlable"')
YT_URL = re.compile(r"https?://\S+|www\.\S+", re.I)
YT_TIMECODE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?\b")
YT_PROMO = re.compile(
    r"(подпис(?:ывай|ывайтесь|ишься|итесь|ка)|ставь\s+лайк|ставь\s+ЛАЙК|"
    r"наш(?:его)?\s+(?:\w+\s+)?(?:сайт|канал)|мой\s+сайт|мои\s+аккаунты|"
    r"мы\s+в\s+(?:likee|tiktok|вк|вконтакте)|tiktok\.com|likee\.video|t\.me|"
    r"vk\.com|instagram\.com|дискорд|стать\s+спонсором|промокод|телеграм|"
    r"переходи\s+по\s+ссылке|наш\s+магазин|реклама)",
    re.I,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _slug(candidate_id: str) -> str:
    return hashlib.sha1(candidate_id.encode("utf-8")).hexdigest()[:20]


def _clean_text(value: Any, limit: int = 900) -> str:
    text = html.unescape(str(value or ""))
    text = text.replace("\u200b", "").replace("\xa0", " ")
    lines = [" ".join(line.split()) for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _clean_youtube_description(value: Any) -> str:
    """Drop link farms, timestamps and promo lines; keep the human synopsis."""
    kept: list[str] = []
    for raw_line in html.unescape(str(value or "")).splitlines():
        line = " ".join(raw_line.split()).strip()
        if not line or YT_TIMECODE.match(line):
            continue
        without_url = YT_URL.sub("", line).strip(" \t►▶-—•")
        if not without_url:
            continue
        if without_url != line and len(without_url) < 40:
            continue
        promo = YT_PROMO.search(without_url)
        if promo:
            prefix = without_url[: promo.start()].strip(" \t►▶-—•,;")
            if len(prefix) < 45 or len(re.findall(r"[A-Za-zА-Яа-яЁё0-9]", prefix)) < 25:
                continue
            without_url = prefix
        if without_url.count("#") and len(re.sub(r"#\w+", "", without_url).strip()) < 20:
            continue
        if len(re.findall(r"[A-Za-zА-Яа-яЁё0-9]", without_url)) < 12:
            continue
        kept.append(without_url)
    return _clean_text("\n".join(kept), limit=750)


def _load_manifest(assets_dir: Path) -> dict[str, Any]:
    path = assets_dir / MANIFEST_NAME
    if not path.exists():
        return {"items": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"items": {}}
    return data if isinstance(data.get("items"), dict) else {"items": {}}


def _save_manifest(assets_dir: Path, manifest: dict[str, Any]) -> None:
    assets_dir.mkdir(parents=True, exist_ok=True)
    path = assets_dir / MANIFEST_NAME
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _extension(content_type: str, default: str = ".jpg") -> str:
    content_type = (content_type or "").lower()
    if "png" in content_type:
        return ".png"
    if "webp" in content_type:
        return ".webp"
    if "gif" in content_type:
        return ".gif"
    return default


def _fetch_youtube_meta(client: httpx.Client, video_id: str) -> dict[str, str]:
    description = ""
    try:
        response = client.get(
            f"https://www.youtube.com/watch?v={video_id}&hl=ru",
            headers={"User-Agent": USER_AGENT, "Accept-Language": "ru-RU,ru;q=0.9"},
        )
        if response.status_code == 200:
            match = YT_DESC.search(response.text)
            if match:
                try:
                    description = _clean_youtube_description(json.loads('"' + match.group(1) + '"'))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    description = ""
    except httpx.HTTPError:
        description = ""
    return {"description": description}


def _fetch_tmdb_meta(client: httpx.Client, settings: Settings, candidate_id: str) -> dict[str, str]:
    parts = candidate_id.split(":")
    if len(parts) != 3 or parts[0] != "tmdb":
        return {"image_url": "", "description": ""}
    _, kind, raw_id = parts
    section = "tv" if kind == "series" else "movie"
    base = settings.runtime.seerr_url.rstrip("/") + "/api/v1/"
    try:
        response = client.get(
            f"{base}{section}/{raw_id}",
            params={"language": "ru-RU"},
            headers={
                "X-Api-Key": settings.runtime.seerr_api_key,
                "Accept-Language": "ru",
                "User-Agent": USER_AGENT,
            },
        )
        data = response.json() if response.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    poster = str(data.get("posterPath") or "")
    image_url = f"https://image.tmdb.org/t/p/w500{poster}" if poster.startswith("/") else ""
    return {"image_url": image_url, "description": _clean_text(data.get("overview"))}


def _fetch_kinopoisk_meta(
    client: httpx.Client, settings: Settings, kp_id: Any
) -> dict[str, str]:
    if not kp_id:
        return {"image_url": "", "description": ""}
    try:
        response = client.get(
            f"https://api.poiskkino.dev/v1.4/movie/{kp_id}",
            headers={
                "X-API-KEY": settings.runtime.kinopoisk_token,
                "User-Agent": USER_AGENT,
            },
        )
        data = response.json() if response.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    poster = data.get("poster") if isinstance(data.get("poster"), dict) else {}
    image_url = str(poster.get("url") or poster.get("previewUrl") or "")
    return {"image_url": image_url, "description": _clean_text(data.get("description"))}


def _download_image(client: httpx.Client, url: str) -> tuple[bytes, str] | None:
    try:
        response = client.get(url, headers={"User-Agent": USER_AGENT})
    except httpx.HTTPError:
        return None
    content_type = response.headers.get("content-type", "")
    if response.status_code == 200 and response.content and "image/" in content_type.lower():
        return response.content, _extension(content_type)
    return None


def _resolve_item(
    client: httpx.Client,
    settings: Settings,
    assets_dir: Path,
    candidate: dict[str, Any],
    row: dict[str, Any],
    existing: dict[str, Any] | None,
) -> dict[str, Any]:
    candidate_id = str(candidate["candidate_id"])
    payload = candidate.get("payload") if isinstance(candidate.get("payload"), dict) else {}
    enrichment = candidate.get("enrichment") if isinstance(candidate.get("enrichment"), dict) else {}
    record: dict[str, Any] = dict(existing or {})
    record.setdefault("description", "")
    record.setdefault("image", None)
    record["updated_at"] = _now()

    need_image = not record.get("image") or not (assets_dir / str(record["image"])).is_file()
    need_description = not record.get("description")
    image_url = ""
    description = ""

    yt = YOUTUBE_ID.match(candidate_id)
    if yt:
        video_id = yt.group(1)
        if need_description:
            description = _fetch_youtube_meta(client, video_id).get("description", "")
        if need_image:
            for thumb in (
                f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg",
                f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            ):
                image_url = thumb
                downloaded = _download_image(client, thumb)
                if downloaded:
                    body, ext = downloaded
                    filename = _slug(candidate_id) + ext
                    (assets_dir / filename).write_bytes(body)
                    record["image"] = filename
                    record["image_url"] = thumb
                    record["image_checked_at"] = _now()
                    break
    else:
        if candidate_id.startswith("tmdb:"):
            meta = _fetch_tmdb_meta(client, settings, candidate_id)
        else:
            meta = _fetch_kinopoisk_meta(client, settings, enrichment.get("kp_id"))
        if need_description:
            description = meta.get("description", "")
        if need_image:
            image_url = meta.get("image_url", "")
            if image_url:
                downloaded = _download_image(client, image_url)
                if downloaded:
                    body, ext = downloaded
                    filename = _slug(candidate_id) + ext
                    (assets_dir / filename).write_bytes(body)
                    record["image"] = filename
                    record["image_url"] = image_url
                    record["image_checked_at"] = _now()

    if need_description and description:
        record["description"] = description
    if not record.get("description") and row.get("description_ru"):
        record["description"] = _clean_text(row["description_ru"])
    return record


def ensure_panel_assets(
    settings: Settings,
    store: Store,
    assets_dir: Path,
    *,
    force: bool = False,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Cache posters/thumbnails and YouTube descriptions used by the panel."""
    assets_dir = Path(assets_dir)
    assets_dir.mkdir(parents=True, exist_ok=True)
    manifest = _load_manifest(assets_dir)
    records: dict[str, Any] = manifest["items"]
    enrichments = {channel: store.enrichments(channel) for channel in settings.agent.channels}
    candidates_to_resolve: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for channel in settings.agent.channels:
        for row in report_rows(
            settings,
            store,
            channel,
            top=None,
            include_disliked=True,
            include_unrated=True,
        ):
            cid = row["candidate_id"]
            if not force and cid in records:
                rec = records[cid]
                if (not rec.get("image") or (assets_dir / str(rec["image"])).is_file()) and (
                    rec.get("description") or row.get("description_ru")
                ):
                    continue
            candidate = store.get_candidate(channel, cid)
            if not candidate:
                continue
            candidate["enrichment"] = enrichments[channel].get(cid)
            candidates_to_resolve.append((candidate, row))

    if not candidates_to_resolve:
        return manifest
    if progress:
        progress(f"Ассеты панели: обрабатываю {len(candidates_to_resolve)} карточек…")

    timeout = httpx.Timeout(25.0, connect=8.0)
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {
                pool.submit(
                    _resolve_item,
                    client,
                    settings,
                    assets_dir,
                    candidate,
                    row,
                    None if force else records.get(candidate["candidate_id"]),
                ): candidate["candidate_id"]
                for candidate, row in candidates_to_resolve
            }
            for index, future in enumerate(as_completed(futures), 1):
                cid = futures[future]
                try:
                    record = future.result()
                except Exception as error:  # one failed poster must not break the panel
                    record = dict(records.get(cid) or {})
                    record["error"] = f"{type(error).__name__}: {error}"
                records[cid] = record
                if progress and (index % 10 == 0 or index == len(futures)):
                    progress(f"Ассеты панели: {index}/{len(futures)}")
    manifest["updated_at"] = _now()
    _save_manifest(assets_dir, manifest)
    return manifest
