from __future__ import annotations

from pathlib import Path

from ai_tv_agent.channel_copy import copy_rated_candidates
from ai_tv_agent.config import load_agent_config
from ai_tv_agent.filters import qualified_candidates
from ai_tv_agent.store import Store


def test_copy_all_rated_kids_cartoons_to_my_with_same_rating_and_manual_visibility() -> None:
    profile = load_agent_config().channels["my"]
    with Store(":memory:") as store:
        store.upsert_candidates(
            "kids",
            [
                {
                    "id": "youtube:cartoon123",
                    "title": "Любимый мультфильм",
                    "kind": "youtube",
                    "source": "YouTube",
                    # No release year: the automatic My filter would reject this,
                    # but the owner explicitly asked to duplicate rated Kids cards.
                },
                {"id": "youtube:unrated", "title": "Без оценки", "kind": "youtube"},
                {"id": "youtube:disliked", "title": "Нелюбимый", "kind": "youtube"},
            ],
            origin="youtube",
        )
        store.set_feedback("kids", "youtube:cartoon123", "like", "нравится")
        store.set_feedback("kids", "youtube:disliked", "dislike", "не нравится")
        result = copy_rated_candidates(store, "kids", "my", all_rated=True)
        assert result["requested"] == 2 and result["copied"] == 2
        copied = store.get_candidate("my", "youtube:cartoon123")
        assert copied is not None and copied["origin"] == "manual"
        assert copied["payload"]["manual_channel_include"] is True
        assert copied["payload"]["copied_from_channel"] == "kids"
        assert store.latest_feedback_map("my")["youtube:cartoon123"]["label"] == "like"
        assert store.latest_feedback_map("my")["youtube:disliked"]["label"] == "dislike"
        assert "kids" in store.latest_feedback_map("my")["youtube:cartoon123"]["note"]
        assert store.get_candidate("my", "youtube:unrated") is None

        qualified, rejected = qualified_candidates(store, "my", profile, {})
        assert {item["candidate_id"] for item in qualified} == {"youtube:cartoon123", "youtube:disliked"}
        assert rejected == {}


def test_copy_selected_foreign_love_drama_to_relax_keeps_like_and_is_manually_visible() -> None:
    profile = load_agent_config().channels["relax"]
    candidate_id = "tmdb:movie:398818"
    with Store(":memory:") as store:
        store.upsert_candidates(
            "my",
            [
                {
                    "id": candidate_id,
                    "title": "Call Me by Your Name",
                    "kind": "movie",
                    "date": "2017-11-24",
                    "rating": 8.1,
                    "votes": 1000,
                    "localized_title": "Назови меня своим именем",
                    "localized_countries": ["Италия", "США"],
                    "localized_genres": ["романтика", "драма"],
                }
            ],
            origin="harvest",
        )
        store.set_feedback("my", candidate_id, "like", "оценка через веб-панель")
        result = copy_rated_candidates(store, "my", "relax", candidate_ids=[candidate_id])
        assert result["copied"] == 1
        target = store.get_candidate("relax", candidate_id)
        assert target["payload"]["manual_channel_include"] is True
        assert target["payload"]["localized_title"] == "Назови меня своим именем"
        assert store.latest_feedback_map("relax")[candidate_id]["label"] == "like"
        qualified, rejected = qualified_candidates(store, "relax", profile, {})
        assert [item["candidate_id"] for item in qualified] == [candidate_id]
        assert rejected == {}


def test_copy_is_idempotent_preserves_target_rating_and_handles_missing_or_unrated() -> None:
    with Store(":memory:") as store:
        store.upsert_candidates("kids", [{"id": "c1", "title": "Оценён", "kind": "youtube"}, {"id": "c2", "title": "Без оценки", "kind": "youtube"}])
        store.set_feedback("kids", "c1", "like")
        first = copy_rated_candidates(store, "kids", "my", candidate_ids=["c1"])
        assert first["copied"] == 1
        store.set_feedback("my", "c1", "dislike", "передумал")
        second = copy_rated_candidates(store, "kids", "my", candidate_ids=["c1"])
        assert second["already_rated"] == 1 and second["copied"] == 0
        assert store.latest_feedback_map("my")["c1"]["label"] == "dislike"
        result = copy_rated_candidates(store, "kids", "my", candidate_ids=["c2", "missing"])
        assert result["no_rating"] == 1 and result["missing_source"] == 1


def test_move_hides_cards_in_source_but_keeps_history_and_existing_target_rating() -> None:
    with Store(":memory:") as store:
        store.upsert_candidates(
            "kids",
            [{"id": "cartoon1", "title": "Мультфильм 1", "kind": "youtube"}, {"id": "cartoon2", "title": "Мультфильм 2", "kind": "youtube"}],
            origin="youtube",
        )
        store.set_feedback("kids", "cartoon1", "like")
        store.set_feedback("kids", "cartoon2", "dislike")
        # First duplicate one normally (like the earlier Kids -> My request).
        copy_rated_candidates(store, "kids", "my", candidate_ids=["cartoon1"])
        result = copy_rated_candidates(
            store, "kids", "my", candidate_ids=["cartoon1", "cartoon2"], remove_from_source=True
        )
        assert result["copied"] == 1 and result["already_rated"] == 1
        assert result["removed_from_source"] == 2
        assert store.list_candidates("kids") == []
        inactive = {item["candidate_id"]: item for item in store.list_candidates("kids", active_only=False)}
        assert set(inactive) == {"cartoon1", "cartoon2"}
        assert all(item["active"] is False for item in inactive.values())
        # Rating history survives in the inactive source rows, target labels are intact.
        assert {key: value["label"] for key, value in store.latest_feedback_map("kids").items()} == {"cartoon1": "like", "cartoon2": "dislike"}
        assert {key: value["label"] for key, value in store.latest_feedback_map("my").items()} == {"cartoon1": "like", "cartoon2": "dislike"}


def test_manual_copy_overrides_old_kids_blocked_list() -> None:
    profile = load_agent_config().channels["kids"]
    blocked_id = profile.blocked_candidate_ids[0]
    with Store(":memory:") as store:
        store.upsert_candidates("my", [{"id": blocked_id, "title": "Ранее заблокированный мультфильм", "kind": "movie"}])
        store.set_feedback("my", blocked_id, "like")
        result = copy_rated_candidates(store, "my", "kids", candidate_ids=[blocked_id])
        assert result["copied"] == 1
        qualified, rejected = qualified_candidates(store, "kids", profile, {})
        assert [item["candidate_id"] for item in qualified] == [blocked_id]
        assert rejected == {}
