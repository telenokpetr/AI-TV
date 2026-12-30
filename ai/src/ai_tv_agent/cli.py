from __future__ import annotations

import argparse
import sys
import webbrowser
from dataclasses import replace
from pathlib import Path
from typing import Callable, Sequence

from .config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_DB_PATH,
    DEFAULT_ENV_PATH,
    ConfigError,
    Settings,
    load_settings,
)
from .channel_copy import copy_rated_candidates
from .channels import with_stored_channels
from .filters import qualified_candidates
from .feed import refresh_new_candidates
from .kinopoisk import KinopoiskClient, KinopoiskError, enrich_channel
from .localization import localize_tmdb_candidates
from .models import CONFIDENCE_ORDER, FEEDBACK_LABELS
from .nas import NasClient, NasError
from .ollama import OllamaClient, OllamaError
from .pipeline import evaluate, report_rows, sync_catalog
from .panel import create_app
from .panel_assets import ensure_panel_assets
from .prompts import prompt_hash
from .seerr import SeerrClient, SeerrError, harvest_channel
from .store import Store, StoreError
from .youtube_channel import connect_youtube_channel, sync_connected_youtube


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError("нужно целое число") from error
    if value < 1:
        raise argparse.ArgumentTypeError("число должно быть больше нуля")
    return value


def _batch_size(text: str) -> int:
    value = _positive_int(text)
    if value > 20:
        raise argparse.ArgumentTypeError("batch-size должен быть не больше 20")
    return value


def _load(args: argparse.Namespace) -> Settings:
    return load_settings(Path(args.config), Path(args.env_file))


def _nas(settings: Settings) -> NasClient:
    runtime = settings.runtime
    cfg = settings.agent.nas
    return NasClient(
        runtime.nas_base_url,
        runtime.nas_admin_user,
        runtime.nas_admin_password,
        timeout_s=cfg.timeout_s,
        connect_timeout_s=cfg.connect_timeout_s,
        max_retries=cfg.max_retries,
    )


def _ollama(settings: Settings) -> OllamaClient:
    runtime = settings.runtime
    cfg = settings.agent.evaluation
    return OllamaClient(
        runtime.ollama_url,
        connect_timeout_s=cfg.connect_timeout_s,
        read_timeout_s=cfg.timeout_s,
    )


def cmd_doctor(args: argparse.Namespace) -> int:
    settings = _load(args)
    with Store(args.db) as store:
        settings = with_stored_channels(settings, store)
    runtime = settings.runtime
    print(f"Конфигурация: {settings.config_path}")
    print(f"Профили: {', '.join(settings.agent.channels)}")
    print(f"NAS: {runtime.nas_base_url}")
    print(f"Ollama: {runtime.ollama_url}; модель: {runtime.ollama_model}")
    print("Секреты: загружены (значения не выводятся)")

    nas_channels = [
        key for key, profile in settings.agent.channels.items() if profile.nas_sync
    ]
    local_channels = [
        key for key, profile in settings.agent.channels.items() if not profile.nas_sync
    ]
    with _nas(settings) as nas:
        health = nas.health()
        remote = nas.list_channels()
        available = {
            str(item.get("key"))
            for item in remote
            if isinstance(item, dict) and item.get("key")
        }
        missing = [key for key in nas_channels if key not in available]
        if missing:
            raise NasError("NAS не вернул каналы: " + ", ".join(missing))
        counts = {
            channel: len(nas.get_curation(channel)["items"])
            for channel in nas_channels
        }
    with _ollama(settings) as ollama:
        if not ollama.has_model(runtime.ollama_model):
            raise OllamaError(
                f"Модель {runtime.ollama_model} не найдена в Ollama. "
                "Проверьте OLLAMA_MODEL и установленные модели."
            )
    print(
        f"NAS: OK (/health: {health.get('status', 'ok')}); каталог: "
        + ", ".join(f"{channel}={count}" for channel, count in counts.items())
    )
    if local_channels:
        print("Локальные каналы (без NAS): " + ", ".join(local_channels))
    print("Ollama: OK")
    return 0


