from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any, Callable

from flask import Flask, jsonify, render_template, request, send_from_directory

from .channels import (
    new_channel_key,
    profile_from_survey,
    with_stored_channels,
)
from .config import Settings
from .pipeline import report_rows
from .prompts import GENRE_NAMES_RU, prompt_hash
from .store import Store, utc_now

CHANNEL_SUBTITLES = {
    "my": "Фильмы и сериалы под ваши интересы и историю просмотров.",
    "kids": "Барбоскины, Компот, похожие мультфильмы и игровые ролики.",
    "relax": "Русские мелодрамы, сериалы и шоу.",
    "vitya": "Личный развлекательный канал: юмор, кино и YouTube.",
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
    "my_home_top20": "My-YouTube · топ-20",
    "connected": "Мой YouTube",
}
FEEDBACK_LABELS = {"like": "Нравится", "skip": "Нейтрально", "dislike": "Не нравится"}
OFFICIAL_LABEL = {"like": "like", "neutral": "skip", "dislike": "dislike", "skip": "skip"}
PACKAGE_DIR = Path(__file__).resolve().parent
STATIC_DIR = PACKAGE_DIR / "panel_static"


def _logo_for_channel(channel: str) -> str | None:
    for extension in ("png", "svg"):
        relative = f"channels/{channel}-logo.{extension}"
        if (STATIC_DIR / relative).is_file():
            return f"/panel-static/{relative}"
    return None


