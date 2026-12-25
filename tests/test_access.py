import asyncio
import base64
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from iptv_manager.access import AccessStore
from iptv_manager.config import Settings
from iptv_manager.stream_hub import StreamHub
from iptv_manager.web import create_app


def headers(username='admin', password='secret'):
    return {'Authorization': 'Basic ' + base64.b64encode(f'{username}:{password}'.encode()).decode()}


def make_client(repo, tmp_path, **options):
    settings = Settings(admin_user='admin', admin_password='secret', data_dir=tmp_path)
    return TestClient(create_app(settings, repo, Mock(), StreamHub(), Mock()), **options)


def test_plus_creates_numbered_clients_with_ready_credentials(repo, tmp_path):
    api = make_client(repo, tmp_path)
    assert api.post('/api/clients').status_code == 401
    assert api.get('/clients').status_code == 401
    first = api.post('/api/clients', headers=headers())
    assert first.status_code == 201
    row = first.json()
    assert row['username'] == 'usertv1' and row['channels'] == ['my', 'kids', 'relax']
    assert re.fullmatch('[A-Za-z0-9]{8}', row['password'])
    assert any(c.isdigit() for c in row['password']) and any(c.isalpha() for c in row['password'])
    playlist = api.get(row['playlist_url'])
    assert playlist.status_code == 200 and playlist.text.count('#EXTINF') == 3
    for line in playlist.text.splitlines():
        if line.startswith('http'):
            query = parse_qs(urlparse(line).query)
            assert query == {'username': [row['username']], 'password': [row['password']]}
    assert api.get('/api/account', headers=headers(row['username'], row['password'])).status_code == 401
    api.delete('/api/clients/' + row['id'], headers=headers())
    assert api.get(row['playlist_url']).status_code == 401
    second = make_client(repo, tmp_path).post('/api/clients', headers=headers()).json()
    assert second['username'] == 'usertv2'
    assert playlist.headers['cache-control'] == 'no-store'


def test_permissions_disable_password_reset_and_validation(repo, tmp_path):
    api = make_client(repo, tmp_path)
    row = api.post('/api/clients', headers=headers()).json()
    path = '/api/clients/' + row['id']
    for channels in [[], ['my', 'my'], ['unknown']]:
        assert api.patch(path, headers=headers(), json={'channels': channels}).status_code == 422
    assert api.patch(path, headers=headers(), json={'channels': ['kids']}).status_code == 200
    playlist = api.get(row['playlist_url'])
    assert playlist.text.count('#EXTINF') == 1 and ',Kids\n' in playlist.text
    query = urlparse(row['playlist_url']).query
    assert api.get('/iptv/streams/my?' + query).status_code == 403
    assert api.patch(path, headers=headers(), json={'enabled': False}).status_code == 200
    assert api.get(row['playlist_url']).status_code == 401
    api.patch(path, headers=headers(), json={'enabled': True})
    new = api.post(path + '/password', headers=headers()).json()
    assert new['password'] != row['password']
    assert api.get(row['playlist_url']).status_code == 401
    assert api.get(new['playlist_url']).status_code == 200
    assert api.patch('/api/clients/missing', headers=headers(), json={'enabled': False}).status_code == 404
    assert api.post(path, headers=headers(), json={}).status_code == 405


def test_admin_change_persists_without_reviving_environment_password(repo, tmp_path):
    api = make_client(repo, tmp_path)
    old_playlist = api.get('/api/account', headers=headers()).json()['playlist_url']
    row = api.post('/api/clients', headers=headers()).json()
    payload = {'username': 'owner', 'current_password': 'wrong', 'password': 'Новый пароль +&?123'}
    assert api.post('/api/account', headers=headers(), json=payload).status_code == 403
    payload['current_password'] = 'secret'
    assert api.post('/api/account', headers=headers(), json=payload | {'username': row['username']}).status_code == 409
    assert api.post('/api/account', headers=headers(), json=payload | {'password': 'short'}).status_code == 422
    assert api.post('/api/account', headers=headers() | {'Origin': 'http://other-site'}, json=payload).status_code == 403
    updated = api.post('/api/account', headers=headers(), json=payload)
    assert updated.status_code == 200
    playlist = updated.json()['playlist_url']
    assert parse_qs(urlparse(playlist).query)['password'] != [payload['password']]
    assert api.get('/iptv/playlist.m3u', params={'username':'owner', 'password':payload['password']}).status_code == 401
    restarted = make_client(repo, tmp_path)
    assert restarted.get('/api/account', headers=headers()).status_code == 401
    assert restarted.get(old_playlist).status_code == 401
    assert restarted.get(playlist).status_code == 200
    assert restarted.get('/api/account', headers=headers('owner', payload['password'])).status_code == 200
    assert restarted.get(row['playlist_url']).status_code == 200
    with repo.connect() as db:
        stored = db.execute("SELECT value FROM access_settings WHERE key='admin'").fetchone()[0]
        assert payload['password'] not in stored and 'secret' not in stored


def test_worker_auth_survives_admin_change_but_cannot_manage_clients(repo, tmp_path):
    api = make_client(repo, tmp_path)
    token = AccessStore(repo).worker_token()
    service_headers = {'Authorization': 'Bearer ' + token}
    api.app.preparation.prepare_cached.return_value = {'my': Mock(entries=[])}
    api.post('/api/account', headers=headers(), json={'username': 'owner', 'current_password': 'secret', 'password': 'New-Password-12345'})
    assert api.post('/api/jobs/prepare-cached', headers=service_headers).status_code == 200
    assert api.get('/api/clients', headers=service_headers).status_code == 401
    assert api.post('/api/jobs/prepare-cached', headers={'Authorization': 'Bearer wrong'}).status_code == 401


