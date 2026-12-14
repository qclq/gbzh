from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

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

        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(read, range(40)))

        cookie = client.cookies.get('shengying_member')
        stale = {**HEADERS, 'X-Session-User': first['id']}
        assert other.post('/api/community', json={'kind': 'message', 'zone': 'home', 'text': '旧标签页'},
                          headers=stale).status_code == 401
        assert client.post('/api/auth/logout', headers=HEADERS).status_code == 200
        assert client.get('/api/auth/me', headers={'Cookie': f'shengying_member={cookie}'}).status_code == 401
        assert other.get('/api/auth/me').json()['name'] == '乙'
        other.close()


def test_cohorts_and_scope_moderation(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        registration = {'name': '新人', 'year': 2026, 'password': 'memberpass'}
        config = client.get('/api/config').json()
        assert config['upload_limits'] == {'image': 1024 ** 3, 'audio': 1024 ** 3, 'video': 3 * 1024 ** 3}
        assert post(client, '/api/auth/register', {**registration, 'column': '英语沙龙'}).status_code == 422
        assert post(client, '/api/auth/register', {**registration, 'column': '新闻纵览'}).status_code == 201
        approve(client)
        account = login(client, '新人').json()
        assert account['columns'] == ['新闻纵览', '读书时间', '榜样力量', '中华文脉', '当代青年']
        payload = {'kind': 'message', 'zone': 'column', 'year': 2026, 'column': '新闻纵览', 'text': '栏目留言'}
        created = post(client, '/api/community', payload)
        assert created.status_code == 201
        entry_id = created.json()['id']
        assert client.get('/api/community', params={'zone': 'column', 'year': 2026, 'column': '榜样力量'}).json()['entries'] == []
        assert client.get('/api/community').json()['entries'] == []
        assert client.put(f'/api/admin/community/{entry_id}', json=payload, headers=HEADERS).status_code == 403
        assert admin_login(client).status_code == 200
        assert client.put(f'/api/admin/community/{entry_id}', json={**payload, 'featured': True}, headers=HEADERS).status_code == 200
        assert client.get('/api/community').json()['featured'][0]['text'] == '栏目留言'
        assert client.delete(f'/api/admin/community/{entry_id}', headers=HEADERS).status_code == 200
        assert client.get('/api/community').json()['featured'] == []
