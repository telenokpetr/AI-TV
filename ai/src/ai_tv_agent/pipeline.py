from __future__ import annotations

import hashlib
from typing import Any, Callable, Iterable

from .config import Settings
from .evaluator import Evaluator
from .filters import qualified_candidates
from .models import CONFIDENCE_ORDER
from .nas import NasClient, NasError
from .ollama import OllamaClient
from .prompts import prompt_hash
from .store import Store


def _prompt_hash_summary(settings: Settings, channels: Iterable[str]) -> str:
    parts = []
    for channel in channels:
        profile = settings.agent.channels[channel]
        parts.append(f"{channel}:{prompt_hash(channel, profile)}")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def sync_catalog(
    settings: Settings, nas: NasClient, store: Store, *, seen_at: str | None = None
) -> dict[str, Any]:
    remote = nas.list_channels()
    available = {
        str(item.get("key"))
        for item in remote
        if isinstance(item, dict) and item.get("key")
    }
    nas_channels = [
        key for key, profile in settings.agent.channels.items() if profile.nas_sync
    ]
    local_channels = [
        key for key, profile in settings.agent.channels.items() if not profile.nas_sync
    ]
    missing = [key for key in nas_channels if key not in available]
    if missing:
        raise NasError("NAS не вернул каналы: " + ", ".join(missing))
    result: dict[str, Any] = {"channels": {}}
    for channel in nas_channels:
        catalog = nas.get_curation(channel)
        result["channels"][channel] = store.upsert_candidates(
            channel, catalog["items"], seen_at=seen_at
        )
    for channel in local_channels:
        # Local dashboard channels have no NAS counterpart; their YouTube and
        # Seerr candidates stay in the local database.
        result["channels"][channel] = {
            "received": 0,
            "new": 0,
            "changed": 0,
            "unchanged": 0,
            "inactive": 0,
            "local_only": True,
        }
    return result


def evaluate(
    settings: Settings,
    ollama: OllamaClient,
    store: Store,
    *,
    channels: list[str] | None = None,
    force: bool = False,
    limit: int | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    selected = channels or list(settings.agent.channels)
    prompt_summary = _prompt_hash_summary(settings, selected)
    run_id = store.start_run(
        "evaluate",
        model=settings.runtime.ollama_model,
        prompt_hash=prompt_summary,
    )
    evaluator = Evaluator(
        store,
        ollama,
        model=settings.runtime.ollama_model,
        config=settings.agent.evaluation,
    )
    counts: dict[str, dict[str, int]] = {}
    try:
        for channel in selected:
            counts[channel] = evaluator.evaluate_channel(
                channel,
                settings.agent.channels[channel],
                run_id,
                force=force,
                limit=limit,
                progress=progress,
            )
        status = "ok" if all(item["failed"] == 0 for item in counts.values()) else "partial"
        store.finish_run(run_id, status, counts=counts)
        return {"run_id": run_id, "status": status, "channels": counts}
    except Exception as error:
        store.finish_run(
            run_id,
            "failed",
            counts=counts,
            error=f"{type(error).__name__}: {error}",
        )
        raise


def report_rows(
    settings: Settings,
    store: Store,
    channel: str,
    *,
    top: int | None = 10,
    min_confidence: str = "low",
    include_disliked: bool = False,
    include_unrated: bool = False,
) -> list[dict[str, Any]]:
    profile = settings.agent.channels[channel]
    current_hash = prompt_hash(channel, profile)
    model = settings.runtime.ollama_model
    evaluations = store.latest_successes(channel, model, current_hash)
    enrichments = store.enrichments(channel)
    candidates, _rejected = qualified_candidates(
        store, channel, profile, enrichments
    )
    threshold = CONFIDENCE_ORDER[min_confidence]
    rows: list[dict[str, Any]] = []
    feedback = store.latest_feedback_map(channel) if channel == "my" and not include_disliked else {}
    for candidate in candidates:
        if feedback.get(candidate["candidate_id"], {}).get("label") == "dislike":
            continue
        evaluation = evaluations.get(candidate["candidate_id"])
        if not evaluation and not include_unrated:
            continue
        if evaluation and CONFIDENCE_ORDER[evaluation["confidence"]] < threshold:
            continue
        payload = candidate["payload"]
        enrichment = enrichments.get(candidate["candidate_id"]) or {}
        localized_title = str(payload.get("localized_title") or "").strip()
        localized_overview = str(payload.get("localized_overview") or "").strip()
        if localized_title:
            # TMDB ru-RU metadata is authoritative for translated cards. It also
            # prevents a wrong/ambiguous KinoPoisk match (e.g. a same-titled short
            # film) from replacing the correct Russian title.
            title_ru = localized_title
            description_ru = localized_overview
        elif enrichment.get("matched"):
            title_ru = str(enrichment.get("name") or "").strip() or candidate["title"]
            description_ru = str(enrichment.get("short_description") or "").strip()
        else:
            title_ru = candidate["title"]
            description_ru = ""
        rows.append(
            {
                "channel": channel,
                "candidate_id": candidate["candidate_id"],
                "title": candidate["title"],
                "title_ru": title_ru,
                "description_ru": description_ru,
                "kind": candidate["kind"],
                "source": payload.get("source") or "",
                "score": evaluation["score"] if evaluation else None,
                "confidence": evaluation["confidence"] if evaluation else None,
                "topics": evaluation["topics"] if evaluation else [],
                "reason": evaluation["reason"] if evaluation else "Оценка ИИ пока не рассчитана.",
                "flags": evaluation["flags"] if evaluation else [],
                "created_at": evaluation["created_at"] if evaluation else None,
                "first_seen_at": candidate.get("first_seen_at"),
                "origin": candidate.get("origin"),
            }
        )
    rows.sort(
        key=lambda row: (
            -(row["score"] if row["score"] is not None else -1),
            -(CONFIDENCE_ORDER[row["confidence"]] if row["confidence"] is not None else -1),
            row["title"].casefold(),
            row["candidate_id"],
        )
    )
    return rows if top is None else rows[:top]
