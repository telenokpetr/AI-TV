"""Explicit cross-channel duplication of cards together with their owner rating."""
from __future__ import annotations

from typing import Any, Iterable

from .store import Store, utc_now


def copy_candidate_rating(
    store: Store,
    source_channel: str,
    target_channel: str,
    candidate_id: str,
) -> str:
    """Copy one candidate and its latest owner rating into another channel.

    Returns one of ``copied``, ``missing_source``, ``no_rating`` or
    ``already_rated``. A manual copy is marked with ``manual_channel_include``
    so the target panel shows it even when it does not satisfy the target's
    automatic profile filters. Existing target ratings are never overwritten.
    """
    if source_channel == target_channel:
        raise ValueError("Исходный и целевой каналы должны различаться")
    source = store.get_candidate(source_channel, candidate_id)
    if source is None:
        return "missing_source"
    source_feedback = store.latest_feedback_map(source_channel).get(candidate_id)
    if source_feedback is None:
        return "no_rating"
    if store.latest_feedback_map(target_channel).get(candidate_id) is not None:
        return "already_rated"

    payload: dict[str, Any] = (
        dict(source["payload"]) if isinstance(source.get("payload"), dict) else {}
    )
    payload["manual_channel_include"] = True
    payload["copied_from_channel"] = source_channel
    payload["copied_at"] = utc_now()
    item = dict(payload)
    item["id"] = candidate_id
    item["title"] = source["title"]
    item["kind"] = source["kind"]
    store.upsert_candidates(
        target_channel,
        [item],
        origin="manual",
        deactivate_missing=False,
    )
    store.set_feedback(
        target_channel,
        candidate_id,
        source_feedback["label"],
        note=f"перенесено из {source_channel} с той же оценкой",
        created_at=source_feedback["created_at"],
    )
    return "copied"


def copy_rated_candidates(
    store: Store,
    source_channel: str,
    target_channel: str,
    *,
    candidate_ids: Iterable[str] | None = None,
    all_rated: bool = False,
    remove_from_source: bool = False,
) -> dict[str, Any]:
    """Copy selected rated cards (or all rated cards) with the same labels.

    With ``remove_from_source=True`` the copied cards are hidden in the source
    channel (``active=0``), which turns duplication into a reversible move.
    Rating history remains in SQLite.
    """
    if source_channel == target_channel:
        raise ValueError("Исходный и целевой каналы должны различаться")
    rated = store.latest_feedback_map(source_channel)
    if candidate_ids is not None:
        selected = list(dict.fromkeys(candidate_ids))
    elif all_rated:
        selected = sorted(rated)
    else:
        raise ValueError("Укажите --all-rated или хотя бы один --candidate-id")

    counts = {"requested": len(selected), "copied": 0, "missing_source": 0, "no_rating": 0, "already_rated": 0, "removed_from_source": 0}
    copied_ids: list[str] = []
    moved_ids: list[str] = []
    for candidate_id in selected:
        status = copy_candidate_rating(store, source_channel, target_channel, candidate_id)
        counts[status] += 1
        if status == "copied":
            copied_ids.append(candidate_id)
            moved_ids.append(candidate_id)
        elif status == "already_rated" and remove_from_source:
            # Includes cards previously duplicated from this very target.
            moved_ids.append(candidate_id)
    if remove_from_source and moved_ids:
        counts["removed_from_source"] = store.set_candidates_active(
            source_channel, moved_ids, False
        )
    return {
        "source_channel": source_channel,
        "target_channel": target_channel,
        **counts,
        "copied_ids": copied_ids,
    }
