from types import SimpleNamespace

import httpx

from iptv_manager.tvheadend import TvheadendClient, render_input_playlist


def test_input_playlist_has_three_numbered_channels():
    text = render_input_playlist("http://controller:8000/")

    assert text.count("#EXTINF") == 3
    assert 'tvg-id="my"' in text and 'tvg-chno="1"' in text
    assert 'tvg-id="kids"' in text and 'tvg-chno="2"' in text
    assert "http://controller:8000/streams/relax" in text
    assert "http://controller:8000//streams" not in text


def test_client_endpoints():
    client = TvheadendClient("http://192.168.1.10:9981", "http://192.168.1.10:9981")

    assert client.health_url == "http://192.168.1.10:9981/ping"
    assert client.playlist_url() == "http://192.168.1.10:9981/playlist"


def test_health_accepts_only_pong(monkeypatch):
    client = TvheadendClient("http://tvh:9981", "http://nas:9981")
    monkeypatch.setattr(
        "iptv_manager.tvheadend.httpx.get",
        lambda url, timeout: SimpleNamespace(status_code=200, text="PONG"),
    )
    assert client.health() is True

    monkeypatch.setattr(
        "iptv_manager.tvheadend.httpx.get",
        lambda url, timeout: SimpleNamespace(status_code=200, text="not ready"),
    )
    assert client.health() is False


def test_health_returns_false_when_tvheadend_is_unreachable(monkeypatch):
    client = TvheadendClient("http://tvh:9981", "http://nas:9981")

    def unavailable(url, timeout):
        raise httpx.ConnectError("unavailable")

    monkeypatch.setattr("iptv_manager.tvheadend.httpx.get", unavailable)

    assert client.health() is False
