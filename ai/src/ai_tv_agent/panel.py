from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

from flask import Flask, jsonify, render_template, request, send_from_directory

from .config import Settings
from .pipeline import report_rows
from .prompts import GENRE_NAMES_RU, prompt_hash
from .store import Store, utc_now

CHANNEL_SUBTITLES = {
    "my": "Фильмы и сериалы под ваши интересы и историю просмотров.",
    "kids": "Барбоскины, Компот, похожие мультфильмы и игровые ролики.",
    "relax": "Русские мелодрамы, сериалы и шоу.",
}
KIND_LABELS = {
    "movie": "Фильм",
    "series": "Сериал",
    "show": "Шоу",
    "gaming": "Игровое видео",
    "youtube": "Видео",
}
YOUTUBE_GROUP_LABELS = {
    "barboskiny": "Барбоскины",
    "compot": "Компот",
    "similar_cartoon": "Похожие мультфильмы",
    "similar": "Похожие ролики",
    "gaming_show": "Игровые шоу",
    "kids_vlog": "Детские блоги",
    "relax_beauty_health": "Красота и здоровье",
}
FEEDBACK_LABELS = {"like": "Нравится", "skip": "Нейтрально", "dislike": "Не нравится"}
OFFICIAL_LABEL = {"like": "like", "neutral": "skip", "dislike": "dislike", "skip": "skip"}


def _year_of(candidate: dict[str, Any], enrichment: dict[str, Any]) -> int | None:
    payload = candidate.get("payload", {})
    localized_year = payload.get("localized_year") if isinstance(payload, dict) else None
    try:
        if localized_year is not None:
            return int(localized_year)
    except (TypeError, ValueError):
        pass
    if enrichment.get("year"):
        try:
            return int(enrichment["year"])
        except (TypeError, ValueError):
            pass
    date = str(candidate.get("payload", {}).get("date") or "")
    if len(date) >= 4 and date[:4].isdigit():
        return int(date[:4])
    return None


def _genres_of(payload: dict[str, Any], enrichment: dict[str, Any]) -> list[str]:
    localized = payload.get("localized_genres")
    if isinstance(localized, list) and localized:
        return [str(name) for name in localized if name]
    names = enrichment.get("genres")
    if isinstance(names, list) and names:
        return [str(name) for name in names if name]
    result: list[str] = []
    for raw in payload.get("genres") or []:
        try:
            name = GENRE_NAMES_RU.get(int(raw))
        except (TypeError, ValueError):
            name = None
        if name and name not in result:
            result.append(name)
    return result


def build_panel_payload(
    settings: Settings, store: Store, assets_dir: Path
) -> dict[str, Any]:
    """Build the single JSON payload consumed by the local review panel."""
    assets_dir = Path(assets_dir)
    manifest_path = assets_dir / "manifest.json"
    try:
        import json

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    asset_items = manifest.get("items") if isinstance(manifest.get("items"), dict) else {}

    channels: list[dict[str, Any]] = []
    for key, profile in settings.agent.channels.items():
        rows = report_rows(
            settings,
            store,
            key,
            top=None,
            include_disliked=True,
            include_unrated=True,
        )
        enrichments = store.enrichments(key)
        feedback = store.latest_feedback_map(key)
        items: list[dict[str, Any]] = []
        for row in rows:
            cid = row["candidate_id"]
            candidate = store.get_candidate(key, cid) or {}
            payload = candidate.get("payload") if isinstance(candidate.get("payload"), dict) else {}
            enrichment = enrichments.get(cid) or {}
            meta = asset_items.get(cid) if isinstance(asset_items.get(cid), dict) else {}
            image_file = str(meta.get("image") or "")
            image = (
                f"/panel-assets/{image_file}"
                if image_file and (assets_dir / image_file).is_file()
                else None
            )
            display_title = row.get("title_ru") or row["title"]
            original = row["title"] if row["title"].casefold() != display_title.casefold() else ""
            description = (
                row.get("description_ru")
                or str(meta.get("description") or "")
                or "Описание не указано."
            )
            fb = feedback.get(cid)
            kind = str(row.get("kind") or candidate.get("kind") or "")
            group = str(payload.get("youtube_group") or "")
            items.append(
                {
                    "id": cid,
                    "title": display_title,
                    "original_title": original,
                    "description": description,
                    "image": image,
                    "kind": kind,
                    "type_label": KIND_LABELS.get(kind, "Контент"),
                    "group": group,
                    "group_label": YOUTUBE_GROUP_LABELS.get(group, ""),
                    "media_type": "video" if kind in {"gaming", "youtube"} else "screen",
                    "source": row.get("source") or "",
                    "url": str(payload.get("url") or ""),
                    "year": _year_of(candidate, enrichment),
                    "genres": _genres_of(payload, enrichment),
                    "countries": (
                        payload.get("localized_countries")
                        if isinstance(payload.get("localized_countries"), list) and payload.get("localized_countries")
                        else enrichment.get("countries") if isinstance(enrichment.get("countries"), list) else []
                    ),
                    "duration_min": round(float(payload["duration"]) / 60) if payload.get("duration") else None,
                    "views": payload.get("views"),
                    "rating": payload.get("rating"),
                    "score": row["score"],
                    "confidence": row["confidence"],
                    "topics": row["topics"],
                    "reason": row["reason"],
                    "feedback": fb["label"] if fb else None,
                    "feedback_label": FEEDBACK_LABELS.get(fb["label"], "") if fb else "",
                    "feedback_note": fb.get("note", "") if fb else "",
                    "origin": row.get("origin") or candidate.get("origin") or "",
                    "first_seen_at": row.get("first_seen_at") or candidate.get("first_seen_at") or "",
                }
            )
        counts = {"like": 0, "neutral": 0, "dislike": 0, "unrated": 0}
        for item in items:
            label = item["feedback"]
            if label == "skip":
                counts["neutral"] += 1
            elif label in counts:
                counts[label] += 1
            else:
                counts["unrated"] += 1
        scored_items = [item["score"] for item in items if item["score"] is not None]
        channels.append(
            {
                "key": key,
                "title": profile.title,
                "subtitle": CHANNEL_SUBTITLES.get(key, ""),
                "count": len(items),
                "avg_score": round(sum(scored_items) / len(scored_items), 1) if scored_items else None,
                "counts": counts,
                "items": items,
            }
        )
    return {"generated_at": utc_now(), "channels": channels}


