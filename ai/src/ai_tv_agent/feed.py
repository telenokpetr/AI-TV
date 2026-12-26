from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from .config import Settings
from .filters import qualified_candidates
from .kinopoisk import KinopoiskClient, KinopoiskError, enrich_channel
from .localization import localize_tmdb_candidates
from .seerr import SeerrClient, harvest_channel
from .store import Store


def refresh_new_candidates(
    settings: Settings,
    store: Store,
    seerr: SeerrClient,
    *,
    channels: list[str] | None = None,
    pages: int = 12,
    limit: int | None = 8,
    enrich: bool = True,
    kinopoisk: Any | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Fetch a fresh batch from every channel and resolve its metadata.

    ``pages`` is a safety ceiling per content kind. Already stored candidates
    are skipped by :func:`harvest_channel`, so calling this again naturally
    walks further through the source ranking until ``limit`` new cards per
    channel have been collected. The function is deliberately independent of
    Ollama: newly pulled cards must reach the review UI even when the local
    model is stopped. AI evaluation remains an explicit separate step.
    """
    selected = list(channels) if channels is not None else list(settings.agent.channels)
    unknown = [channel for channel in selected if channel not in settings.agent.channels]
    if unknown:
        raise ValueError("Неизвестный канал: " + ", ".join(unknown))

    owned_kinopoisk = False
    kp_client = kinopoisk
    kp_error: str | None = None
    if enrich and kp_client is None:
        token = settings.runtime.kinopoisk_token
        if token:
            try:
                kp_client = KinopoiskClient(token)
                owned_kinopoisk = True
            except KinopoiskError as error:
                kp_error = str(error)
        else:
            kp_error = "KINOPOISK_TOKEN не задан в .env"

    results: dict[str, Any] = {}
    try:
        for channel in selected:
            if progress:
                progress(f"[{channel}] начинаю поиск новых карточек…")
            before = {
                item["candidate_id"]
                for item in store.list_candidates(channel, active_only=False)
            }
            harvested = harvest_channel(
                settings,
                store,
                seerr,
                channel,
                pages=max(1, int(pages)),
                max_new=limit,
                progress=progress,
            )
            after = {
                item["candidate_id"]
                for item in store.list_candidates(channel, active_only=False)
            }
            added = sorted(after - before)
            localization = localize_tmdb_candidates(
                store,
                seerr,
                channels=[channel],
                candidate_ids=set(added),
                progress=progress,
            )
            enrichment: dict[str, Any]
            if not added:
                enrichment = {"skipped": "новых карточек нет"}
            elif not enrich:
                enrichment = {"skipped": "обогащение отключено"}
            elif kp_client is None:
                enrichment = {"skipped": kp_error or "Кинопоиск недоступен", "errors": len(added)}
            else:
                enrichment = enrich_channel(
                    settings,
                    store,
                    kp_client,
                    channel,
                    candidate_ids=set(added),
                    progress=progress,
                )

            qualified, _rejected = qualified_candidates(
                store, channel, settings.agent.channels[channel], store.enrichments(channel)
            )
            qualified_ids = {item["candidate_id"] for item in qualified}
            feedback = store.latest_feedback_map(channel)
            fresh_qualified = [
                candidate_id
                for candidate_id in added
                if candidate_id in qualified_ids and candidate_id not in feedback
            ]
            results[channel] = {
                "added": len(added),
                "added_ids": added,
                "harvest": harvested,
                "localization": localization,
                "enrichment": enrichment,
                "qualified_added": len(fresh_qualified),
                "qualified_added_ids": fresh_qualified,
                "qualified_unrated_total": sum(
                    item["candidate_id"] not in feedback for item in qualified
                ),
            }
            if progress:
                progress(
                    f"[{channel}] итог: добавлено {len(added)}, "
                    f"готово к разбору {len(fresh_qualified)}, "
                    f"всего без вашей оценки {results[channel]['qualified_unrated_total']}"
                )
    finally:
        if owned_kinopoisk and kp_client is not None:
            kp_client.close()

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "channels": results,
        "total_added": sum(item["added"] for item in results.values()),
        "total_qualified_added": sum(item["qualified_added"] for item in results.values()),
        "pages_limit": pages,
        "new_limit_per_channel": limit,
        "ai_evaluation_performed": False,
    }
