from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, MagicMock

from iptv_manager.domain import MediaItem
from iptv_manager.releases import parse_feed
from iptv_manager.sources import YtDlpGateway


def test_recommendations_order_and_history(tmp_path):
    now = datetime.now(timezone.utc).timestamp()
    cookie = tmp_path / "cookies.txt"
    cookie.write_text("# test")
    sessions = []
    def factory(options):
        session = MagicMock()
        client = session.__enter__.return_value
        entries = [
            {"id": "o"*11, "title": "Older", "timestamp": now-10*86400},
            {"id": "w"*11, "title": "Watched", "timestamp": now},
            {"id": "f"*11, "title": "Fresh", "timestamp": now-3600},
            {"id": "n"*11, "title": "Newest", "timestamp": now},
            {"id": "f"*11, "title": "Duplicate"},
            {"id": "l"*11, "title": "Live", "live_status": "is_live"},
        ] if not sessions else [{"id":"w"*11}]
        client.extract_info.return_value = {"entries": iter(entries)}
        sessions.append(client)
        return session
    videos = YtDlpGateway(tmp_path, cookie, factory).recommendations()
    assert [v.title for v in videos] == ["Newest","Fresh","Older"]
    sessions[0].extract_info.assert_called_once_with(":ytrec", download=False)
    sessions[1].extract_info.assert_called_once_with(":ythis", download=False)


def test_vk_link_and_freshness(tmp_path):
    now = datetime.now(timezone.utc).timestamp()
    session = MagicMock()
    client = session.__enter__.return_value
    client.extract_info.return_value = {"entries": [
        {"id":"-1_2","title":"Old","timestamp":now-8*86400},
        {"id":"-1_3","title":"Recent","timestamp":now},
        {"id":"-1_4","title":"No date"},
    ]}
    videos = YtDlpGateway(tmp_path, ydl_factory=Mock(return_value=session)).community_videos("https://vk.com/club123")
    assert [v.url for v in videos] == ["https://vk.com/video-1_3"]
    client.extract_info.assert_called_once_with("https://vk.com/video/@club123?section=uploaded", download=False)


def test_recommendations_follow_url_results_for_rec_and_history(tmp_path):
    now = datetime.now(timezone.utc).timestamp()
    cookie = tmp_path / "cookies.txt"
    cookie.write_text("# test")
    rec, hist = MagicMock(), MagicMock()
    rec_client = rec.__enter__.return_value
    rec_client.extract_info.side_effect = [
        {"_type": "url", "url": "https://www.youtube.com/feed/recommended"},
        {"entries": [{"id": "a" * 11, "title": "Fresh", "timestamp": now}]},
    ]
    hist_client = hist.__enter__.return_value
    hist_client.extract_info.side_effect = [
        {"_type": "url", "url": "https://www.youtube.com/feed/history"},
        {"entries": []},
    ]
    sessions = iter([rec, hist])
    videos = YtDlpGateway(tmp_path, cookie, lambda options: next(sessions)).recommendations()

    assert [video.title for video in videos] == ["Fresh"]
    assert rec_client.extract_info.call_args_list[1].args == (
        "https://www.youtube.com/feed/recommended",
    )
    assert hist_client.extract_info.call_args_list[1].args == (
        "https://www.youtube.com/feed/history",
    )


def test_recommendations_survive_unavailable_history(tmp_path):
    now = datetime.now(timezone.utc).timestamp()
    cookie = tmp_path / "cookies.txt"
    cookie.write_text("# test")
    rec, hist = MagicMock(), MagicMock()
    rec.__enter__.return_value.extract_info.return_value = {
        "entries": [{"id": "a" * 11, "title": "Fresh", "timestamp": now}]
    }
    hist.__enter__.return_value.extract_info.side_effect = RuntimeError("history disabled")
    sessions = iter([rec, hist])

    videos = YtDlpGateway(tmp_path, cookie, lambda options: next(sessions)).recommendations()

    assert [video.title for video in videos] == ["Fresh"]