def create_app(
    settings: Settings,
    db_path: str | Path,
    assets_dir: str | Path,
    refresh: Callable[[], dict[str, Any]] | None = None,
) -> Flask:
    db_path = Path(db_path)
    assets_dir = Path(assets_dir)
    refresh_lock = threading.Lock()
    package_dir = Path(__file__).resolve().parent
    app = Flask(
        __name__,
        template_folder=str(package_dir / "panel_templates"),
        static_folder=str(package_dir / "panel_static"),
        static_url_path="/panel-static",
    )
    app.json.ensure_ascii = False

    def store() -> Store:
        return Store(db_path)

    @app.get("/")
    def index():
        return render_template("panel.html")

    @app.get("/api/panel")
    def api_panel():
        with store() as current:
            return jsonify(build_panel_payload(settings, current, assets_dir))

    @app.post("/api/refresh")
    def api_refresh():
        if refresh is None:
            return jsonify({"ok": False, "error": "Обновление ленты не настроено"}), 503
        if request.headers.get("X-Refresh-Requested-By") != "manual-button":
            # Old browser tabs from before the auto-refresh removal may still
            # call this endpoint automatically. Only the new manual button sends
            # this explicit header, so stale tabs cannot silently add cards.
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "Автодобор отключён. Обновите страницу и нажмите «Подтянуть новые» вручную.",
                    }
                ),
                400,
            )
        if not refresh_lock.acquire(blocking=False):
            return jsonify({"ok": False, "error": "Обновление уже идёт"}), 409
        try:
            try:
                result = refresh()
            except Exception as error:  # return JSON to the local panel instead of an HTML 500
                app.logger.exception("Не удалось подтянуть новые карточки")
                return jsonify({"ok": False, "error": f"Не удалось подтянуть новые карточки: {error}"}), 502
            return jsonify({"ok": True, "result": result})
        finally:
            refresh_lock.release()

    @app.post("/api/feedback")
    def api_feedback():
        data = request.get_json(silent=True) or {}
        channel = str(data.get("channel") or "")
        candidate_id = str(data.get("candidate_id") or "")
        rating = str(data.get("rating") or "").lower()
        if channel not in settings.agent.channels or not candidate_id or rating not in OFFICIAL_LABEL:
            return jsonify({"ok": False, "error": "Некорректная оценка"}), 400
        label = OFFICIAL_LABEL[rating]
        try:
            with store() as current:
                current.set_feedback(channel, candidate_id, label, "оценка через веб-панель")
        except KeyError:
            return jsonify({"ok": False, "error": "Кандидат не найден"}), 404
        return jsonify({"ok": True, "rating": rating, "label": label})

    @app.delete("/api/feedback")
    def api_feedback_delete():
        data = request.get_json(silent=True) or {}
        channel = str(data.get("channel") or "")
        candidate_id = str(data.get("candidate_id") or "")
        if channel not in settings.agent.channels or not candidate_id:
            return jsonify({"ok": False, "error": "Некорректный запрос"}), 400
        try:
            with store() as current:
                current.clear_feedback(channel, candidate_id)
        except KeyError:
            return jsonify({"ok": False, "error": "Кандидат не найден"}), 404
        return jsonify({"ok": True, "rating": None})

    @app.get("/panel-assets/<path:filename>")
    def panel_asset(filename: str):
        return send_from_directory(str(assets_dir), filename, max_age=3600)

    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    return app
