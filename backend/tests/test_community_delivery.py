from itertools import pairwise

from redis.exceptions import ConnectionError
from sqlalchemy.orm import Session

from app.runtime import Runtime
from app.models import CommunityEntry, Media, now
from test_api import HEADERS, admin_login, login, make_client, post, register


def test_scope_cursor_and_delta(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        owner = admin_login(client).json()['id']
        engine = client.app.state.engine
        stamp = now()
        with Session(engine) as db:
            db.add_all(CommunityEntry(id=f'{i:036}', kind='message', scope='home', zone='home',
                                     user_id=owner, author='测试', text='留言', created_at=stamp,
                                     rank=i // 40) for i in range(93))
            db.commit()
        first = client.get('/api/community').json()
        second = client.get('/api/community', params={'cursor': first['next_cursor']}).json()
        third = client.get('/api/community', params={'cursor': second['next_cursor']}).json()
        rows = first['entries'] + second['entries'] + third['entries']
        assert len({row['id'] for row in rows}) == 93
        assert all(a['rank'] < b['rank'] or (a['rank'] == b['rank'] and a['id'] > b['id']) for a, b in pairwise(rows))
        assert third['next_cursor'] is None
        row = post(client, '/api/community', {'kind': 'message', 'zone': 'home', 'text': '新留言'}).json()
        def delta():
            return client.get('/api/community/changes', params={'id': row['id']}).json()['entries']
        assert delta() == [row]
        assert client.delete(f"/api/admin/community/{row['id']}", headers=HEADERS).status_code == 200
        assert delta() == []


def test_scoped_media_danmaku_and_ranges(tmp_path):
    client, storage = make_client(tmp_path)
    with client:
        owner = admin_login(client).json()['id']
        with Session(client.app.state.engine) as db:
            for i in range(2):
                db.add(Media(id=str(i), title='视频', filename='clip.mp4', object_key=f'clip-{i}',
                             year=2024, column='总', owner=owner, type='video', mime='video/mp4', size=10))
                storage.objects[f'clip-{i}'] = (b'0123456789', 'video/mp4')
            db.commit()
        data = {'zone': 'media', 'media_id': '0', 'kind': 'danmaku', 'text': '这个瞬间'}
        created = post(client, '/api/community', data)
        assert created.status_code == 201
        assert client.get('/api/community', params={'zone': 'media', 'media_id': '0'}).json()['entries'] == [created.json()]
        assert client.get('/api/community', params={'zone': 'media', 'media_id': '1'}).json()['entries'] == []
        assert post(client, '/api/community', {**data, 'kind': 'message'}).status_code == 422
        assert post(client, '/api/community', {**data, 'text': '长' * 101}).status_code == 422
        path = '/api/media/0/file'
        for header, body, content_range in [('bytes=-3', b'789', 'bytes 7-9/10'),
                                            ('bytes=7-99', b'789', 'bytes 7-9/10')]:
            response = client.get(path, headers={'Range': header})
            assert (response.status_code, response.content, response.headers['Content-Range']) == (206, body, content_range)
        assert client.get(path, headers={'Range': 'bytes=10-'}).headers['Content-Range'] == 'bytes */10'
        assert client.head(path).headers['Content-Length'] == '10'
        assert client.head(path, headers={'Range': 'bytes=10-'}).status_code == 200
        assert client.get(path, headers={'Range': 'bytes=7-', 'If-Range': '"stale"'}).content == b'0123456789'
        assert client.delete('/api/admin/media/0', headers=HEADERS).status_code == 200
        assert client.get('/api/community', params={'zone': 'media', 'media_id': '0'}).status_code == 404
        with Session(client.app.state.engine) as db:
            assert db.get(CommunityEntry, created.json()['id']) is None


def test_member_and_admin_can_only_delete_permitted_danmaku_and_comments(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        assert client.get('/api/community/danmaku').status_code == 401
        assert register(client, '甲').status_code == 201
        assert register(client, '乙').status_code == 201
        admin = admin_login(client).json()
        for member in client.get('/api/admin/users').json():
            assert client.patch(f"/api/admin/users/{member['id']}", json={'status': 'pass'}, headers=HEADERS).status_code == 200
        with Session(client.app.state.engine) as db:
            db.add(Media(id='clip', title='视频', filename='clip.mp4', object_key='clip',
                         year=2024, column='总', owner=admin['id'], type='video', mime='video/mp4', size=10))
            db.commit()

        scope = {'zone': 'media', 'media_id': 'clip'}
        management = '/api/community/danmaku'
        comments = '/api/media/clip/comments'

        assert login(client, '甲').status_code == 200
        first = post(client, '/api/community', {**scope, 'kind': 'danmaku', 'text': '甲的弹幕'}).json()
        other_kind = post(client, '/api/community', {'zone': 'home', 'kind': 'message', 'text': '甲的留言'}).json()
        parent = post(client, comments, {'text': '甲的评论'}).json()['id']
        assert client.get(management, params=scope).json()['entries'] == [first]
        assert client.delete(f"{management}/{other_kind['id']}", headers=HEADERS).status_code == 404

        assert login(client, '乙').status_code == 200
        second = post(client, '/api/community', {**scope, 'kind': 'danmaku', 'text': '乙的弹幕'}).json()
        reply = post(client, comments, {'text': '乙的回复', 'parent': parent}).json()['id']
        assert client.get(management, params=scope).json()['entries'] == [second]
        assert client.delete(f"{management}/{first['id']}", headers=HEADERS).status_code == 403
        assert client.delete(f'/api/comments/{parent}', headers=HEADERS).status_code == 403
        assert client.delete(f"{management}/{second['id']}", headers=HEADERS).status_code == 200
        assert client.get('/api/community/changes', params={**scope, 'id': second['id']}).json()['entries'] == []
        own_comment = post(client, comments, {'text': '乙自行删除的评论'}).json()['id']
        assert client.delete(f'/api/comments/{own_comment}', headers=HEADERS).status_code == 200

        client.cookies.clear()
        assert admin_login(client).status_code == 200
        assert client.get(management, params=scope).json()['entries'] == [first]
        assert client.delete(f"{management}/{first['id']}", headers=HEADERS).status_code == 200
        assert client.get('/api/community', params={**scope, 'view': 'danmaku'}).json()['entries'] == []
        assert client.delete(f'/api/comments/{parent}', headers=HEADERS).status_code == 200
        thread = {entry['id']: entry for entry in client.get(comments).json()}
        assert thread[parent]['deleted'] and thread[parent]['name'] == ''
        assert thread[reply]['parent'] == parent and not thread[reply]['deleted']
        assert client.delete(f'/api/comments/{reply}', headers=HEADERS).status_code == 200
        assert all(entry['deleted'] for entry in client.get(comments).json())


def test_media_danmaku_playback_times_and_history(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        owner = admin_login(client).json()['id']
        with Session(client.app.state.engine) as db:
            for kind in ('image', 'video', 'audio'):
                db.add(Media(id=kind, title=kind, filename=kind, object_key=kind,
                             year=2024, column='总', owner=owner, type=kind, mime='application/octet-stream', size=10))
            stamp = now()
            db.add_all(CommunityEntry(id=f'history-{index:02}', kind='danmaku', scope='media:video',
                                     zone='media', user_id=owner, author='测试', text='早期弹幕', created_at=stamp,
                                     playback_ms=index * 1000) for index in range(45))
            db.commit()

        data = {'zone': 'media', 'media_id': 'video', 'kind': 'danmaku', 'text': '新弹幕', 'playback_ms': 125432}
        video = post(client, '/api/community', data)
        assert video.status_code == 201 and video.json()['playback_ms'] == 125432
        audio = post(client, '/api/community', {**data, 'media_id': 'audio', 'playback_ms': 0})
        assert audio.status_code == 201 and audio.json()['playback_ms'] == 0
        assert post(client, '/api/community', {**data, 'media_id': 'image'}).status_code == 422
        assert post(client, '/api/community', {**data, 'playback_ms': -1}).status_code == 422
        assert post(client, '/api/community', {**data, 'zone': 'home', 'media_id': None}).status_code == 422

        scope = {'zone': 'media', 'media_id': 'video', 'view': 'danmaku'}
        first = client.get('/api/community', params=scope).json()
        second = client.get('/api/community', params={**scope, 'cursor': first['next_cursor']}).json()
        entries = first['entries'] + second['entries']
        assert len({item['id'] for item in entries}) == 46
        assert {item['playback_ms'] for item in entries} == {index * 1000 for index in range(45)} | {125432}
        assert second['next_cursor'] is None


def test_wall_cache_revision_after_redis_outage(tmp_path):
    class Cache:
        unavailable = False

        def __init__(self):
            self.values = {}
            self.events = []

        def get(self, key):
            if self.unavailable:
                raise ConnectionError
            return self.values.get(key)

        def set(self, key, value, **options):
            if not options.get('nx') or key not in self.values:
                self.values[key] = value
                return True
            return None

        def eval(self, *args):
            return 1

        def publish(self, channel, event):
            if self.unavailable:
                raise ConnectionError
            self.events.append(event)

        def close(self):
            pass

    client, _ = make_client(tmp_path)
    with client:
        assert admin_login(client).status_code == 200
        cache = Cache()
        runtime = client.app.state.runtime
        runtime.redis = cache
        other_runtime = Runtime(prefix=runtime.prefix)
        other_runtime.redis = cache
        assert client.get('/api/community?view=wall').json()['entries'] == []
        first_keys = set(cache.values)
        row = post(client, '/api/admin/community', {
            'kind': 'message', 'zone': 'selection', 'year': 2024, 'text': '年级精选', 'featured': True,
        }).json()
        assert cache.events and client.get('/api/community?view=wall').json()['featured'] == [row]
        assert first_keys < set(cache.values)
        assert client.get('/api/community?zone=selection&year=2024&view=wall').json()['entries'] == [row]
        assert client.get('/api/community?zone=selection&year=2025&view=wall').json()['entries'] == []
        cache.unavailable = True
        assert client.delete(f"/api/admin/community/{row['id']}", headers=HEADERS).status_code == 200
        assert client.get('/api/community?view=wall').json()['featured'] == []
        cache.unavailable = False
        runtime.redis, runtime.cooldown = other_runtime.redis, other_runtime.cooldown
        assert client.get('/api/community?view=wall').json()['featured'] == []
        assert client.get('/api/community?zone=selection&year=2024&view=wall').json()['entries'] == []