def test_stale_feed_entries_leave_queue_but_manual_membership_survives(repo, tmp_path):
    movie = MediaItem("x","my","Movie",tmp_path/"x",120,"youtube")
    repo.upsert_media(movie, recommended=True)
    repo.refresh_recommendation_ranks("my", ["x"])
    assert repo.list_ready_media("my") == [movie]
    repo.attach_media("kids","x")
    repo.refresh_recommendation_ranks("my", [])
    assert not repo.list_ready_media("my")
    assert repo.list_ready_media("kids")[0].id == "x"
    repo.attach_media("my","x")
    repo.refresh_recommendation_ranks("my", [])
    assert repo.list_ready_media("my") == [movie]


def test_release_is_only_queued_after_selecting_a_file(repo, tmp_path):
    now = datetime.now(timezone.utc)
    def entry(topic, date):
        return f'<entry><title>Film</title><link href="https://rutracker.org/forum/viewtopic.php?t={topic}"/><updated>{date.isoformat()}</updated></entry>'
    xml = '<feed xmlns="http://www.w3.org/2005/Atom">' + entry(1,now) + entry(2,now-timedelta(days=8)) + '</feed>'
    rows = list(parse_feed(xml.encode(),"Фильм",now))
    assert [row[0] for row in rows] == [1]
    with repo.connect() as db:
        db.executemany("INSERT INTO release_topics VALUES (?,?,?,?)",rows)
    repo.pick_release("my",1)
    assert repo.releases_for("my")[0]["picked"] and not repo.releases_for("kids")[0]["picked"]
    assert not repo.list_ready_media("my")
    repo.upsert_media(MediaItem("x","relax","Film",tmp_path/"x",1800,"local"))
    repo.pick_release("my",1,"x")
    assert repo.list_ready_media("my")[0].id == "x"
    assert not repo.list_ready_media("kids")


def test_relax_filters_russian_melodrama_and_womens_health_shows(repo):
    from iptv_manager.releases import suitable_for_relax
    assert suitable_for_relax(22,"Фильм [2026, мелодрама]")
    assert suitable_for_relax(9,"Сериал [мелодрама]")
    assert not suitable_for_relax(313,"Foreign movie [мелодрама]")
    assert not suitable_for_relax(9,"Сериал [детектив]")
    assert suitable_for_relax(24,"Модный приговор")
    assert suitable_for_relax(2139,"Жить здорово")
    assert not suitable_for_relax(2139,"Вскрытие")
    with repo.connect() as db:
        db.execute("INSERT INTO release_topics VALUES (1,'Мелодрама','Фильм',datetime('now'))")
        db.execute("INSERT INTO release_topics VALUES (2,'Боевик','Фильм',datetime('now'))")
        db.execute("INSERT INTO relax_topics VALUES (1)")
    assert [row["id"] for row in repo.releases_for("relax")] == [1]
    repo.pick_release("relax",2)
    assert {row["id"] for row in repo.releases_for("relax")} == {1,2}


def test_rutracker_account_uses_logout_action_as_login_marker(tmp_path,monkeypatch):
    from unittest.mock import MagicMock
    from iptv_manager.releases import check_rutracker_account
    cookie=tmp_path/"cookies.txt"
    cookie.write_text("# Netscape HTTP Cookie File\n"
                      ".rutracker.net\tTRUE\t/\tTRUE\t4102444800\tbb_session\ttest-session\n")
    session=MagicMock()
    session.__enter__.return_value=session
    response=session.get.return_value
    response.text='<img src="logout.gif" onclick="BB.logout()">'
    monkeypatch.setattr("iptv_manager.releases.httpx.Client",lambda **kwargs:session)
    assert check_rutracker_account(cookie)["authenticated"]
    response.text='<img src="logout.gif">'
    assert not check_rutracker_account(cookie)["authenticated"]
