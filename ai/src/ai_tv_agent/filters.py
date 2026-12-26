from __future__ import annotations

import re
from typing import Any

from .config import ChannelProfile
from .store import Store

RUSSIAN_TV_SOURCES = {"Ю", "Домашний"}
BEAUTY_HEALTH = re.compile(
    r"красот|здоров|похуд|космет|макияж|фитнес|диет|wellness|beauty|health",
    re.I,
)


def _payload(candidate: dict[str, Any]) -> dict[str, Any]:
    payload = candidate.get("payload")
    return payload if isinstance(payload, dict) else candidate


def candidate_year(
    candidate: dict[str, Any], enrichment: dict[str, Any] | None = None
) -> int | None:
    """Return a release year from TMDB data, falling back to KinoPoisk."""
    payload = _payload(candidate)
    for key in ("date", "year"):
        value = payload.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if len(text) >= 4 and text[:4].isdigit():
            return int(text[:4])
    if enrichment:
        value = enrichment.get("year")
        try:
            if value is not None:
                return int(str(value)[:4])
        except (TypeError, ValueError):
            pass
    return None


def _beauty_or_health(
    candidate: dict[str, Any], enrichment: dict[str, Any] | None
) -> bool:
    payload = _payload(candidate)
    enrichment = enrichment or {}
    parts = [
        payload.get("title"),
        payload.get("original_title"),
        enrichment.get("short_description"),
    ]
    parts += list(enrichment.get("genres") or [])
    return bool(BEAUTY_HEALTH.search(" ".join(str(part or "") for part in parts)))


def qualification_reasons(
    candidate: dict[str, Any],
    profile: ChannelProfile,
    enrichment: dict[str, Any] | None = None,
) -> list[str]:
    """Return human-readable reasons why a candidate fails hard filters.

    Empty list means the candidate may be evaluated / shown. The soft
    language preference for Relax is evaluated by the LLM and is not a hard
    rejection here: KinoPoisk can confirm Russian origin, while the owner
    explicitly allows non-Russian beauty/health programs.
    """
    payload = _payload(candidate)
    kind = str(payload.get("kind") or candidate.get("kind") or "")
    reasons: list[str] = []
    if profile.allowed_kinds is not None and kind not in profile.allowed_kinds:
        reasons.append(f"тип «{kind or '?'}» не разрешён для канала")

    year = candidate_year(candidate, enrichment)
    if profile.min_year is not None:
        if year is None:
            reasons.append("год выпуска не установлен")
        elif year < profile.min_year:
            reasons.append(f"год {year} < {profile.min_year}")

    if profile.required_genres_any:
        genres = {int(g) for g in (payload.get("genres") or []) if str(g).isdigit()}
        if not genres.intersection(profile.required_genres_any):
            reasons.append("нет обязательного жанра (анимация, genre id 16)")

    if kind in {"movie", "series"}:
        rating = payload.get("rating")
        votes = payload.get("votes")
        if profile.min_tmdb_rating is not None:
            if rating is None or float(rating) < profile.min_tmdb_rating:
                reasons.append(
                    f"рейтинг TMDB {rating if rating is not None else '—'} < {profile.min_tmdb_rating}"
                )
        if profile.min_tmdb_votes is not None:
            if votes is None or int(votes) < profile.min_tmdb_votes:
                reasons.append(
                    f"голосов TMDB {votes if votes is not None else '—'} < {profile.min_tmdb_votes}"
                )
        if profile.age_max is not None:
            age = payload.get("age")
            if age is None or int(age) > profile.age_max:
                reasons.append(
                    f"возрастной рейтинг {age if age is not None else 'неизвестен'} > {profile.age_max}"
                )
    if profile.require_russian:
        enrichment = enrichment or {}
        if enrichment.get("matched"):
            if not enrichment.get("russian") and not _beauty_or_health(
                candidate, enrichment
            ):
                countries = ", ".join(enrichment.get("countries") or []) or "страна не указана"
                reasons.append(f"не русский по КиноПоиску ({countries})")
        elif str(payload.get("source") or "") not in RUSSIAN_TV_SOURCES:
            reasons.append("происхождение не подтверждено КиноПоиском")
    return reasons


def qualified_candidates(
    store: Store,
    channel: str,
    profile: ChannelProfile,
    enrichments: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Split active candidates into qualified and rejected, with reasons."""
    enrichments = enrichments or {}
    accepted: list[dict[str, Any]] = []
    rejected: dict[str, list[str]] = {}
    for candidate in store.list_candidates(channel):
        candidate_id = candidate["candidate_id"]
        payload = candidate.get("payload") if isinstance(candidate.get("payload"), dict) else {}
        if payload.get("manual_channel_include") is True:
            # Explicit owner action: duplicate a card/rating into this channel
            # even if automatic filters (year, language, age, blocked list) differ.
            accepted.append(candidate)
            continue
        if candidate_id in profile.blocked_candidate_ids:
            rejected[candidate_id] = ["исключён пользователем из подборки"]
            continue
        reasons = qualification_reasons(
            candidate, profile, enrichments.get(candidate_id)
        )
        if reasons:
            rejected[candidate_id] = reasons
        else:
            accepted.append(candidate)
    return accepted, rejected
