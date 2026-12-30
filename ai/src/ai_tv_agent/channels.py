"""Channel registry helpers shared by the CLI and the web dashboard.

The three original channels (my, kids, relax) come from ``agent.yaml``.
Channels created in the dashboard are stored in SQLite as complete
``ChannelProfile`` documents and overlaid on top of the YAML profiles.
"""
from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, Iterable

from pydantic import ValidationError

from .config import ChannelProfile, Settings, SourceMix
from .store import Store

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}
def channel_profiles(settings: Settings, store: Store) -> dict[str, ChannelProfile]:
    """Return built-in profiles with dashboard overrides and custom channels."""
    profiles = dict(settings.agent.channels)
    for row in store.list_channel_profiles():
        key = str(row["channel"])
        try:
            profiles[key] = ChannelProfile.model_validate(row["profile"])
        except ValidationError as error:
            message = "; ".join(
                f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                for item in error.errors(include_url=False, include_input=False)[:4]
            )
            raise ValueError(f"Повреждён профиль канала {key}: {message}") from error
    return profiles


def with_stored_channels(settings: Settings, store: Store) -> Settings:
    """Create a Settings view in which every pipeline sees all channels."""
    profiles = channel_profiles(settings, store)
    if profiles == settings.agent.channels:
        return settings
    agent = settings.agent.model_copy(update={"channels": profiles})
    return replace(settings, agent=agent)


def slugify_channel_title(title: str) -> str:
    """Translate a Russian title into a short ASCII key, or use ``channel``."""
    parts: list[str] = []
    for character in str(title or "").casefold():
        if character in _TRANSLIT:
            parts.append(_TRANSLIT[character])
        elif character.isascii() and character.isalnum():
            parts.append(character)
        elif character in {" ", "-", "_", ".", ","}:
            parts.append("-")
    slug = re.sub(r"-+", "-", "".join(parts)).strip("-")
    return (slug or "channel")[:40].rstrip("-") or "channel"


def new_channel_key(title: str, existing: Iterable[str]) -> str:
    taken = set(existing)
    base = slugify_channel_title(title)
    candidate = base
    number = 2
    while candidate in taken:
        candidate = f"{base}-{number}"
        number += 1
    return candidate


def _string_list(value: Any, *, max_items: int = 30) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw_items = re.split(r"[\n,;]+", value)
    elif isinstance(value, (list, tuple)):
        raw_items = value
    else:
        raise ValueError("ожидается список строк")
    result: list[str] = []
    for raw in raw_items:
        text = " ".join(str(raw or "").split()).strip()
        if text and text not in result:
            result.append(text[:200])
        if len(result) >= max_items:
            break
    return result


def _optional_int(value: Any, field: str) -> int | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{field}: нужно целое число или пустое значение") from error


def _optional_float(value: Any, field: str) -> float | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{field}: нужно число или пустое значение") from error


def profile_from_survey(
    payload: dict[str, Any], base: ChannelProfile | None = None
) -> ChannelProfile:
    """Apply dashboard survey fields on top of an existing/new profile.

    Fields not exposed in the survey (hard filters, blocklists, YouTube
    connection, nas_sync) are preserved.  A new profile is agent-local and
    uses the default source mix 30% series / 30% movies / 40% YouTube.
    """
    if not isinstance(payload, dict):
        raise ValueError("Ожидается JSON-объект с ответами анкеты")
    defaults: dict[str, Any] = {
        "title": "Новый канал",
        "description": "Опишите тему канала в анкете.",
        "nas_sync": False,
    }
    data = base.model_dump(mode="json") if base is not None else defaults
    for field in ("title", "subtitle", "description", "custom_prompt"):
        if field in payload:
            data[field] = str(payload.get(field) or "").strip()
    if "interests" in payload:
        data["interests"] = _string_list(payload.get("interests"))
    if "avoid" in payload:
        data["avoid"] = _string_list(payload.get("avoid"))
    if "age_max" in payload:
        data["age_max"] = _optional_int(payload.get("age_max"), "age_max")
    if "min_year" in payload:
        data["min_year"] = _optional_int(payload.get("min_year"), "min_year")
    if "min_tmdb_rating" in payload:
        data["min_tmdb_rating"] = _optional_float(
            payload.get("min_tmdb_rating"), "min_tmdb_rating"
        )
    if "min_tmdb_votes" in payload:
        data["min_tmdb_votes"] = _optional_int(
            payload.get("min_tmdb_votes"), "min_tmdb_votes"
        )
    if "recommend_threshold" in payload:
        data["recommend_threshold"] = _optional_int(
            payload.get("recommend_threshold"), "recommend_threshold"
        )
    if "source_mix" in payload and payload.get("source_mix") is not None:
        mix = payload["source_mix"]
        if not isinstance(mix, dict):
            raise ValueError("source_mix должен быть объектом series/movies/youtube")
        current_mix = data.get("source_mix") if isinstance(data.get("source_mix"), dict) else {}
        data["source_mix"] = {**SourceMix().model_dump(mode="json"), **current_mix, **mix}
    elif base is None:
        data["source_mix"] = SourceMix().model_dump(mode="json")
    try:
        return ChannelProfile.model_validate(data)
    except ValidationError as error:
        details = "; ".join(
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors(include_url=False, include_input=False)[:5]
        )
        raise ValueError(details) from error
