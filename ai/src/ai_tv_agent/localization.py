"""Russian localisation of TMDB cards through the local Seerr metadata API.

Seerr forwards ``language=ru-RU`` to TMDB, so Russian titles/overviews and
production-country codes can be obtained even when KinoPoisk is unavailable or
its daily quota is exhausted. Country names are rendered in Russian with Babel;
these fields are stored in the candidate payload without changing its identity
or the owner's feedback/evaluation history.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from babel import Locale

from .config import VALID_CHANNELS
from .prompts import GENRE_NAMES_RU
from .seerr import SeerrClient, SeerrError
from .store import Store

# Short forms used in the AI-TV UI; everything else falls back to Babel's Russian territory names.
_COUNTRY_OVERRIDES = {
    "US": "США",
    "GB": "Великобритания",
    "KR": "Южная Корея",
    "HK": "Гонконг",
    "AE": "ОАЭ",
    "CZ": "Чехия",
    "TW": "Тайвань",
    "RU": "Россия",
    "SU": "СССР",
}
_RU_TERRITORIES = Locale("ru").territories
_TITLE_OVERRIDES = {
    # TMDB's ru-RU title is just the Latin marketing abbreviation.
    "tmdb:movie:911430": "Формула-1",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def country_name_ru(code: str, fallback: str = "") -> str:
    code = (code or "").strip().upper()
    name = _COUNTRY_OVERRIDES.get(code) or _RU_TERRITORIES.get(code)
    if not name or str(name).casefold().startswith("неизвест"):
        name = None
    return name or fallback or code


def _details_countries(details: dict[str, Any]) -> tuple[list[str], list[str]]:
    names: list[str] = []
    codes: list[str] = []
    for entry in details.get("productionCountries") or []:
        if not isinstance(entry, dict):
            continue
        code = str(entry.get("iso_3166_1") or "").strip().upper()
        if not code or code in codes:
            continue
        fallback = str(entry.get("name") or "").strip()
        codes.append(code)
        names.append(country_name_ru(code, fallback))
    if not codes:
        for raw_code in details.get("originCountry") or []:
            code = str(raw_code or "").strip().upper()
            if not code or code in codes:
                continue
            codes.append(code)
            names.append(country_name_ru(code))
    return names, codes


def _details_genres_ru(details: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for entry in details.get("genres") or []:
        if not isinstance(entry, dict):
            continue
        raw_id = entry.get("id")
        try:
            genre = GENRE_NAMES_RU.get(int(raw_id)) if raw_id is not None else None
        except (TypeError, ValueError):
            genre = None
        name = str(genre or entry.get("name") or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def build_tmdb_localization(
    payload: dict[str, Any], details: dict[str, Any], kind: str,
    candidate_id: str | None = None,
) -> dict[str, Any]:
    """Return an updated payload copy from a ``language=ru-RU`` Seerr detail."""
    updated = dict(payload)
    title_key = "title" if kind == "movie" else "name"
    original_key = "originalTitle" if kind == "movie" else "originalName"
    title = str(details.get(title_key) or "").strip()
    original = str(details.get(original_key) or "").strip()
    overview = str(details.get("overview") or "").strip()
    if title:
        updated["localized_title"] = title
    if original:
        updated["localized_original_title"] = original
    if overview:
        updated["localized_overview"] = overview[:2000]
    countries, country_codes = _details_countries(details)
    date = str(details.get("releaseDate") or details.get("firstAirDate") or "").strip()
    year = int(date[:4]) if len(date) >= 4 and date[:4].isdigit() else None
    if not countries and str(details.get("originalLanguage") or payload.get("original_language") or "").lower() == "ru":
        # A few Russian/Soviet animations have an empty productionCountries list in TMDB.
        country = "СССР" if year is not None and year < 1992 else "Россия"
        countries = [country]
        country_codes = ["SU" if country == "СССР" else "RU"]
    if countries:
        updated["localized_countries"] = countries
        updated["localized_country_codes"] = country_codes
    genres = _details_genres_ru(details)
    if genres:
        updated["localized_genres"] = genres
    if year is not None:
        updated["localized_year"] = year
    if candidate_id in _TITLE_OVERRIDES:
        updated["localized_title"] = _TITLE_OVERRIDES[candidate_id]
    try:
        if details.get("voteAverage") is not None:
            updated["rating"] = float(details["voteAverage"])
        if details.get("voteCount") is not None:
            updated["votes"] = int(details["voteCount"])
    except (TypeError, ValueError):
        pass
    updated["localization_source"] = "tmdb_ru-RU"
    updated["localized_at"] = _now()
    return updated


def localize_tmdb_candidates(
    store: Store,
    seerr: SeerrClient,
    *,
    channels: Iterable[str] | None = None,
    candidate_ids: set[str] | None = None,
    force: bool = False,
    workers: int = 6,
    progress: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Backfill Russian titles, overviews, genres and countries for TMDB cards."""
    selected = list(channels) if channels is not None else list(VALID_CHANNELS)
    counts = {"candidates": 0, "updated": 0, "skipped": 0, "errors": 0}
    targets: list[tuple[str, str, int, dict[str, Any]]] = []
    for channel in selected:
        for candidate in store.list_candidates(channel):
            candidate_id = candidate["candidate_id"]
            parts = candidate_id.split(":")
            if len(parts) != 3 or parts[0] != "tmdb" or parts[1] not in {"movie", "series"}:
                continue
            if candidate_ids is not None and candidate_id not in candidate_ids:
                continue
            counts["candidates"] += 1
            payload = candidate.get("payload") if isinstance(candidate.get("payload"), dict) else {}
            if not force and payload.get("localization_source") == "tmdb_ru-RU":
                counts["skipped"] += 1
                continue
            try:
                item_id = int(parts[2])
            except ValueError:
                counts["errors"] += 1
                continue
            targets.append((channel, parts[1], item_id, candidate))

    if not targets:
        return counts
    if progress:
        progress(f"Локализация TMDB: обрабатываю {len(targets)} карточек…")

    def fetch(target: tuple[str, str, int, dict[str, Any]]) -> dict[str, Any]:
        _channel, kind, item_id, _candidate = target
        return seerr.details(kind, item_id, language="ru-RU")

    with ThreadPoolExecutor(max_workers=max(1, min(int(workers), 8))) as pool:
        futures = {pool.submit(fetch, target): target for target in targets}
        for index, future in enumerate(as_completed(futures), 1):
            channel, kind, _item_id, candidate = futures[future]
            try:
                details = future.result()
                payload = candidate.get("payload") if isinstance(candidate.get("payload"), dict) else {}
                updated = build_tmdb_localization(
                    payload, details, kind, candidate_id=candidate["candidate_id"]
                )
                item = dict(updated)
                item["id"] = candidate["candidate_id"]
                item["title"] = candidate["title"]
                item["kind"] = candidate["kind"]
                store.upsert_candidates(
                    channel,
                    [item],
                    origin="harvest",
                    deactivate_missing=False,
                )
                counts["updated"] += 1
            except (SeerrError, KeyError, ValueError):
                counts["errors"] += 1
            if progress and (index % 25 == 0 or index == len(futures)):
                progress(
                    f"Локализация TMDB: {index}/{len(futures)}; обновлено {counts['updated']}, ошибок {counts['errors']}"
                )
    return counts
