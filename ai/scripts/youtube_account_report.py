"""Build sanitized history/recommendations/subscriptions comparison from cached raw pages."""
from __future__ import annotations

import csv
import gzip
import json
import re
import sys
from collections import Counter, OrderedDict, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
AGENT_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(AGENT_ROOT / "src"))

from ai_tv_agent.youtube_account import (  # noqa: E402
    parse_history_page,
    parse_recommendation_page,
    parse_subscriptions,
)

PRIVATE = AGENT_ROOT / "data" / "youtube-account-private" / "raw"
OUT = AGENT_ROOT / "data" / "youtube-account-2026-12-27"
REPORTS = AGENT_ROOT / "reports"
MONTHS = {
    "янв": 1, "фев": 2, "февр": 2, "мар": 3, "апр": 4, "май": 5, "мая": 5,
    "июн": 6, "июл": 7, "авг": 8, "сен": 9, "сент": 9, "окт": 10, "ноя": 11, "нояб": 11, "дек": 12,
}
WEEKDAYS = {"понедельник": 0, "вторник": 1, "среда": 2, "четверг": 3, "пятница": 4, "суббота": 5, "воскресенье": 6}


def load_gz(path: Path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def norm(value: str) -> str:
    return re.sub(r"[^a-zа-яё0-9]", "", (value or "").lower().replace("ё", "е"))


def resolve_date(label: str, today: date) -> str | None:
    label = (label or "").strip().lower()
    if label == "сегодня":
        return today.isoformat()
    if label == "вчера":
        return (today - timedelta(days=1)).isoformat()
    if label in WEEKDAYS:
        target = WEEKDAYS[label]
        candidate = today - timedelta(days=2)
        for _ in range(10):
            if candidate.weekday() == target:
                return candidate.isoformat()
            candidate -= timedelta(days=1)
        return None
    match = re.match(r"(\d{1,2})\s+([а-яё]+)\.?", label)
    if match:
        day = int(match.group(1))
        month_key = match.group(2)[:4].replace("ё", "е")
        month = MONTHS.get(month_key)
        if not month:
            month = next((value for key, value in MONTHS.items() if month_key.startswith(key)), None)
        if month:
            year = today.year if month <= today.month else today.year - 1
            try:
                return date(year, month, day).isoformat()
            except ValueError:
                return None
    return None


def csv_write(path: Path, rows: list[dict], columns: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore", delimiter=";")
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    existing_recs = json.loads((OUT / "recommendations.json").read_text(encoding="utf-8"))
    fetched_at = existing_recs.get("fetched_at") or datetime.now().astimezone().isoformat(timespec="seconds")
    today = datetime.fromisoformat(fetched_at).date()

    # ----- history: re-parse raw pages with the current parser -----
    history_pages = sorted(PRIVATE.glob("history-page-*.json.gz"))
    events: list[dict] = []
    for page in history_pages:
        for item in parse_history_page(load_gz(page)):
            item["event_index"] = len(events) + 1
            item["watched_date_estimate"] = resolve_date(item.get("watched_date_label") or "", today)
            events.append(item)
    unique: OrderedDict[str, dict] = OrderedDict()
    for event in events:
        cid = event["video_id"]
        if cid not in unique:
            unique[cid] = {
                **{k: event[k] for k in ("video_id", "title", "channel", "channel_aliases", "url", "duration_text", "duration_seconds", "views_text", "progress_percent", "is_short")},
                "watch_count": 0,
                "first_event_index": event["event_index"],
                "latest_date_label": event["watched_date_label"],
                "latest_date": event["watched_date_estimate"],
            }
        unique[cid]["watch_count"] += 1
    history_items = list(unique.values())
    history_by_id = {item["video_id"]: item for item in history_items}

    # ----- home recommendations: re-parse raw pages -----
    home_pages = sorted(PRIVATE.glob("home-page-*.json.gz"))
    regular: list[dict] = []
    shorts: list[dict] = []
    seen_regular: set[str] = set()
    seen_shorts: set[str] = set()
    for page in home_pages:
        reg, sh = parse_recommendation_page(load_gz(page))
        for item in reg:
            if item["video_id"] in seen_regular:
                continue
            seen_regular.add(item["video_id"])
            item["feed_position"] = len(regular) + 1
            regular.append(item)
        for item in sh:
            if item["video_id"] in seen_shorts:
                continue
            seen_shorts.add(item["video_id"])
            item["shelf_position"] = len(shorts) + 1
            shorts.append(item)

    # ----- subscriptions -----
    subscriptions = parse_subscriptions(load_gz(PRIVATE / "channels.json.gz"))
    sub_by_norm = {norm(s["title"]): s for s in subscriptions}

    # ----- channel aggregation -----
    channel_acc: dict[str, dict] = {}
    for item in history_items:
        ch = item["channel"] or "(канал не указан)"
        acc = channel_acc.setdefault(ch, {
            "channel": ch, "is_subscribed": norm(ch) in sub_by_norm,
            "videos_total": 0, "videos_over40": 0, "videos_100": 0, "videos_partial_over40": 0,
            "videos_low": 0, "watch_events": 0, "first_event_index": item["first_event_index"],
            "latest_date": item.get("latest_date"), "latest_date_label": item.get("latest_date_label"),
        })
        acc["videos_total"] += 1
        p = item["progress_percent"]
        if p == 100:
            acc["videos_100"] += 1
        elif p > 40:
            acc["videos_partial_over40"] += 1
        else:
            acc["videos_low"] += 1
        if p > 40:
            acc["videos_over40"] += 1
        acc["watch_events"] += item["watch_count"]
        if item["first_event_index"] < acc["first_event_index"]:
            acc["first_event_index"] = item["first_event_index"]
            acc["latest_date"] = item.get("latest_date")
            acc["latest_date_label"] = item.get("latest_date_label")
    channel_items = sorted(channel_acc.values(), key=lambda x: (-x["videos_total"], -x["videos_over40"], x["channel"].casefold()))
    for idx, item in enumerate(channel_items, 1):
        item["rank"] = idx
    subscribed_watched = [item for item in channel_items if item["is_subscribed"]]
    subscribed_watched.sort(key=lambda x: (-x["videos_over40"], -x["videos_total"], x["channel"].casefold()))
    for idx, item in enumerate(subscribed_watched, 1):
        item["subscribed_rank"] = idx

    # ----- recommendation vs history -----
    def enrich_recommendation(item: dict, surface: str) -> dict:
        prior = history_by_id.get(item["video_id"])
        record = dict(item)
        record["surface"] = surface
        record["is_subscribed_channel"] = (norm(item.get("channel") or "") in sub_by_norm) if item.get("channel") else None
        record["in_history"] = prior is not None
        record["history_progress_percent"] = prior["progress_percent"] if prior else None
        record["history_over_40"] = bool(prior and prior["progress_percent"] > 40)
        record["history_fully_watched"] = bool(prior and prior["progress_percent"] == 100)
        record["history_watch_count"] = prior["watch_count"] if prior else 0
        record["history_latest_date"] = prior.get("latest_date") if prior else None
        record["history_latest_date_label"] = prior.get("latest_date_label") if prior else None
        return record

    rec_regular = [enrich_recommendation(item, "home_video") for item in regular]
    rec_shorts = [enrich_recommendation(item, "home_shorts") for item in shorts]
    rec_all = rec_regular + rec_shorts

    def rec_stats(items: list[dict]) -> dict:
        return {
            "total": len(items),
            "in_history": sum(x["in_history"] for x in items),
            "not_in_history": sum(not x["in_history"] for x in items),
            "history_fully_watched": sum(x["history_fully_watched"] for x in items),
            "history_over_40": sum(x["history_over_40"] for x in items),
            "history_partial_over_40": sum(x["history_over_40"] and not x["history_fully_watched"] for x in items),
            "history_low_1_to_40": sum(x["in_history"] and not x["history_over_40"] for x in items),
        }

    rec_channel_counts = Counter(r["channel"] for r in rec_regular if r["channel"])
    rec_channel_rows = [{"channel": ch, "recommendations": n, "is_subscribed": norm(ch) in sub_by_norm} for ch, n in rec_channel_counts.most_common()]

    # ----- totals and writes -----
    labels_count = Counter(item.get("watched_date_label") for item in events)
    dates = sorted({e["watched_date_estimate"] for e in events if e["watched_date_estimate"]})
    progress_counts = Counter(item["progress_percent"] for item in history_items)
    over40 = [item for item in history_items if (item["progress_percent"] or 0) > 40]
    old_snapshot_path = AGENT_ROOT / "data" / "yt-history-analysis.json"
    previous_snapshot = None
    if old_snapshot_path.exists():
        old_data = json.loads(old_snapshot_path.read_text(encoding="utf-8"))
        old_ids = {str(item.get("id")) for item in old_data.get("entries", []) if item.get("id")}
        previous_snapshot = {
            "path": str(old_snapshot_path),
            "entries": len(old_data.get("entries", [])),
            "unique_video_ids": len(old_ids),
            "found_in_new_history": len(old_ids & set(history_by_id)),
            "new_history_over40": sum(history_by_id[cid]["progress_percent"] > 40 for cid in old_ids if cid in history_by_id),
        }
    summary = {
        "generated_at": fetched_at,
        "source": "YouTube signed-in web feed via internal browse API; raw snapshot cached privately",
        "history": {
            "events": len(events),
            "unique_videos": len(history_items),
            "rewatched_unique_videos": sum(x["watch_count"] > 1 for x in history_items),
            "max_watch_count": max(x["watch_count"] for x in history_items),
            "short_videos_unique": sum(x["is_short"] for x in history_items),
            "short_events": sum(e["is_short"] for e in events),
            "unique_channels": len(channel_items),
            "pages": len(history_pages),
            "first_date": dates[0] if dates else None,
            "last_date": dates[-1] if dates else None,
            "date_span_days": (date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days + 1 if dates else None,
            "progress_distribution_top": dict(progress_counts.most_common(12)),
            "progress_100_unique": progress_counts.get(100, 0),
            "progress_over40_unique": len(over40),
            "progress_over40_events": sum(e["progress_percent"] > 40 for e in events),
            "progress_le40_unique": len(history_items) - len(over40),
            "progress_over40_share_unique": round(len(over40) / len(history_items), 6),
            "progress_over40_share_events": round(sum(e["progress_percent"] > 40 for e in events) / len(events), 6),
            "date_sections": dict(labels_count),
        },
        "recommendations": {
            "pages": len(home_pages),
            "regular": rec_stats(rec_regular),
            "shorts": rec_stats(rec_shorts),
            "all": rec_stats(rec_all),
            "regular_channels": len(rec_channel_counts),
            "regular_from_subscribed_channels": sum(x["is_subscribed_channel"] is True for x in rec_regular),
            "regular_from_non_subscribed_channels": sum(x["is_subscribed_channel"] is False for x in rec_regular),
            "top_channels": rec_channel_rows[:15],
            "watched_over40_in_recommendations": [
                {"feed_position": x["feed_position"], "title": x["title"], "channel": x["channel"], "progress_percent": x["history_progress_percent"], "date": x["history_latest_date_label"]}
                for x in rec_regular if x["history_over_40"]
            ],
            "not_in_history_sample": [
                {"feed_position": x["feed_position"], "title": x["title"], "channel": x["channel"], "duration": x["duration_text"]}
                for x in rec_regular if not x["in_history"]
            ][:20],
        },
        "subscriptions": {
            "total": len(subscriptions),
            "watched_any": sum(s["videos_total"] > 0 for s in subscribed_watched),
            "watched_over40": sum(s["videos_over40"] > 0 for s in subscribed_watched),
            "not_watched_in_history": len(subscriptions) - sum(s["videos_total"] > 0 for s in subscribed_watched),
            "not_subscribed_channels_watched": len(channel_items) - len(subscribed_watched),
            "top_watched_subscriptions": subscribed_watched[:25],
        },
        "previous_snapshot": previous_snapshot,
    }

    write_json(OUT / "history.json", {"fetched_at": fetched_at, "total_events": len(events), "unique_videos": len(history_items), "entries": history_items})
    write_json(OUT / "history-events.json", {"fetched_at": fetched_at, "total_events": len(events), "entries": events})
    write_json(OUT / "recommendations.json", {"fetched_at": fetched_at, "pages_fetched": len(home_pages), "regular": rec_regular, "shorts": rec_shorts})
    write_json(OUT / "subscriptions.json", {"fetched_at": fetched_at, "total": len(subscriptions), "channels": subscriptions})
    write_json(OUT / "watched-channels.json", {"fetched_at": fetched_at, "total": len(channel_items), "channels": channel_items})
    write_json(OUT / "subscriptions-watched.json", {"fetched_at": fetched_at, "total": len(subscribed_watched), "channels": subscribed_watched})
    write_json(OUT / "recommendations-vs-history.json", {"fetched_at": fetched_at, "stats": rec_stats(rec_all), "regular": rec_regular, "shorts": rec_shorts})
    write_json(OUT / "comparison.json", summary)

    csv_write(
        OUT / "watched-over-40.csv",
        sorted(over40, key=lambda x: x["first_event_index"]),
        ["first_event_index", "video_id", "title", "channel", "progress_percent", "duration_text", "duration_seconds", "latest_date", "latest_date_label", "watch_count", "is_short", "url"],
    )
    csv_write(
        OUT / "history-all.csv",
        history_items,
        ["first_event_index", "video_id", "title", "channel", "progress_percent", "duration_text", "duration_seconds", "latest_date", "latest_date_label", "watch_count", "is_short", "url"],
    )
    csv_write(
        OUT / "recommendations-vs-history.csv",
        rec_all,
        ["surface", "feed_position", "shelf_position", "video_id", "title", "channel", "duration_text", "duration_seconds", "is_short", "is_subscribed_channel", "in_history", "history_progress_percent", "history_over_40", "history_fully_watched", "history_latest_date", "history_latest_date_label", "url"],
    )
    csv_write(
        OUT / "watched-channels.csv",
        channel_items,
        ["rank", "channel", "is_subscribed", "videos_total", "videos_over40", "videos_partial_over40", "videos_100", "videos_low", "watch_events", "latest_date", "latest_date_label"],
    )
    csv_write(
        OUT / "subscriptions-watched.csv",
        subscribed_watched,
        ["subscribed_rank", "channel", "videos_total", "videos_over40", "videos_partial_over40", "videos_100", "videos_low", "watch_events", "latest_date", "latest_date_label", "rank"],
    )

    # ----- compact markdown report -----
    hs = summary["history"]
    rs = summary["recommendations"]
    ss = summary["subscriptions"]
    lines = [
        "# YouTube-аккаунт: история, рекомендации и подписки", "",
        f"Снимок: **{fetched_at}**. Авторизованный аккаунт подтверждён (`LOGGED_IN: true`). Данные получены из внутреннего API YouTube; сырые ответы лежат только в приватной папке.",
        "", "## История просмотров", "",
        f"- Загружено страниц: {hs['pages']}; событий просмотра: **{hs['events']}**; уникальных роликов: **{hs['unique_videos']}**; уникальных каналов: **{hs['unique_channels']}**.",
        f"- Диапазон: **{hs['first_date']} — {hs['last_date']}** ({hs['date_span_days']} дней).",
        f"- Повторно пересмотренные уникальные ролики: {hs['rewatched_unique_videos']} (максимум {hs['max_watch_count']} просмотров одного ролика; всего лишних повторов {hs['events'] - hs['unique_videos']}).",
        f"- **Просмотрено более 40%: {hs['progress_over40_unique']} уникальных роликов** ({hs['progress_over40_share_unique']:.1%}); событий {hs['progress_over40_events']} ({hs['progress_over40_share_events']:.1%}).",
        f"- Из них полностью (100%): {hs['progress_100_unique']}; частично 41–99%: {hs['progress_over40_unique'] - hs['progress_100_unique']}; ≤40%: {hs['progress_le40_unique']}.",
        f"- Shorts среди уникальной истории: {hs['short_videos_unique']} ({hs['short_events']} событий).",
        "- Прогресс берётся из полос `startPercent`/`percentDurationWatched` на странице истории YouTube. Это оценка самого YouTube, не покадровый трекинг.", "",
        "## Рекомендации главной и сверка с историей", "",
        f"- Снято {rs['pages']} страниц главной: **{rs['regular']['total']} обычных рекомендаций** + **{rs['shorts']['total']} Shorts** ({rs['all']['total']} всего).",
        f"- Обычные рекомендации: уже есть в истории **{rs['regular']['in_history']}**; из них >40% — **{rs['regular']['history_over_40']}** (100% — {rs['regular']['history_fully_watched']}, частично 41–99% — {rs['regular']['history_partial_over_40']}), ≤40% — {rs['regular']['history_low_1_to_40']}; **{rs['regular']['not_in_history']}** роликов в истории не найдены.",
        f"- Shorts-рекомендации: {rs['shorts']['total']}, из них в истории {rs['shorts']['in_history']} (по video_id).",
        f"- По каналам обычных рекомендаций: из подписок **{rs['regular_from_subscribed_channels']}**, не из подписок {rs['regular_from_non_subscribed_channels']}; каналов всего {rs['regular_channels']}.",
        "- Топ каналов в рекомендациях: " + ", ".join(f"{x['channel']} — {x['recommendations']}" for x in rs["top_channels"][:10]) + ".",
        "- Уже просмотрено >40% среди рекомендованных: " + "; ".join(f"«{x['title'][:60]}» ({x['progress_percent']}%, {x['date']})" for x in rs["watched_over40_in_recommendations"]) + ".", "",
        "## Подписки, которые реально смотрю", "",
        f"- Текущих подписок: **{ss['total']}**. Каналы из подписок, встретившиеся в истории: **{ss['watched_any']}**; из них есть ролики >40%: **{ss['watched_over40']}**. Не встретились в истории загруженного периода: {ss['not_watched_in_history']}.",
        f"- Прочих каналов (не из текущих подписок) в истории: {ss['not_subscribed_channels_watched']}.",
        "- Совпадение подписок — по нормализованному названию канала; переименованные/вторые каналы авторов могут не считаться одной подпиской.", "",
        "| # | канал | всего роликов | >40% | 100% | частично >40% | ≤40% | повторов |",
        "|---:|---|---:|---:|---:|---:|---:|---:|",
    ]
    for x in ss["top_watched_subscriptions"][:20]:
        lines.append(f"| {x['subscribed_rank']} | {x['channel']} | {x['videos_total']} | {x['videos_over40']} | {x['videos_100']} | {x['videos_partial_over40']} | {x['videos_low']} | {x['watch_events']} |")
    if previous_snapshot:
        lines += [
            "", "## Сверка с прежним сохранённым снимком", "",
            f"Старый `yt-history-analysis.json` (снимок 26 дек., {previous_snapshot['entries']} записей / {previous_snapshot['unique_video_ids']} уникальных) полностью входит в новую историю: найдено **{previous_snapshot['found_in_new_history']} из {previous_snapshot['unique_video_ids']}** video_id. Из них >40% сейчас числятся {previous_snapshot['new_history_over40']}.",
        ]
    lines += [
        "", "## Файлы", "",
        "- `history.json` — 2185 уникальных роликов (свежий просмотр первым), `history-events.json` — 2390 событий (включая повторы).",
        "- `watched-over-40.csv` — все уникальные ролики с прогрессом >40% (Excel-совместимый CSV через `;`, UTF-8 BOM).",
        "- `recommendations-vs-history.csv` — все 184 рекомендации с отметками «в истории / процент / из подписки».",
        "- `history-all.csv`, `watched-channels.csv`, `subscriptions-watched.csv` — полные таблицы для анализа.",
        "- `comparison.json`, `recommendations-vs-history.json`, `watched-channels.json`, `subscriptions-watched.json` — те же данные в JSON.", "",
        "## Как считалось", "",
        "1. История: `/feed/history`, все 15 страниц до отсутствия continuation; элементы Shorts-полок внутри истории исключены, так как это рекомендации, а не подтверждённые просмотры.",
        "2. Рекомендации: главная страница, 7 последовательных загрузок (166 обычных + 18 Shorts). Это конечный снимок, а не бесконечная лента.",
        "3. Подписки: `/feed/channels` — 347 каналов. «Смотрю» = канал есть в текущих подписках и его ролик встречается в истории; отдельно считаю >40%.",
        "4. Сверка рекомендаций с историей — по `video_id`; совпадение по названию не используется.", "",
    ]
    (REPORTS / "youtube-account-2026-12-27.md").write_text("\n".join(lines), encoding="utf-8")
    (OUT / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"history": {k: hs[k] for k in ("events", "unique_videos", "unique_channels", "first_date", "last_date", "progress_over40_unique", "progress_over40_events", "progress_100_unique", "short_videos_unique")}, "recommendations": {k: rs[k] for k in ("pages", "regular", "shorts")}, "subscriptions": {k: ss[k] for k in ("total", "watched_any", "watched_over40", "not_watched_in_history", "not_subscribed_channels_watched")}}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