def cmd_sync_catalog(args: argparse.Namespace) -> int:
    settings = _load(args)
    with _nas(settings) as nas, Store(args.db) as store:
        effective = with_stored_channels(settings, store)
        result = sync_catalog(effective, nas, store)
    print("Каталог синхронизирован:")
    for channel, counts in result["channels"].items():
        print(
            f"  {channel}: получено {counts['received']}, новых {counts['new']}, "
            f"изменено {counts['changed']}, без изменений {counts['unchanged']}, "
            f"неактивных {counts['inactive']}"
        )
    return 0


def cmd_evaluate(args: argparse.Namespace) -> int:
    settings = _load(args)
    if args.batch_size:
        evaluation = settings.agent.evaluation.model_copy(
            update={"batch_size": args.batch_size}
        )
        settings = replace(
            settings,
            agent=settings.agent.model_copy(update={"evaluation": evaluation}),
        )
    channels = [args.channel] if args.channel else list(settings.agent.channels)
    with Store(args.db) as store:
        effective = with_stored_channels(settings, store)
        if args.channel and args.channel not in effective.agent.channels:
            raise ValueError(f"Неизвестный канал: {args.channel}")
        channels = [args.channel] if args.channel else list(effective.agent.channels)
        with _ollama(effective) as ollama:
            if not ollama.has_model(effective.runtime.ollama_model):
                raise OllamaError(
                    f"Модель {effective.runtime.ollama_model} не найдена в Ollama"
                )

            def progress(message: str) -> None:
                print(message, flush=True)

            result = evaluate(
                effective,
                ollama,
                store,
                channels=channels,
                force=args.force,
                limit=args.limit,
                progress=progress,
            )
    print(f"Готово: запуск #{result['run_id']}, статус {result['status']}")
    for channel, counts in result["channels"].items():
        print(
            f"  {channel}: прошло фильтры {counts.get('qualified', '?')}, "
            f"отсеяно {counts.get('rejected_by_filters', '?')}, "
            f"оценено {counts['evaluated']}, ошибок {counts['failed']}, "
            f"уже было {counts['already_evaluated']}, "
            f"не обработано {counts['not_processed']}"
        )
    if result["status"] != "ok":
        print("Есть ошибки оценки. Подробности сохранены в evaluations.", file=sys.stderr)
    return 0 if result["status"] == "ok" else 1


def cmd_report(args: argparse.Namespace) -> int:
    settings = _load(args)
    with Store(args.db) as store:
        effective = with_stored_channels(settings, store)
        channels = [args.channel] if args.channel else list(effective.agent.channels)
        if args.channel and args.channel not in effective.agent.channels:
            raise ValueError(f"Неизвестный канал: {args.channel}")
        for channel in channels:
            profile = effective.agent.channels[channel]
            current_hash = prompt_hash(channel, profile)
            evaluations = store.latest_successes(
                channel, effective.runtime.ollama_model, current_hash
            )
            enrichments = store.enrichments(channel)
            qualified, _rejected = qualified_candidates(
                store, channel, profile, enrichments
            )
            total = len(qualified)
            rows = report_rows(
                effective,
                store,
                channel,
                top=args.top,
                min_confidence=args.min_confidence,
            )
            print(
                f"\n=== {profile.title} ({channel}): "
                f"оценено {len(evaluations)} из {total}, показано {len(rows)} ==="
            )
            if not rows:
                if not evaluations:
                    print("  Оценок для текущего профиля пока нет.")
                else:
                    print("  Нет оценок с выбранной уверенностью.")
                continue
            for index, row in enumerate(rows, 1):
                display_title = row.get("title_ru") or row["title"]
                original_note = ""
                if display_title.casefold() != row["title"].casefold():
                    original_note = f" (оригинал: {row['title']})"
                print(
                    f"{index:2}. {row['score']:3}/100 · {row['confidence']:<6} · "
                    f"{row['kind'] or '?'} · {display_title}{original_note}"
                )
                print(f"    id: {row['candidate_id']}")
                if row.get("description_ru"):
                    print(f"    описание: {row['description_ru']}")
                if row["topics"]:
                    print("    темы: " + ", ".join(row["topics"]))
                print(f"    {row['reason']}")
                if row["flags"]:
                    print("    flags: " + ", ".join(row["flags"]))
    return 0


