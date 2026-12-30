from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable

import httpx

from .config import ChannelProfile, Settings
from .filters import qualification_reasons
from .store import Store


class SeerrError(RuntimeError):
    pass


class SeerrClient:
    """Client for the Seerr/TMDB metadata API of the AI-TV installation."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout_s: float = 30,
        connect_timeout_s: float = 5,
        max_retries: int = 2,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not base_url or not api_key:
            raise SeerrError(
                "SEERR_URL или SEERR_API_KEY не заданы в .env"
            )
        self.max_retries = max_retries
        self._sleep = sleep
        self._client = httpx.Client(
            base_url=base_url.rstrip("/") + "/api/v1/",
            headers={
                "X-Api-Key": api_key,
                "Accept": "application/json",
                "Accept-Language": "ru",
            },
            timeout=httpx.Timeout(timeout_s, connect=connect_timeout_s),
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "SeerrClient":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        for attempt in range(self.max_retries + 1):
            try:
                response = self._client.get(path, params=params)
            except (httpx.TimeoutException, httpx.TransportError) as error:
                if attempt < self.max_retries:
                    self._sleep(0.2 * (2**attempt))
                    continue
                raise SeerrError(f"Seerr недоступен: {type(error).__name__}") from error
            if response.status_code in {401, 403}:
                raise SeerrError(
                    f"Seerr отклонил API-ключ (HTTP {response.status_code})"
                )
            if response.status_code == 429 or response.status_code >= 500:
                if attempt < self.max_retries:
                    self._sleep(0.2 * (2**attempt))
                    continue
                raise SeerrError(
                    f"Seerr временно недоступен: HTTP {response.status_code}"
                )
            if response.status_code != 200:
                raise SeerrError(
                    f"Seerr вернул HTTP {response.status_code} на {path}"
                )
            try:
                data = response.json()
            except ValueError as error:
                raise SeerrError("Seerr вернул не JSON") from error
            if not isinstance(data, dict):
                raise SeerrError("Seerr вернул неожиданный ответ")
            return data
        raise SeerrError("Seerr недоступен")

    def discover(self, kind: str, params: dict[str, Any]) -> dict[str, Any]:
        endpoint = "discover/movies" if kind == "movie" else "discover/tv"
        return self._get_json(endpoint, params)

    def details(
        self, kind: str, item_id: int, *, language: str | None = None
    ) -> dict[str, Any]:
        endpoint = ("movie/" if kind == "movie" else "tv/") + str(item_id)
        params = {"language": language} if language else None
        return self._get_json(endpoint, params)


def age_value(value: Any) -> int | None:
    text = str(value or "").strip().upper()
    fixed = {
        "G": 0,
        "PG": 6,
        "TV-Y": 0,
        "TV-Y7": 7,
        "TV-G": 0,
        "TV-PG": 12,
        "PG-13": 13,
        "TV-14": 14,
        "R": 17,
        "NC-17": 18,
        "TV-MA": 18,
    }
    if text in fixed:
        return fixed[text]
    import re

    match = re.fullmatch(r"(?:RU[: -]*)?(\d{1,2})\+?", text)
    return int(match[1]) if match else None


def certification(kind: str, details: dict[str, Any]) -> int | None:
    """Use the same RU/US age lookup as the NAS curation gateway."""
    if kind == "movie":
        ratings = (details.get("releases") or {}).get("results") or []
    else:
        ratings = (details.get("contentRatings") or {}).get("results") or []
    for country in ("RU", "US"):
        for entry in ratings:
            if entry.get("iso_3166_1") != country:
                continue
            values = entry.get("release_dates", []) if kind == "movie" else [entry]
            ages = []
            for value in values:
                text = value.get("certification") or value.get("rating")
                age = age_value(text)
                if age is not None:
                    ages.append(age)
            if ages:
                return max(ages)
    return None


def row_to_candidate(
    row: dict[str, Any],
    kind: str,
    *,
    age: int | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    item_id = int(row["id"])
    date = row.get("releaseDate") if kind == "movie" else row.get("firstAirDate")
    genres = [int(g) for g in (row.get("genreIds") or [])]
    rating = float(row.get("voteAverage") or 0)
    votes = int(row.get("voteCount") or 0)
    return {
        "id": f"tmdb:{kind}:{item_id}",
        "provider_id": str(item_id),
        "title": row.get("title") if kind == "movie" else row.get("name"),
        "original_title": (
            row.get("originalTitle") if kind == "movie" else row.get("originalName")
        )
        or "",
        "kind": kind,
        "source": "TMDB / Seerr",
        "rating": rating,
        "votes": votes,
        "genres": genres,
        "date": date or "",
        "adult": bool(row.get("adult")),
        "romance": 10749 in genres or 10766 in genres,
        "original_language": row.get("originalLanguage") or "",
        "popularity": row.get("popularity"),
        "url": f"https://www.themoviedb.org/{'movie' if kind == 'movie' else 'tv'}/{item_id}",
        "score": rating,
        "age": age,
        "active": True,
        "excluded": False,
        "files": 0,
        "eligible": True,
        "updated": now or datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _harvest_queries(channel: str, profile: ChannelProfile) -> list[tuple[str, dict[str, Any]]]:
    def defined(values: dict[str, Any]) -> dict[str, Any]:
        # TMDB/Seerr rejects null query values with HTTP 400. Optional channel
        # limits should be omitted rather than serialized as None.
        return {key: value for key, value in values.items() if value is not None}

    min_year = f"{profile.min_year}-01-01" if profile.min_year is not None else None
    if channel == "my":
        base = {
            "sortBy": "popularity.desc",
            "voteAverageGte": profile.min_tmdb_rating,
            "voteCountGte": profile.min_tmdb_votes,
        }
        return [
            ("movie", defined({**base, "primaryReleaseDateGte": min_year})),
            ("series", defined({**base, "firstAirDateGte": min_year})),
        ]
    if channel == "kids":
        # Kids is a Russian-language children's channel. Its profile has no
        # rating/votes/year thresholds, so only genuinely applicable parameters
        # are sent. "language=ru" is what the Seerr proxy maps to Russian
        # original-language animation for this endpoint.
        base = {
            "sortBy": "popularity.desc",
            "language": "ru",
            "genre": "16",
            "voteAverageGte": profile.min_tmdb_rating,
            "voteCountGte": profile.min_tmdb_votes,
        }
        return [
            ("movie", defined({**base, "primaryReleaseDateGte": min_year})),
            ("series", defined({**base, "firstAirDateGte": min_year})),
        ]
    if channel == "relax":
        return [
            (
                "movie",
                defined({
                    "sortBy": "popularity.desc",
                    "primaryReleaseDateGte": min_year,
                    "language": "ru",
                    "genre": "10749",
                }),
            ),
            (
                "series",
                defined({
                    "sortBy": "popularity.desc",
                    "firstAirDateGte": min_year,
                    "language": "ru",
                    "genre": "18|10766",
                }),
            ),
        ]
    # Dashboard-created channels do not have bespoke TMDB filters.  Reuse the
    # survey limits so a new channel can still pull a starter pool when Seerr
    # is available; the YouTube share is filled by its connected channel.
    base = {
        "sortBy": "popularity.desc",
        "voteAverageGte": profile.min_tmdb_rating,
        "voteCountGte": profile.min_tmdb_votes,
    }
    if profile.require_russian:
        base["language"] = "ru"
    queries: list[tuple[str, dict[str, Any]]] = []
    if profile.source_mix.movies > 0:
        queries.append(
            (
                "movie",
                defined({**base, "primaryReleaseDateGte": min_year}),
            )
        )
    if profile.source_mix.series > 0:
        queries.append(
            (
                "series",
                defined({**base, "firstAirDateGte": min_year}),
            )
        )
    return queries


def harvest_channel(
    settings: Settings,
    store: Store,
    seerr: SeerrClient,
    channel: str,
    *,
    pages: int = 1,
    max_new: int | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Read extra Seerr/TMDB candidates and store only new qualifying ones."""
    profile = settings.agent.channels[channel]
    existing = {
        item["candidate_id"] for item in store.list_candidates(channel, active_only=False)
    }
    accepted: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    counts = {
        "pages": 0,
        "fetched": 0,
        "skipped_by_filter": 0,
        "new": 0,
        "changed": 0,
    }
    for kind, base_params in _harvest_queries(channel, profile):
        for page in range(1, pages + 1):
            data = seerr.discover(kind, {**base_params, "page": page})
            rows = data.get("results") or []
            counts["pages"] += 1
            counts["fetched"] += len(rows)
            for row in rows:
                if not isinstance(row, dict) or not row.get("id"):
                    continue
                candidate = row_to_candidate(row, kind)
                if channel == "kids":
                    try:
                        details = seerr.details(kind, int(row["id"]))
                    except SeerrError:
                        counts["skipped_by_filter"] += 1
                        continue
                    candidate["age"] = certification(kind, details)
                reasons = qualification_reasons(candidate, profile)
                if channel == "relax":
                    # KinoPoisk nationality is checked later by the enrich step.
                    reasons = [
                        reason
                        for reason in reasons
                        if "происхождение не подтверждено" not in reason
                    ]
                if reasons:
                    counts["skipped_by_filter"] += 1
                    continue
                candidate_id = candidate["id"]
                if candidate_id in existing or candidate_id in seen_ids:
                    continue
                seen_ids.add(candidate_id)
                accepted.append(candidate)
                if max_new is not None and len(accepted) >= max_new:
                    break
            if progress:
                progress(
                    f"[{channel}] Seerr {kind} стр.{page}: получено {len(rows)}, "
                    f"новых после фильтра {len(accepted)}"
                )
            if max_new is not None and len(accepted) >= max_new:
                break
            total_pages = int(data.get("totalPages") or 0)
            if total_pages and page >= total_pages:
                break
        if max_new is not None and len(accepted) >= max_new:
            break
    if max_new is not None:
        accepted = accepted[:max_new]
    if accepted:
        inserted = store.upsert_candidates(
            channel,
            accepted,
            origin="harvest",
            deactivate_missing=False,
        )
        counts["new"] = inserted["new"]
        counts["changed"] = inserted["changed"]
    return counts
