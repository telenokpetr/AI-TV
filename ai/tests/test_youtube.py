from __future__ import annotations

from ai_tv_agent.store import Store
from ai_tv_agent.youtube import (
    candidate_from_result,
    import_youtube_candidates,
    rejection_reason,
)


def result(video_id: str, title: str = "Игровое шоу для детей", *, duration: int = 600, views: int = 50000) -> dict:
    return {
        "video_id": video_id,
        "title": title,
        "channel": "Детский канал",
        "channel_id": "UCtest",
        "uploader_id": "@test",
        "duration": duration,
        "views": views,
    }


def test_candidate_from_result_for_gaming_show_and_kids_vlog() -> None:
    gaming = candidate_from_result(result("abcDEF12345"), "gaming_show")
    assert gaming["id"] == "youtube:abcDEF12345"
    assert gaming["kind"] == "gaming" and gaming["youtube_group"] == "gaming_show"
    assert gaming["source"] == "YouTube / Детский канал"
    assert gaming["url"] == "https://www.youtube.com/watch?v=abcDEF12345"
    assert gaming["score"] == 50000.0 and gaming["views"] == 50000
    vlog = candidate_from_result(result("xyz98765432", "Детский влог"), "kids_vlog")
    assert vlog["kind"] == "youtube" and vlog["youtube_group"] == "kids_vlog"


def test_rejection_filters_duration_language_and_unsafe_words() -> None:
    assert rejection_reason(result("ok12345678")) is None
    assert rejection_reason(result("short12345", duration=30)) is not None
    assert rejection_reason(result("lowviews12", views=100)) is not None
    assert rejection_reason(result("nocy13579", "English only")) is not None
    assert rejection_reason(result("horr123456", "Страшный хоррор для детей")) is not None


def test_relax_beauty_health_group_bypasses_children_blocklist() -> None:
    gynecology = result("med12345678", "Эрозия, ВПЧ и безопасный секс: гинеколог отвечает")
    assert rejection_reason(gynecology) is not None
    assert rejection_reason(gynecology, group="relax_beauty_health") is None
    candidate = candidate_from_result(gynecology, "relax_beauty_health")
    assert candidate["kind"] == "youtube" and candidate["youtube_group"] == "relax_beauty_health"


def test_import_youtube_candidates_inserts_metadata_only_and_skips_existing() -> None:
    with Store(":memory:") as store:
        first = import_youtube_candidates(store, "kids", [result("vid00000001"), result("vid00000002")], group="gaming_show")
        assert first["new"] == 2 and first["selected"] == 2
        stored = store.get_candidate("kids", "youtube:vid00000001")
        assert stored is not None and stored["origin"] == "youtube"
        assert stored["kind"] == "gaming"
        assert stored["payload"]["youtube_group"] == "gaming_show"
        assert store.latest_feedback_map("kids") == {}
        second = import_youtube_candidates(
            store, "kids", [result("vid00000001"), result("vid00000003"), result("vid00000004")],
            group="gaming_show", max_new=1,
        )
        assert second["new"] == 1 and second["selected"] == 1 and second["skipped"] == 1
        assert store.get_candidate("kids", "youtube:vid00000003") is not None
        assert store.get_candidate("kids", "youtube:vid00000004") is None