def test_remembered_session_survives_browser_and_app_restart(repo, tmp_path):
    api = make_client(repo, tmp_path)
    response = api.get('/account', headers=headers())
    cookie = response.headers['set-cookie']
    assert 'HttpOnly' in cookie and 'SameSite=strict' in cookie
    assert 'Max-Age=31536000' in cookie
    token = api.cookies.get('ai_tv_session')
    assert token and 'secret' not in token
    reopened = make_client(repo, tmp_path)
    reopened.cookies.set('ai_tv_session', token)
    assert reopened.get('/').status_code == 200
    assert reopened.get('/api/account').json()['username'] == 'admin'
    embedded = reopened.get('/clients', headers={'X-Forwarded-Prefix': '/ai-tv'})
    assert embedded.status_code == 200
    assert 'Max-Age=31536000' in embedded.headers['set-cookie']
    assert reopened.post('/api/clients', headers={'Origin': 'http://other-site'}).status_code == 403
    with repo.connect() as db:
        assert not db.execute('SELECT 1 FROM access_settings WHERE key LIKE ? OR value=?',
                              ('%' + token + '%', token)).fetchone()


def test_changed_password_revokes_remembered_sessions(repo, tmp_path):
    api = make_client(repo, tmp_path)
    api.get('/', headers=headers())
    token = api.cookies.get('ai_tv_session')
    assert api.post('/api/account', json={'username':'owner', 'current_password':'secret',
                                         'password':'New-Password-12345'}).status_code == 200
    assert AccessStore(repo).session_username(token) is None
    assert AccessStore(repo).create_session('admin', 'secret') is None
    assert api.get('/api/clients').status_code == 401


def test_service_polling_does_not_create_browser_sessions(repo, tmp_path):
    api = make_client(repo, tmp_path)
    assert 'set-cookie' not in api.get('/api/account', headers=headers()).headers
    with repo.connect() as db:
        assert db.execute("SELECT count(*) FROM access_settings WHERE key LIKE 'session:%'").fetchone()[0] == 0
    response = api.get('/account', headers=headers() | {'X-Forwarded-Proto':'https',
                                                     'X-Forwarded-Prefix':'/ai-tv'})
    assert response.status_code == 200 and 'Secure' in response.headers['set-cookie']
    api.cookies.set('ai_tv_session', 'x' * 43)
    assert api.get('/api/clients').status_code == 401


def test_internal_stream_inputs_cannot_bypass_client_access(repo, tmp_path):
    external = make_client(repo, tmp_path, client=('192.168.1.50', 50000))
    assert external.get('/streams/my').status_code == 403
    assert external.get('/tvheadend/channels.m3u').status_code == 403
    assert external.get('/streams/my', headers={'X-Forwarded-For': '127.0.0.1'}).status_code == 403
    internal = make_client(repo, tmp_path, client=('172.31.7.4', 50000))
    assert internal.get('/tvheadend/channels.m3u').status_code == 200


def test_embedded_pages_links_and_authenticated_playlist(repo, tmp_path):
    api = make_client(repo, tmp_path)
    prefixed = headers() | {'X-Forwarded-Prefix': '/ai-tv'}
    for route in ['/', '/clients', '/account']:
        response = api.get(route, headers=prefixed)
        assert response.status_code == 200
        assert '/ai-tv/clients' in response.text and '/ai-tv/account' in response.text
        assert response.headers['referrer-policy'] == 'no-referrer'
    account = api.get('/api/account', headers=prefixed).json()
    assert account['playlist_url'].startswith('http://testserver/ai-tv/iptv/playlist.m3u?')
    row = api.post('/api/clients', headers=prefixed).json()
    assert row['playlist_url'].startswith('http://testserver/ai-tv/iptv/playlist.m3u?')
    response = api.get(row['playlist_url'], headers={'X-Forwarded-Prefix': '/ai-tv'})
    assert response.status_code == 200 and '/ai-tv/iptv/streams/my?' in response.text
    assert api.get('/api/clients', headers=prefixed).headers['cache-control'] == 'no-store'


def test_concurrent_plus_never_reuses_numbers(repo, tmp_path):
    store = AccessStore(repo)
    store.initialize('admin', 'secret')
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(lambda _: store.create_automatic_client(), range(12)))
    assert len(set(ids)) == 12
    assert {row['username'] for row in store.clients()} == {f'usertv{i}' for i in range(1, 13)}


@pytest.mark.asyncio
async def test_disabling_client_ends_active_stream(repo, tmp_path, monkeypatch):
    api = make_client(repo, tmp_path)
    store = AccessStore(repo)
    client_id = store.create_automatic_client()
    row = store.clients()[0]
    endpoint = next(route.endpoint for route in api.app.routes if getattr(route, 'path', '') == '/iptv/streams/{channel}')
    response = await endpoint('my', row['username'], row['password'])
    store.update_client(client_id, enabled=False)
    # Advance only the stream's check clock, without affecting asyncio timers.
    clock = Mock()
    clock.monotonic.side_effect = [0, 6]
    monkeypatch.setattr('iptv_manager.web.time', clock)
    # An idle stream is also revalidated (normally at most five seconds).
    original = asyncio.wait_for
    async def immediate_timeout(awaitable, timeout):
        return await original(awaitable, timeout=0.001)
    monkeypatch.setattr('iptv_manager.web.asyncio.wait_for', immediate_timeout)
    assert [chunk async for chunk in response.body_iterator] == []
