from __future__ import annotations

import math
import re
import unicodedata
from typing import Any, Callable

import httpx

from .config import ChannelProfile, Settings
from .filters import qualified_candidates
from .store import Store


class KinopoiskError(RuntimeError):
    pass


def normalize_title(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold().replace("ё", "е")
    return re.sub(r"[^0-9a-zа-я]+", "", text)


class KinopoiskClient:
    """Small client for the public api.kinopoisk.dev v1.4 search endpoint."""

    def __init__(
        self,
        token: str,
        *,
        # api.kinopoisk.dev redirects here with HTTP 301. Using the target
        # directly keeps httpx from treating the redirect as an error.
        base_url: str = "https://api.poiskkino.dev",
        timeout_s: float = 20,
        transport: httpx.BaseTransport | None = None,
    ):
        if not token:
            raise KinopoiskError(
                "KINOPOISK_TOKEN не задан в .env — Кинопоиск недоступен"
            )
        self._client = httpx.Client(
            base_url=base_url.rstrip("/") + "/",
            headers={"X-API-KEY": token, "Accept": "application/json"},
            timeout=httpx.Timeout(timeout_s, connect=5),
            transport=transport,
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "KinopoiskClient":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def search(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        try:
            response = self._client.get(
                "v1.4/movie/search",
                params={"page": 1, "limit": limit, "query": query},
            )
        except httpx.HTTPError as error:
            raise KinopoiskError(
                "Кинопоиск недоступен: " + type(error).__name__
            ) from error
        if response.status_code == 401:
            raise KinopoiskError("Кинопоиск отклонил токен (HTTP 401)")
        if response.status_code == 403:
            raise KinopoiskError("Кинопоиск запретил запрос (HTTP 403)")
        if response.status_code == 429:
            raise KinopoiskError(
                "Кинопоиск: исчерпан дневной лимит запросов (HTTP 429)"
            )
        if response.status_code != 200:
            raise KinopoiskError(
                f"Кинопоиск вернул HTTP {response.status_code}"
            )
        try:
            data = response.json()
        except ValueError as error:
            raise KinopoiskError("Кинопоиск вернул не JSON") from error
        docs = data.get("docs") if isinstance(data, dict) else None
        if docs is None:
            return []
        if not isinstance(docs, list):
            raise KinopoiskError("Кинопоиск вернул неожиданный ответ")
        return [doc for doc in docs if isinstance(doc, dict)]


def _lookup_queries(candidate: dict[str, Any]) -> list[str]:
    payload = candidate.get("payload") or candidate
    values = [payload.get("title"), payload.get("original_title")]
    queries: list[str] = []
    for value in values:
        text = " ".join(str(value or "").split())
        if not text:
            continue
        variants = [text]
        if re.search(r"[-–—:;,.!?«»\"()/]", text):
            variants.append(re.sub(r"[-–—:;,.!?«»\"()/]+", " ", text).strip())
        for variant in variants:
            if variant and variant.casefold() not in {q.casefold() for q in queries}:
                queries.append(variant)
    return queries[:4]


def _doc_names(doc: dict[str, Any]) -> set[str]:
    values = [doc.get("name"), doc.get("alternativeName"), doc.get("enName")]
    values += [
        item.get("name")
        for item in (doc.get("names") or [])
        if isinstance(item, dict)
    ]
    return {normalize_title(value) for value in values if value}


def _compatible_kind(candidate_kind: str, doc: dict[str, Any]) -> bool:
    is_series = bool(doc.get("isSeries")) or doc.get("type") in {
        "tv-series",
        "animated-series",
        "anime",
        "mini-series",
    }
    if candidate_kind in {"series", "show"}:
        return is_series
    if candidate_kind == "movie":
        return not is_series
    return True


def _select_match(
    candidate: dict[str, Any], docs: list[dict[str, Any]]
) -> dict[str, Any] | None:
    payload = candidate.get("payload") or candidate
    targets = {
        normalize_title(payload.get("title")),
        normalize_title(payload.get("original_title")),
    } - {""}
    kind = str(payload.get("kind") or candidate.get("kind") or "")
    wanted_year = None
    date = str(payload.get("date") or "")
    if date[:4].isdigit():
        wanted_year = int(date[:4])
    candidates = []
    for doc in docs:
        if not _compatible_kind(kind, doc):
            continue
        names = _doc_names(doc)
        exact = bool(targets.intersection(names))
        prefix = bool(
            not exact
            and any(
                len(target) >= 4
                and any(
                    name.startswith(target) and len(name) > len(target) + 2
                    for name in names
                )
                for target in targets
            )
        )
        if not exact and not prefix:
            continue
        year = doc.get("year")
        if (
            wanted_year is not None
            and isinstance(year, int)
            and abs(year - wanted_year) > 2
        ):
            # Same/similar title but a different, often much older, namesake.
            continue
        score = 50.0 if exact else 0.0
        if wanted_year is not None and isinstance(year, int):
            score -= abs(year - wanted_year) * 50
        votes = ((doc.get("votes") or {}).get("kp")) or 0
        if isinstance(votes, (int, float)):
            score += math.log10(1 + max(0.0, float(votes)))
        candidates.append((score, doc))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _document_payload(doc: dict[str, Any]) -> dict[str, Any]:
    countries = [
        str(item.get("name") or "").strip()
        for item in (doc.get("countries") or [])
        if isinstance(item, dict) and item.get("name")
    ]
    genres = [
        str(item.get("name") or "").strip()
        for item in (doc.get("genres") or [])
        if isinstance(item, dict) and item.get("name")
    ]
    russian = any(name.casefold() == "россия" for name in countries)
    return {
        "matched": True,
        "kp_id": doc.get("id"),
        "name": doc.get("name") or doc.get("alternativeName") or "",
        "alternative_name": doc.get("alternativeName") or "",
        "en_name": doc.get("enName") or "",
        "year": doc.get("year"),
        "type": doc.get("type") or "",
        "is_series": bool(doc.get("isSeries")),
        "countries": countries,
        "genres": genres,
        "russian": russian,
        "short_description": str(
            doc.get("shortDescription") or doc.get("description") or ""
        ).strip()[:500],
    }


def enrich_channel(
    settings: Settings,
    store: Store,
    kinopoisk: KinopoiskClient,
    channel: str,
    *,
    force: bool = False,
    limit: int | None = None,
    qualified_only: bool = False,
    candidate_ids: set[str] | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Resolve KinoPoisk country/year metadata for one channel's candidates.

    Results are cached in the ``enrichment`` table. Existing successful
    lookups and confirmed misses are reused unless ``force`` is true. Pass
    ``candidate_ids`` to limit network lookups to a freshly harvested batch.
    """
    if channel not in settings.agent.channels:
        raise ValueError(f"Неизвестный канал {channel}")
    profile: ChannelProfile = settings.agent.channels[channel]
    if qualified_only:
        candidates, _rejected = qualified_candidates(
            store, channel, profile, store.enrichments(channel)
        )
    else:
        candidates = store.list_candidates(channel)
    if candidate_ids is not None:
        candidates = [
            candidate
            for candidate in candidates
            if candidate["candidate_id"] in candidate_ids
        ]
    counts = {"candidates": len(candidates), "looked_up": 0, "matched": 0, "not_found": 0, "errors": 0, "skipped": 0}
    pending: list[dict[str, Any]] = []
    for candidate in candidates:
        existing = store.get_enrichment(channel, candidate["candidate_id"])
        if not force and existing and existing["status"] in {"ok", "not_found"}:
            counts["skipped"] += 1
        else:
            pending.append(candidate)
    if limit is not None:
        pending = pending[:limit]
    for index, candidate in enumerate(pending, 1):
        candidate_id = candidate["candidate_id"]
        try:
            matched: dict[str, Any] | None = None
            used_queries: list[str] = []
            for query in _lookup_queries(candidate):
                used_queries.append(query)
                # Ten matches are needed for common one-word titles like
                # "Dune": the correct 2021 film is not always in the top five.
                docs = kinopoisk.search(query, limit=10)
                matched = _select_match(candidate, docs)
                if matched:
                    break
            if matched:
                payload = _document_payload(matched)
                store.save_enrichment(
                    channel, candidate_id, "kinopoisk", "ok", payload
                )
                counts["matched"] += 1
            else:
                store.save_enrichment(
                    channel,
                    candidate_id,
                    "kinopoisk",
                    "not_found",
                    {"matched": False, "queries": used_queries},
                )
                counts["not_found"] += 1
        except KinopoiskError as error:
            store.save_enrichment(
                channel,
                candidate_id,
                "kinopoisk",
                "error",
                {"matched": False, "error": str(error)},
            )
            counts["errors"] += 1
        counts["looked_up"] += 1
        if progress:
            progress(
                f"[{channel}] Кинопоиск {index}/{len(pending)}: "
                f"найдено {counts['matched']}, не найдено {counts['not_found']}, ошибок {counts['errors']}"
            )
    return counts