def _error(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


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
    settings: Settings,
    store: Store,
    assets_dir: Path,
    *,
    evaluation_jobs: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the single JSON payload consumed by the local review panel."""
    assets_dir = Path(assets_dir)
    base_channels = set(settings.agent.channels)
    settings = with_stored_channels(settings, store)
    evaluation_jobs = evaluation_jobs or {}
    manifest_path = assets_dir / "manifest.json"
    try:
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
                    "home_rank": payload.get("home_rank"),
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
                "subtitle": profile.subtitle or CHANNEL_SUBTITLES.get(key, ""),
                "description": profile.description,
                "interests": profile.interests,
                "avoid": profile.avoid,
                "age_max": profile.age_max,
                "recommend_threshold": profile.recommend_threshold,
                "min_year": profile.min_year,
                "min_tmdb_rating": profile.min_tmdb_rating,
                "min_tmdb_votes": profile.min_tmdb_votes,
                "source_mix": profile.source_mix.model_dump(mode="json"),
                "custom_prompt": profile.custom_prompt,
                "prompt_hash": prompt_hash(key, profile),
                "youtube": {
                    "url": profile.youtube_url,
                    "channel_id": profile.youtube_channel_id,
                    "title": profile.youtube_title,
                },
                "logo": _logo_for_channel(key),
                "is_custom": key not in base_channels,
                "evaluation": evaluation_jobs.get(key) or {"state": "idle"},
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
    evaluate_channel: Callable[[str, bool, Callable[[str], None]], dict[str, Any]]
    | None = None,
    youtube_connector: Callable[[str, str], dict[str, Any]] | None = None,
) -> Flask:
    db_path = Path(db_path)
    assets_dir = Path(assets_dir)
    refresh_lock = threading.Lock()
    jobs_lock = threading.Lock()
    evaluation_jobs: dict[str, dict[str, Any]] = {}
    running_channels: set[str] = set()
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

    def resolved_settings() -> Settings:
        with store() as current:
            return with_stored_channels(settings, current)

    def job_snapshot(channel: str) -> dict[str, Any]:
        with jobs_lock:
            job = evaluation_jobs.get(channel)
            return dict(job) if job else {"state": "idle"}

    @app.get("/")
    def index():
        return render_template("panel.html")

    @app.get("/api/panel")
    def api_panel():
        with store() as current:
            with jobs_lock:
                jobs = {
                    channel: dict(job)
                    for channel, job in evaluation_jobs.items()
                    if job.get("state") == "running"
                    or job.get("finished_at") is not None
                }
            payload = build_panel_payload(
                settings, current, assets_dir, evaluation_jobs=jobs
            )
        payload["capabilities"] = {
            "refresh": refresh is not None,
            "evaluate": evaluate_channel is not None,
            "youtube": youtube_connector is not None,
        }
        return jsonify(payload)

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
        if channel not in resolved_settings().agent.channels or not candidate_id or rating not in OFFICIAL_LABEL:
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
        if channel not in resolved_settings().agent.channels or not candidate_id:
            return jsonify({"ok": False, "error": "Некорректный запрос"}), 400
        try:
            with store() as current:
                current.clear_feedback(channel, candidate_id)
        except KeyError:
            return jsonify({"ok": False, "error": "Кандидат не найден"}), 404
        return jsonify({"ok": True, "rating": None})

    @app.post("/api/channels")
    def api_create_channel():
        data = request.get_json(silent=True) or {}
        if not str(data.get("title") or "").strip():
            return _error("Укажите название канала", 400)
        if not str(data.get("description") or "").strip():
            return _error("Заполните описание канала", 400)
        with store() as current:
            effective = with_stored_channels(settings, current)
            try:
                profile = profile_from_survey(data)
            except ValueError as error:
                return _error(f"Проверьте анкету: {error}", 400)
            requested = str(data.get("key") or "").strip().lower()
            key = requested or new_channel_key(
                profile.title, effective.agent.channels.keys()
            )
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,59}", key):
                return _error(
                    "Ключ канала: 2–60 латинских букв, цифр или дефиса", 400
                )
            if key in effective.agent.channels:
                return _error(f"Канал с ключом «{key}» уже существует", 409)
            try:
                current.save_channel_profile(key, profile)
            except ValueError as error:
                return _error(str(error), 400)
        return jsonify(
            {
                "ok": True,
                "channel": key,
                "profile": profile.model_dump(mode="json"),
            }
        )

    @app.put("/api/channels/<channel>/profile")
    def api_update_channel_profile(channel: str):
        data = request.get_json(silent=True) or {}
        with store() as current:
            effective = with_stored_channels(settings, current)
            base = effective.agent.channels.get(channel)
            if base is None:
                return _error("Канал не найден", 404)
            try:
                updated = profile_from_survey(data, base)
            except ValueError as error:
                return _error(f"Проверьте анкету: {error}", 400)
            old_hash = prompt_hash(channel, base)
            new_hash = prompt_hash(channel, updated)
            current.save_channel_profile(channel, updated)
        if new_hash != old_hash:
            with jobs_lock:
                if channel not in running_channels:
                    evaluation_jobs.pop(channel, None)
        return jsonify(
            {
                "ok": True,
                "channel": channel,
                "profile": updated.model_dump(mode="json"),
                "prompt_changed": new_hash != old_hash,
                "prompt_hash": new_hash,
            }
        )

    @app.post("/api/channels/<channel>/evaluate")
    def api_evaluate_channel(channel: str):
        if evaluate_channel is None:
            return _error("Переоценка не настроена: перезапустите панель командой panel", 503)
        effective = resolved_settings()
        if channel not in effective.agent.channels:
            return _error("Канал не найден", 404)
        data = request.get_json(silent=True) or {}
        force = bool(data.get("force", True))
        with jobs_lock:
            if channel in running_channels:
                return _error("Оценка этого канала уже идёт", 409)
            running_channels.add(channel)
            job: dict[str, Any] = {
                "channel": channel,
                "state": "running",
                "force": force,
                "progress": "Подготовка оценки…",
                "started_at": utc_now(),
                "finished_at": None,
                "result": None,
                "error": None,
            }
            evaluation_jobs[channel] = job

        def progress(message: str) -> None:
            with jobs_lock:
                job["progress"] = str(message)

        def run() -> None:
            try:
                result = evaluate_channel(channel, force, progress)
                with jobs_lock:
                    job["state"] = (
                        "done" if result.get("status", "ok") == "ok" else "partial"
                    )
                    job["progress"] = "Оценка завершена"
                    job["result"] = result
                    job["finished_at"] = utc_now()
            except Exception as error:  # background thread must always report a state
                app.logger.exception("Ошибка переоценки канала %s", channel)
                with jobs_lock:
                    job["state"] = "failed"
                    job["progress"] = "Оценка не выполнена"
                    job["error"] = f"{type(error).__name__}: {error}"[:1000]
                    job["finished_at"] = utc_now()
            finally:
                with jobs_lock:
                    running_channels.discard(channel)

        threading.Thread(
            target=run, name=f"evaluate-{channel}", daemon=True
        ).start()
        return jsonify({"ok": True, "job": job_snapshot(channel)}), 202

    @app.get("/api/channels/<channel>/evaluate")
    def api_evaluate_status(channel: str):
        if channel not in resolved_settings().agent.channels:
            return _error("Канал не найден", 404)
        return jsonify({"ok": True, "job": job_snapshot(channel)})

    @app.post("/api/channels/<channel>/youtube")
    def api_connect_youtube(channel: str):
        if youtube_connector is None:
            return _error(
                "Подключение YouTube не настроено: перезапустите панель командой panel",
                503,
            )
        effective = resolved_settings()
        profile = effective.agent.channels.get(channel)
        if profile is None:
            return _error("Канал не найден", 404)
        data = request.get_json(silent=True) or {}
        url = str(data.get("url") or profile.youtube_url or "").strip()
        if not url:
            return _error("Укажите ссылку на YouTube-канал", 400)
        try:
            result = youtube_connector(channel, url)
        except ValueError as error:
            return _error(str(error), 400)
        except Exception as error:
            app.logger.exception("Не удалось подключить YouTube-канал %s", channel)
            return _error(f"Не удалось подключить YouTube: {error}", 502)
        new_profile = result.pop("profile", None) if isinstance(result, dict) else None
        if new_profile is not None:
            try:
                with store() as current:
                    current.save_channel_profile(channel, new_profile)
            except (ValueError, TypeError) as error:
                return _error(f"Некорректный профиль канала: {error}", 400)
        return jsonify({"ok": True, "result": result})

    @app.delete("/api/channels/<channel>/youtube")
    def api_disconnect_youtube(channel: str):
        with store() as current:
            effective = with_stored_channels(settings, current)
            profile = effective.agent.channels.get(channel)
            if profile is None:
                return _error("Канал не найден", 404)
            updated = profile.model_copy(
                update={
                    "youtube_url": "",
                    "youtube_channel_id": "",
                    "youtube_title": "",
                }
            )
            current.save_channel_profile(channel, updated)
        return jsonify(
            {
                "ok": True,
                "youtube": {"url": "", "channel_id": "", "title": ""},
                "note": "Импортированные ролики остались в канале",
            }
        )

    @app.get("/panel-assets/<path:filename>")
    def panel_asset(filename: str):
        return send_from_directory(str(assets_dir), filename, max_age=3600)

    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    return app