def cmd_enrich(args: argparse.Namespace) -> int:
    settings = _load(args)
    with Store(args.db) as store:
        effective = with_stored_channels(settings, store)
        if args.channel not in effective.agent.channels:
            raise ValueError(f"Неизвестный канал: {args.channel}")
        with KinopoiskClient(effective.runtime.kinopoisk_token) as kinopoisk:
            result = enrich_channel(
                effective,
                store,
                kinopoisk,
                args.channel,
                force=args.force,
                limit=args.limit,
                qualified_only=args.qualified_only,
                progress=print,
            )
    print(
        "Кинопоиск: "
        f"кандидатов {result['candidates']}, найдено {result['matched']}, "
        f"не найдено {result['not_found']}, ошибок {result['errors']}, "
        f"пропущено по кэшу {result['skipped']}"
    )
    return 0 if result["errors"] == 0 else 1


def cmd_harvest(args: argparse.Namespace) -> int:
    settings = _load(args)
    with Store(args.db) as store:
        effective = with_stored_channels(settings, store)
        if args.channel not in effective.agent.channels:
            raise ValueError(f"Неизвестный канал: {args.channel}")
        with SeerrClient(
            effective.runtime.seerr_url, effective.runtime.seerr_api_key
        ) as seerr:
            result = harvest_channel(
                effective,
                store,
                seerr,
                args.channel,
                pages=args.pages,
                max_new=args.limit,
                progress=print,
            )
    print(
        "Новые кандидаты: "
        f"страниц {result['pages']}, получено {result['fetched']}, "
        f"отсеяно фильтрами {result['skipped_by_filter']}, "
        f"добавлено новых {result['new']}, изменено {result['changed']}"
    )
    return 0


def cmd_refresh(args: argparse.Namespace) -> int:
    settings = _load(args)
    with Store(args.db) as store:
        effective = with_stored_channels(settings, store)
        channels = [args.channel] if args.channel else None
        if args.channel and args.channel not in effective.agent.channels:
            raise ValueError(f"Неизвестный канал: {args.channel}")
        with SeerrClient(
            effective.runtime.seerr_url, effective.runtime.seerr_api_key
        ) as seerr:
            result = refresh_new_candidates(
                effective,
                store,
                seerr,
                channels=channels,
                pages=args.pages,
                limit=args.limit,
                progress=print,
            )
        ensure_panel_assets(
            effective, store, Path(args.db).resolve().parent / "panel-assets", progress=print
        )
    for channel, item in result["channels"].items():
        print(
            f"{channel}: добавлено {item['added']}, "
            f"локализовано {item['localization']['updated']}, "
            f"готово к разбору {item['qualified_added']}, "
            f"всего без вашей оценки {item['qualified_unrated_total']}"
        )
    print(
        f"Итого: новых карточек {result['total_added']}, "
        f"из них проходят фильтры {result['total_qualified_added']}. "
        "Оценка ИИ не запускалась — карточки уже доступны для вашего выбора."
    )
    return 0


def cmd_localize(args: argparse.Namespace) -> int:
    settings = _load(args)
    channels = [args.channel] if args.channel else None
    with Store(args.db) as store, SeerrClient(
        settings.runtime.seerr_url, settings.runtime.seerr_api_key
    ) as seerr:
        result = localize_tmdb_candidates(
            store,
            seerr,
            channels=channels,
            force=args.force,
            progress=print,
        )
    print(
        "Локализация TMDB: "
        f"кандидатов {result['candidates']}, обновлено {result['updated']}, "
        f"пропущено {result['skipped']}, ошибок {result['errors']}"
    )
    return 0 if result["errors"] == 0 else 1


