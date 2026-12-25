from pathlib import Path
from unittest.mock import Mock

import pytest

from iptv_manager.torrent_import import TorrentImporter, confined, CATEGORY

HASH = "a"*40


def setup_importer(repo,tmp_path):
    downloads=tmp_path/"downloads"
    source=downloads/"complete"/"Show"/"S01E01.mkv"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"own test video")
    series=tmp_path/"series"
    client=Mock()
    client.call.return_value=[{"name":"Show/S01E01.mkv","priority":1,"progress":1,"size":len(source.read_bytes())}]
    importer=TorrentImporter(client,repo,downloads,series,tmp_path/"manifests",Mock())
    torrent={"hash":HASH,"name":"Show","category":CATEGORY,"size":len(source.read_bytes()),
             "progress":1,"amount_left":0,"save_path":"/data/downloads/complete","state":"uploading"}
    return importer,client,source,torrent


def test_import_stops_torrent_moves_video_and_preserves_history(repo,tmp_path):
    importer,client,source,torrent=setup_importer(repo,tmp_path)
    assert importer.process(torrent)
    client.stop.assert_called_with(HASH)
    assert not source.exists()
    destination=next(importer.series.rglob("*.mkv"))
    assert destination.read_bytes()==b"own test video"
    assert destination.stat().st_mode & 0o004
    assert destination.parents[1].stat().st_mode & 0o005 == 0o005
    assert repo.list_downloads("my")[0]["state"]=="imported"
    assert importer.process(torrent)
    importer.prepared()
    assert not importer.process(torrent)
    assert all(call.args[0]!="torrents/delete" for call in client.call.call_args_list)


def test_failed_validation_keeps_original_video(repo,tmp_path):
    importer,client,source,torrent=setup_importer(repo,tmp_path)
    importer.validator.validate.side_effect=ValueError("broken")
    with pytest.raises(ValueError,match="broken"):
        importer.process(torrent)
    assert source.exists()
    assert not list(importer.series.rglob("*.mkv"))


def test_retry_after_copy_failure_is_safe(repo,tmp_path,monkeypatch):
    importer,client,source,torrent=setup_importer(repo,tmp_path)
    original=Path.unlink
    def fail_cleanup(path,*args,**kw):
        if path==source:raise OSError("temporary failure")
        return original(path,*args,**kw)
    monkeypatch.setattr(Path,"unlink",fail_cleanup)
    with pytest.raises(OSError):
        importer.process(torrent)
    assert source.exists() and next(importer.series.rglob("*.mkv")).exists()
    monkeypatch.setattr(Path,"unlink",original)
    assert importer.process(torrent)
    assert not source.exists()
    assert len(list(importer.series.rglob("*.mkv")))==1


def test_incomplete_and_other_categories_never_import(repo,tmp_path):
    importer,client,source,torrent=setup_importer(repo,tmp_path)
    torrent.update(progress=.5,amount_left=5,state="downloading")
    assert not importer.process(torrent)
    client.stop.assert_not_called()
    torrent.update(category="other",progress=1,amount_left=0)
    client.call.return_value=[torrent]
    assert not importer.tick()
    assert source.exists()


def test_paths_cannot_escape_storage(tmp_path):
    with pytest.raises(ValueError):
        confined(tmp_path,"../outside.mkv")
    with pytest.raises(ValueError):
        confined(tmp_path,"/outside.mkv")


def test_qbittorrent_53_accepts_empty_successful_login(monkeypatch):
    import httpx
    from iptv_manager.torrent_import import QbittorrentClient
    def handler(request):
        return httpx.Response(204,headers={"Set-Cookie":"SID=test; Path=/"})
    client=httpx.Client(transport=httpx.MockTransport(handler),base_url="http://qbit/api/v2/")
    monkeypatch.setattr(httpx,"Client",lambda **kwargs:client)
    qbit=QbittorrentClient("http://qbit",{"username":"test","password":"test"})
    assert qbit.http.cookies.get("SID")=="test"
    client.close()


def test_finalization_retries_after_tag_failure(repo, tmp_path):
    importer, client, source, torrent = setup_importer(repo, tmp_path)
    original_call = client.call.side_effect
    def fail_tag(endpoint, *args, **kwargs):
        if endpoint == "torrents/addTags":
            raise RuntimeError("tag failed")
        return [{"name":"Show/S01E01.mkv", "priority":1, "progress":1,
                 "size":len(b"own test video")}]
    client.call.side_effect = fail_tag
    with pytest.raises(RuntimeError, match="tag failed"):
        importer.process(torrent)
    client.call.side_effect = original_call
    assert importer.process(torrent)
    assert repo.download_state("torrent:" + HASH) == "imported"


def test_trusted_network_skips_password_login(monkeypatch):
    import httpx
    from iptv_manager.torrent_import import QbittorrentClient
    calls = []
    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, text="v5.3.2")
    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://qbit/api/v2/")
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client)
    qbit = QbittorrentClient("http://qbit", {})
    assert calls == ["/api/v2/app/version"]
    qbit.http.close()
