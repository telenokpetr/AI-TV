from __future__ import annotations

from ai_tv_agent.config import load_agent_config
from ai_tv_agent.filters import candidate_year, qualification_reasons


def movie(**overrides):
    value = {
        "id": "tmdb:movie:1",
        "title": "Фильм",
        "kind": "movie",
        "date": "2026-01-01",
        "rating": 8.0,
        "votes": 500,
        "age": 6,
        "genres": [16],
    }
    value.update(overrides)
    return value


def test_my_thresholds_year_rating_and_votes() -> None:
    my = load_agent_config().channels["my"]
    assert qualification_reasons(movie(), my) == []
    assert any("год" in reason for reason in qualification_reasons(movie(date="2016-12-31"), my))
    assert any("рейтинг" in reason for reason in qualification_reasons(movie(rating=7.49), my))
    assert any("голосов" in reason for reason in qualification_reasons(movie(votes=199), my))


def test_kids_new_rules_keep_age_limit_but_drop_old_tmdb_year_and_genre_rules() -> None:
    kids = load_agent_config().channels["kids"]
    assert qualification_reasons(movie(), kids) == []
    old_general_cartoon = movie(date="2010-01-01", rating=5.0, votes=5)
    assert qualification_reasons(old_general_cartoon, kids) == []
    gaming = movie(kind="gaming", genres=[], rating=None, votes=None, age=None)
    assert qualification_reasons(gaming, kids) == []
    assert any("возраст" in reason for reason in qualification_reasons(movie(age=15), kids))


def test_relax_uses_kinopoisk_year_for_shows_and_no_rating_threshold() -> None:
    relax = load_agent_config().channels["relax"]
    show = {
        "id": "show:1",
        "title": "Шоу",
        "kind": "show",
        "date": "",
        "rating": None,
        "votes": None,
        "genres": [],
        "age": None,
    }
    assert candidate_year(show) is None
    assert candidate_year(show, {"matched": True, "year": 2024}) == 2024
    assert qualification_reasons(show, relax, {"matched": True, "year": 2024, "russian": True}) == []
    old = qualification_reasons(show, relax, {"matched": True, "year": 2015, "russian": True})
    assert any("год" in reason for reason in old)
    unknown = qualification_reasons(show, relax)
    assert any("год" in reason for reason in unknown)
    low_rating = movie(rating=5.0, votes=5, date="2020-01-01")
    assert qualification_reasons(low_rating, relax, {"matched": True, "russian": True}) == []
    foreign = qualification_reasons(low_rating, relax, {"matched": True, "russian": False, "countries": ["США"]})
    assert any("не русский" in reason for reason in foreign)
    health = movie(title="Красота и женское здоровье", rating=5.0, votes=5, date="2020-01-01")
    assert qualification_reasons(health, relax, {"matched": True, "russian": False, "countries": ["США"]}) == []
    assert any("тип" in reason for reason in qualification_reasons(movie(kind="gaming"), relax))