def cmd_copy_ratings(args: argparse.Namespace) -> int:
    with Store(args.db) as store:
        result = copy_rated_candidates(
            store,
            args.source_channel,
            args.target_channel,
            candidate_ids=args.candidate_id,
            all_rated=args.all_rated,
            remove_from_source=args.move,
        )
    print(
        f"Перенос {result['source_channel']} → {result['target_channel']}: "
        f"скопировано {result['copied']} из {result['requested']}, "
        f"уже были оценены в целевом {result['already_rated']}, "
        f"без оценки в источнике {result['no_rating']}, "
        f"не найдено {result['missing_source']}, "
        f"скрыто в исходном канале {result['removed_from_source']}."
    )
    return 0


def _resolve_channel(store: Store, candidate_id: str, channel: str | None) -> str:
    if channel:
        if store.get_candidate(channel, candidate_id) is None:
            raise ValueError(
                f"Кандидат {candidate_id} не найден в канале {channel}. "
                "Сначала выполните sync-catalog."
            )
        return channel
    options = store.channels_for_candidate(candidate_id)
    if not options:
        raise ValueError(
            f"Кандидат {candidate_id} не найден. Сначала выполните sync-catalog."
        )
    if len(options) > 1:
        raise ValueError(
            f"Кандидат есть в нескольких каналах ({', '.join(options)}); "
            "укажите --channel."
        )
    return options[0]


