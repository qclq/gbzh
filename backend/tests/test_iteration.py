from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from socket import socket

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import main
from app.models import LoginSession
from app.security import token_hash

from test_api import HEADERS, admin_login, login, make_client, post, register


def approve(client):
    assert admin_login(client).status_code == 200
    for member in client.get('/api/admin/users').json():
        result = client.patch(f"/api/admin/users/{member['id']}", json={'status': 'pass'}, headers=HEADERS)
        assert result.status_code == 200


def test_members_and_stale_tab_keep_their_identity(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        assert register(client, '甲').status_code == 201
        assert register(client, '乙').status_code == 201
        approve(client)
        other = TestClient(client.app)
        first = login(client, '甲').json()
        second = login(other, '乙').json()

        def read(index):
            browser, account = (client, first) if index % 2 else (other, second)
            response = browser.get('/api/auth/me')
            assert response.json()['name'] == account['name']
            assert 'no-store' in response.headers['Cache-Control']
            assert response.headers['X-Accel-Expires'] == '0'

        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(read, range(40)))

        cookie = client.cookies.get('shengying_member')
        stale = {**HEADERS, 'X-Session-User': first['id']}
        assert other.post('/api/community', json={'kind': 'message', 'zone': 'home', 'text': '旧标签页'},
                          headers=stale).status_code == 401
        assert client.post('/api/auth/logout', headers=HEADERS).status_code == 200
        assert client.get('/api/auth/me', headers={'Cookie': f'shengying_member={cookie}'}).status_code == 401
        response = client.get('/api/auth/me')
        assert response.status_code == 401
        assert response.headers['Cache-Control'] == 'private, no-store'
        assert response.headers['X-Accel-Expires'] == '0'
        assert other.get('/api/auth/me').json()['name'] == '乙'
        other.close()


