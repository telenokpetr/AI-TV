"""Helpers for importing curated YouTube Kids candidates (metadata only)."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Iterable

from .store import Store

YOUTUBE_GROUPS = {
    "gaming_show": ("gaming", "Игровые шоу"),
    "kids_vlog": ("youtube", "Детские блоги"),
    "relax_beauty_health": ("youtube", "Красота и здоровье"),
}

# The pool comes from child-focused searches, but search results still need
# safety review. This is a conservative first-pass blocklist; the owner can
# additionally use blocked_candidate_ids or rate candidates as dislike.
UNSAFE = re.compile(
    r"хоррор|ужас|страшн|смерт|умер|убий|кров|нарк|секс|алко|сигарет|вейп|"
    r"порн|18\+|суицид|избиени|жесток|политик|новост|войн|стрельб|оружи|"
    r"дтп|авари|трагеди|похорон|психиатр|маньяк|каннибал",
    re.I,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def rejection_reason(result: dict[str, Any], *, min_duration: int = 120, min_views: int = 10000, group: str | None = None) -> str | None:
    if not result.get("video_id") or not str(result.get("title") or "").strip():
        return "нет id или названия"
    duration = result.get("duration")
    views = result.get("views")
    if not isinstance(duration, (int, float)) or not min_duration <= duration <= 14400:
        return "неподходящая длительность"
    if not isinstance(views, (int, float)) or views < min_views:
        return "слишком мало просмотров"
    title = str(result.get("title") or "")
    channel = str(result.get("channel") or "")
    # The conservative children's blocklist contains medical words such as
    # "секс" or "кровь" in legitimate adult gynecology titles. Relax picks are
    # curated manually, so only duration/views/language are enforced there.
    if group != "relax_beauty_health" and UNSAFE.search(title + " " + channel):
        return "стоп-слово в названии/канале"
    if not re.search(r"[А-Яа-яЁё]", title):
        return "нет русскоязычного названия"
    return None


def candidate_from_result(result: dict[str, Any], group: str) -> dict[str, Any]:
    """Convert a curated yt-dlp search result into the AI-TV candidate schema."""
    if group not in YOUTUBE_GROUPS:
        raise ValueError(f"Неизвестная группа YouTube: {group}")
    kind, _label = YOUTUBE_GROUPS[group]
    video_id = str(result["video_id"]).strip()
    title = str(result["title"]).strip()
    channel = str(result.get("channel") or "YouTube").strip()
    views = int(result.get("views") or 0)
    duration = int(result.get("duration") or 0)
    now = _now()
    return {
        "active": True,
        "adult": False,
        "age": None,
        "channel": channel,
        "channel_id": result.get("channel_id") or "",
        "date": "",
        "duration": duration,
        "eligible": True,
        "excluded": False,
        "files": 0,
        "id": f"youtube:{video_id}",
        "kind": kind,
        "original_title": "",
        "provider_id": video_id,
        "rating": None,
        "romance": False,
        "score": float(views),
        "source": f"YouTube / {channel}",
        "title": title,
        "updated": now,
        "uploader_id": result.get("uploader_id") or "",
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "views": views,
        "votes": None,
        "youtube_group": group,
    }


def import_youtube_candidates(
    store: Store,
    channel: str,
    results: Iterable[dict[str, Any]],
    *,
    group: str,
    max_new: int | None = None,
) -> dict[str, int]:
    """Insert metadata-only YouTube cards; existing ids are skipped by Store."""
    existing = {
        item["candidate_id"]
        for item in store.list_candidates(channel, active_only=False)
        if item["candidate_id"].startswith("youtube:")
    }
    candidates: list[dict[str, Any]] = []
    skipped = 0
    for result in results:
        video_id = str(result.get("video_id") or "").strip()
        candidate_id = f"youtube:{video_id}"
        if not video_id or candidate_id in existing:
            skipped += 1
            continue
        reason = rejection_reason(result, group=group)
        if reason:
            skipped += 1
            continue
        candidates.append(candidate_from_result(result, group))
        existing.add(candidate_id)
        if max_new is not None and len(candidates) >= max_new:
            break
    inserted = store.upsert_candidates(
        channel, candidates, origin="youtube", deactivate_missing=False
    ) if candidates else {"new": 0, "changed": 0}
    return {"selected": len(candidates), "new": int(inserted["new"]), "changed": int(inserted["changed"]), "skipped": skipped}