def cmd_feedback(args: argparse.Namespace) -> int:
    settings = _load(args)
    with Store(args.db) as store:
        channel = _resolve_channel(store, args.candidate_id, args.channel)
        store.add_feedback(
            channel, args.candidate_id, args.label, args.note or ""
        )
    print(f"Сохранено: {channel} / {args.candidate_id}: {args.label}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    settings = _load(args)
    with Store(args.db) as store:
        channel = _resolve_channel(store, args.candidate_id, args.channel)
        candidate = store.get_candidate(channel, args.candidate_id)
        assert candidate is not None
        payload = candidate["payload"]
        enriched = store.get_enrichment(channel, args.candidate_id)
        enriched_payload = enriched["payload"] if enriched else {}
        title_ru = (
            enriched_payload.get("name")
            if enriched_payload.get("matched")
            else None
        ) or candidate["title"]
        print(f"{title_ru}")
        if title_ru.casefold() != candidate["title"].casefold():
            print(f"Оригинальное название: {candidate['title']}")
        if enriched_payload.get("short_description"):
            print(f"Описание: {enriched_payload['short_description']}")
        if enriched_payload.get("matched"):
            print(
                "КиноПоиск: "
                f"год {enriched_payload.get('year', '—')}, "
                f"страны {', '.join(enriched_payload.get('countries') or []) or '—'}"
            )
        print(f"Канал: {channel}; тип: {candidate['kind']}; источник: {payload.get('source', '—')}")
        if payload.get("date"):
            print(f"Дата: {payload['date']}")
        if payload.get("url"):
            print(f"URL: {payload['url']}")
        evaluation = store.latest_evaluation_any(channel, args.candidate_id)
        if evaluation:
            print(
                f"Последняя оценка: {evaluation['score']}/100, "
                f"уверенность {evaluation['confidence']}; "
                f"{evaluation['model']} / {evaluation['prompt_hash']} / "
                f"{evaluation['created_at']}"
            )
            if evaluation["topics"]:
                print("Темы: " + ", ".join(evaluation["topics"]))
            print("Причина: " + str(evaluation["reason"]))
            if evaluation["flags"]:
                print("Flags: " + ", ".join(evaluation["flags"]))
        else:
            print("Оценки ИИ пока нет.")
        feedback = store.feedback_for_candidate(channel, args.candidate_id)
        if feedback:
            print("Ваши оценки:")
            for item in feedback:
                note = f" — {item['note']}" if item["note"] else ""
                print(f"  {item['created_at']}: {item['label']}{note}")
        else:
            print("Ваших оценок пока нет.")
    return 0


def cmd_panel(args: argparse.Namespace) -> int:
    base_settings = _load(args)
    db_path = Path(args.db).resolve()
    assets_dir = db_path.parent / "panel-assets"
    with Store(db_path) as store:
        initial_settings = with_stored_channels(base_settings, store)
        ensure_panel_assets(
            initial_settings, store, assets_dir, force=args.refresh_assets, progress=print
        )

    def refresh_feed() -> dict[str, object]:
        with Store(db_path) as current:
            effective = with_stored_channels(base_settings, current)
            youtube_results: dict[str, object] = {}
            for channel, profile in list(effective.agent.channels.items()):
                if not profile.youtube_url:
                    continue
                try:
                    outcome = sync_connected_youtube(current, channel, profile)
                except Exception as error:  # a YouTube outage must not stop Seerr
                    youtube_results[channel] = {"error": str(error)[:300]}
                    continue
                if outcome["profile"] != profile:
                    current.save_channel_profile(channel, outcome["profile"])
                youtube_results[channel] = outcome["videos"]
            effective = with_stored_channels(base_settings, current)
            with SeerrClient(
                effective.runtime.seerr_url, effective.runtime.seerr_api_key
            ) as seerr:
                result = refresh_new_candidates(
                    effective,
                    current,
                    seerr,
                    pages=args.refresh_pages,
                    limit=args.new_per_channel,
                    progress=print,
                )
            ensure_panel_assets(effective, current, assets_dir, progress=print)
            result["youtube_sync"] = youtube_results
            return result

    def evaluate_channel(
        channel: str, force: bool, progress: Callable[[str], None]
    ) -> dict[str, object]:
        with Store(db_path) as current:
            effective = with_stored_channels(base_settings, current)
            if channel not in effective.agent.channels:
                raise ValueError(f"Неизвестный канал: {channel}")
            with _ollama(effective) as ollama:
                if not ollama.has_model(effective.runtime.ollama_model):
                    raise OllamaError(
                        f"Модель {effective.runtime.ollama_model} не найдена в Ollama"
                    )
                return evaluate(
                    effective,
                    ollama,
                    current,
                    channels=[channel],
                    force=force,
                    progress=progress,
                )

    def connect_youtube(channel: str, url: str) -> dict[str, object]:
        with Store(db_path) as current:
            effective = with_stored_channels(base_settings, current)
            profile = effective.agent.channels.get(channel)
            if profile is None:
                raise ValueError("Канал не найден")
            outcome = connect_youtube_channel(
                current, channel, profile, url, max_videos=25
            )
            ensure_panel_assets(effective, current, assets_dir, progress=print)
            return {
                "profile": outcome["profile"],
                "channel_id": outcome["channel_id"],
                "channel_title": outcome["channel_title"],
                "url": outcome["url"],
                "videos": outcome["videos"],
            }

    app = create_app(
        base_settings,
        db_path,
        assets_dir,
        refresh=refresh_feed,
        evaluate_channel=evaluate_channel,
        youtube_connector=connect_youtube,
    )
    visible_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
    url = f"http://{visible_host}:{args.port}"
    print(f"Панель доступна: {url}", flush=True)
    if not args.no_open:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        app.run(host=args.host, port=args.port, debug=False, threaded=True, use_reloader=False)
    except OSError as error:
        raise ValueError(f"Не удалось запустить панель на {url}: {error}") from error
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ai-tv-agent",
        description="Локальный ИИ-агент подбора для AI-TV (этап 0: dry-run)",
    )
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_PATH))
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH))
    commands = parser.add_subparsers(dest="command", required=True)

    doctor = commands.add_parser("doctor", help="проверить конфигурацию, NAS и Ollama")
    doctor.set_defaults(func=cmd_doctor)

    sync = commands.add_parser("sync-catalog", help="прочитать каталог кандидатов из NAS")
    sync.set_defaults(func=cmd_sync_catalog)

    evaluation = commands.add_parser(
        "evaluate", help="оценить кандидатов локальной моделью qwen3:8b"
    )
    evaluation.add_argument("--channel", help="ключ канала (my, kids, relax, vitya или созданный в дашборде)")
    evaluation.add_argument("--limit", type=_positive_int)
    evaluation.add_argument("--batch-size", type=_batch_size)
    evaluation.add_argument("--force", action="store_true")
    evaluation.set_defaults(func=cmd_evaluate)

    enrich = commands.add_parser(
        "enrich", help="получить страны и годы кандидатов из КиноПоиска"
    )
    enrich.add_argument("--channel", default="relax")
    enrich.add_argument("--limit", type=_positive_int)
    enrich.add_argument("--force", action="store_true")
    enrich.add_argument(
        "--qualified-only",
        action="store_true",
        help="запрашивать только кандидатов, уже прошедших жёсткие фильтры",
    )
    enrich.set_defaults(func=cmd_enrich)

    harvest = commands.add_parser(
        "harvest", help="добавить новых кандидатов из TMDB/Seerr"
    )
    harvest.add_argument("--channel", required=True)
    harvest.add_argument("--pages", type=_positive_int, default=1)
    harvest.add_argument("--limit", type=_positive_int)
    harvest.set_defaults(func=cmd_harvest)

    refresh = commands.add_parser(
        "refresh",
        help="подтянуть новые карточки по всем каналам и подготовить их к разбору",
    )
    refresh.add_argument("--channel")
    refresh.add_argument("--pages", type=_positive_int, default=12)
    refresh.add_argument("--limit", type=_positive_int, default=8)
    refresh.set_defaults(func=cmd_refresh)

    localize = commands.add_parser(
        "localize",
        help="заполнить русские названия, жанры, страны и описания карточек TMDB",
    )
    localize.add_argument("--channel")
    localize.add_argument("--force", action="store_true")
    localize.set_defaults(func=cmd_localize)

    copy_ratings = commands.add_parser(
        "copy-ratings",
        help="продублировать карточки с вашими оценками в другой канал",
    )
    copy_ratings.add_argument("--from-channel", dest="source_channel", required=True)
    copy_ratings.add_argument("--to-channel", dest="target_channel", required=True)
    copy_selector = copy_ratings.add_mutually_exclusive_group(required=True)
    copy_selector.add_argument("--all-rated", action="store_true")
    copy_selector.add_argument("--candidate-id", action="append")
    copy_ratings.add_argument(
        "--move",
        action="store_true",
        help="после копирования скрыть перенесённые карточки в исходном канале",
    )
    copy_ratings.set_defaults(func=cmd_copy_ratings)

    report = commands.add_parser("report", help="показать рейтинг кандидатов")
    report.add_argument("--channel")
    report.add_argument("--top", type=_positive_int, default=10)
    report.add_argument(
        "--min-confidence",
        choices=tuple(CONFIDENCE_ORDER),
        default="low",
    )
    report.set_defaults(func=cmd_report)

    feedback = commands.add_parser("feedback", help="сохранить вашу оценку кандидата")
    feedback.add_argument("candidate_id")
    feedback.add_argument("label", choices=FEEDBACK_LABELS)
    feedback.add_argument("--channel")
    feedback.add_argument("--note", default="")
    feedback.set_defaults(func=cmd_feedback)

    show = commands.add_parser("show", help="показать карточку кандидата")
    show.add_argument("candidate_id")
    show.add_argument("--channel")
    show.set_defaults(func=cmd_show)

    panel = commands.add_parser(
        "panel", help="открыть локальную веб-панель с подборками и оценками"
    )
    panel.add_argument("--host", default="127.0.0.1")
    panel.add_argument("--port", type=_positive_int, default=8765)
    panel.add_argument("--no-open", action="store_true")
    panel.add_argument("--refresh-assets", action="store_true")
    panel.add_argument("--refresh-pages", type=_positive_int, default=12)
    panel.add_argument("--new-per-channel", type=_positive_int, default=8)
    panel.set_defaults(func=cmd_panel)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, OSError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except ConfigError as error:
        print(f"Ошибка конфигурации: {error}", file=sys.stderr)
        return 2
    except (
        NasError,
        OllamaError,
        StoreError,
        KinopoiskError,
        SeerrError,
        ValueError,
        KeyError,
    ) as error:
        if isinstance(error, KeyError) and error.args:
            message = str(error.args[0])
        else:
            message = str(error)
        print(f"Ошибка: {message}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Прервано.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