def test_cohorts_and_scope_moderation(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        registration = {'name': '新人', 'year': 2026, 'password': 'memberpass'}
        config = client.get('/api/config').json()
        assert config['years'] == [2026, 2025, 2024, 2023]
        assert config['upload_batch_limit'] == 30
        assert client.get('/api/stats').json() == {'registered': 0}
        for year in (2022, 2027):
            assert post(client, '/api/auth/register',
                        {**registration, 'year': year, 'column': '读书时间'}).status_code == 422
        assert config['upload_limits'] == {'image': 1024 ** 3, 'audio': 1024 ** 3, 'video': 3 * 1024 ** 3}
        assert post(client, '/api/auth/register', {**registration, 'column': '英语沙龙'}).status_code == 422
        assert post(client, '/api/auth/register', {**registration, 'column': '新闻纵览'}).status_code == 201
        assert client.get('/api/stats').json() == {'registered': 1}
        approve(client)
        account = login(client, '新人').json()
        assert account['columns'] == ['总', '新闻纵览', '读书时间', '榜样力量', '中华文脉', '当代青年']
        payload = {'kind': 'message', 'zone': 'column', 'year': 2026, 'column': '新闻纵览', 'text': '栏目留言'}
        created = post(client, '/api/community', payload)
        assert created.status_code == 201
        entry_id = created.json()['id']
        assert client.get('/api/community', params={'zone': 'column', 'year': 2026, 'column': '榜样力量'}).json()['entries'] == []
        assert client.get('/api/community').json()['entries'] == []
        assert client.put(f'/api/admin/community/{entry_id}', json=payload, headers=HEADERS).status_code == 403
        assert client.delete(f'/api/admin/community/{entry_id}', headers=HEADERS).status_code == 403
        assert client.get('/api/community', params={'zone': 'column', 'year': 2026,
                                                   'column': '新闻纵览'}).json()['entries'][0]['id'] == entry_id
        assert admin_login(client).status_code == 200
        assert client.put(f'/api/admin/community/{entry_id}', json={**payload, 'featured': True}, headers=HEADERS).status_code == 200
        assert client.get('/api/community').json()['featured'][0]['text'] == '栏目留言'
        assert client.delete(f'/api/admin/community/{entry_id}', headers=HEADERS).status_code == 200
        assert client.get('/api/community').json()['featured'] == []
        assert client.get('/api/community/changes', params={'zone': 'column', 'year': 2026,
                          'column': '新闻纵览', 'id': entry_id}).json()['entries'] == []


def test_member_cookie_survives_application_restart_until_fixed_expiry(tmp_path, monkeypatch):
    issue_time = main.now()
    monkeypatch.setattr(main, 'now', lambda: issue_time)
    first, _ = make_client(tmp_path)
    with first:
        assert register(first, '重开账号').status_code == 201
        approve(first)
        admin_cookie = next(value for value in admin_login(first).headers.get_list('set-cookie')
                            if value.startswith('shengying_admin=') and 'Max-Age=43200' in value)
        assert 'HttpOnly' in admin_cookie
        response = login(first, '重开账号')
        assert response.status_code == 200
        member_cookie = next(value for value in response.headers.get_list('set-cookie')
                             if value.startswith('shengying_member=') and 'Max-Age=2592000' in value)
        assert 'HttpOnly' in member_cookie
        assert 'Path=/api' in member_cookie
        assert 'SameSite=lax' in member_cookie
        token = first.cookies.get('shengying_member')

    # Recreate the application with the same persistent database and the browser's original cookie.
    second, _ = make_client(tmp_path)
    cookie = {'Cookie': f'shengying_member={token}'}
    with second:
        monkeypatch.setattr(main, 'now', lambda: issue_time + timedelta(days=30, seconds=-1))
        restored = second.get('/api/auth/me', headers=cookie)
        assert restored.json()['name'] == '重开账号'
        assert 'Set-Cookie' not in restored.headers
        monkeypatch.setattr(main, 'now', lambda: issue_time + timedelta(days=30))
        expired = second.get('/api/auth/me', headers=cookie)
        assert expired.status_code == 401
        assert any(value.startswith('shengying_member=') and 'Max-Age=0' in value
                   for value in expired.headers.get_list('set-cookie'))


def test_old_session_keeps_its_expiry_and_is_purged_on_restart(tmp_path, monkeypatch):
    issue_time = main.now()
    monkeypatch.setattr(main, 'now', lambda: issue_time)
    monkeypatch.setenv('MEMBER_SESSION_SECONDS', '604800')
    first, _ = make_client(tmp_path)
    with first:
        assert register(first, '旧会话').status_code == 201
        approve(first)
        assert 'Max-Age=604800' in login(first, '旧会话').headers['Set-Cookie']
        token = first.cookies.get('shengying_member')

    monkeypatch.delenv('MEMBER_SESSION_SECONDS')
    second, _ = make_client(tmp_path)
    with second:
        monkeypatch.setattr(main, 'now', lambda: issue_time + timedelta(days=7))
        assert second.get('/api/auth/me', headers={'Cookie': f'shengying_member={token}'}).status_code == 401
        assert 'Max-Age=2592000' in login(second, '旧会话').headers['Set-Cookie']

    third, _ = make_client(tmp_path)
    with third, Session(third.app.state.engine) as db:
        assert db.get(LoginSession, token_hash(token)) is None
        assert db.scalar(select(LoginSession)).expires_at == issue_time + timedelta(days=37)


def test_password_change_revokes_all_member_sessions_and_validation_hides_password(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        assert register(client, '改密成员').status_code == 201
        approve(client)
        with closing(TestClient(client.app)) as other:
            account = login(client, '改密成员').json()
            assert login(other, '改密成员').status_code == 200
            secret = 'submitted-password-' * 10
            invalid = post(client, '/api/auth/password', {'current_password': secret, 'new_password': 'new-password'})
            assert invalid.status_code == 422
            assert secret not in invalid.text
            invalid = login(client, '改密成员', secret)
            assert invalid.status_code == 422
            assert secret not in invalid.text
            assert post(client, '/api/auth/password', {'current_password': 'wrong', 'new_password': 'new-password'}).status_code == 400
            assert other.get('/api/auth/me').json()['id'] == account['id']
            assert client.post('/api/auth/password', json={'current_password': 'memberpass', 'new_password': 'new-password'}).status_code == 403
            assert post(client, '/api/auth/password', {'current_password': 'memberpass', 'new_password': 'new-password'}).status_code == 200
            assert client.get('/api/auth/me').status_code == 401
            assert other.get('/api/auth/me').status_code == 401
            assert login(other, '改密成员').status_code == 401
            assert login(other, '改密成员', 'new-password').json()['id'] == account['id']


def test_logout_and_administrator_revocation_during_redis_failure(tmp_path):
    admin, _ = make_client(tmp_path)
    with admin, closing(TestClient(admin.app)) as first, closing(TestClient(admin.app)) as second, socket() as unavailable:
        assert register(admin, '多设备成员').status_code == 201
        approve(admin)
        # Reserve a port without listening so the real Redis client encounters a connection failure.
        unavailable.bind(('127.0.0.1', 0))
        port = unavailable.getsockname()[1]
        runtime = admin.app.state.runtime
        runtime.redis = runtime.connect(f'redis://127.0.0.1:{port}/0')
        user_id = login(first, '多设备成员').json()['id']
        assert runtime.cooldown > 0
        assert login(second, '多设备成员').json()['id'] == user_id
        assert first.post('/api/auth/logout', headers={**HEADERS, 'X-Session-User': user_id}).status_code == 200
        assert first.get('/api/auth/me').status_code == 401
        assert second.get('/api/auth/me').json()['id'] == user_id
        access_url = f'/api/admin/users/{user_id}/access'
        assert post(second, access_url, {'action': 'revoke'}).status_code == 403
        assert post(admin, access_url, {'action': 'revoke'}).status_code == 200
        assert second.get('/api/auth/me').status_code == 401
        assert login(second, '多设备成员').status_code == 200
        assert post(admin, access_url, {'action': 'disable'}).status_code == 200
        assert second.get('/api/auth/me').status_code == 401
        assert login(second, '多设备成员').status_code == 403
        assert post(admin, access_url, {'action': 'enable'}).status_code == 200
        assert second.get('/api/auth/me').status_code == 401
        assert login(second, '多设备成员').json()['id'] == user_id
