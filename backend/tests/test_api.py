import hashlib
import json
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.main import create_app, Settings
from app.models import Base, LoginSession, User, now
from app.security import password_hash, token_hash
from app.storage import S3Settings, Storage
from app.uploads import clear_unfinished_objects, store_completed


class FakeStorage:
    def __init__(self):
        self.objects = {}
        self.chat_objects = {}

    def put_chat_message(self, key, payload):
        self.chat_objects[key] = payload

    def recent_chat_keys(self, count):
        return sorted(self.chat_objects)[:count]

    def get_chat_message(self, key):
        return self.chat_objects[key]

    def delete_chat_message(self, key):
        self.chat_objects.pop(key, None)

    def initialize(self):
        pass

    def health(self):
        pass

    def key_for(self, key, kind):
        return key

    def download_url(self, key, disposition):
        return None

    def preview_url(self, key, *, image=False):
        return None

    def put(self, key, path, mime):
        self.objects[key] = (Path(path).read_bytes(), mime)

    def get(self, key, byte_range=None):
        data, mime = self.objects[key]
        headers = {}
        if byte_range:
            start, end = byte_range.removeprefix('bytes=').split('-')
            start = int(start or 0)
            end = int(end or len(data) - 1)
            if start >= len(data):
                raise ValueError('range')
            data = data[start:end + 1]
            headers['ContentRange'] = f'bytes {start}-{end}/{len(self.objects[key][0])}'
        return {'Body': BytesIO(data), 'ContentLength': len(data), **headers}

    def delete(self, key):
        self.objects.pop(key, None)


@pytest.mark.parametrize(('kind', 'mime', 'thumbnail'), [
    ('image', 'image/png', True),
    ('video', 'video/mp4', True),
    ('audio', 'audio/mpeg', False),
])
def test_rainyun_upload_routes_media_and_preserves_legacy_reads(tmp_path, monkeypatch, kind, mime, thumbnail):
    local, cloud = Mock(), Mock()
    monkeypatch.setattr('app.storage.s3_client', Mock(side_effect=[local, cloud]))
    buckets = {'image': 'image-bucket', 'video': 'video-bucket', 'audio': 'audio-bucket'}
    config = S3Settings('https://storage.example.test', 'rainyun', 'test-access', 'test-secret', buckets)
    storage = Storage('http://minio:9000', 'local-user', 'local-password', 'legacy-bucket', config)
    storage.initialize()
    assert [call.kwargs['Bucket'] for call in cloud.head_bucket.call_args_list] == list(buckets.values())
    cloud.create_bucket.assert_not_called()
    cloud.delete_bucket_policy.assert_not_called()

    content = b'media'
    upload = SimpleNamespace(id='upload-id', parts=1, size=len(content), completed_media=None,
        sha256=hashlib.sha256(content).hexdigest(), title='素材', filename='sample', year=2024, column='总', owner='owner')
    folder = tmp_path / upload.id
    folder.mkdir()
    (folder / '0').write_bytes(content)
    thumb = folder / 'merged.jpg' if thumbnail else None
    monkeypatch.setattr('app.uploads.inspect_media', lambda _: (kind, mime, thumb))
    original_key = f'rainyun/{kind}/media/{upload.id}'
    thumb_key = f'rainyun/image/thumbnails/{upload.id}.jpg'

    cloud.upload_file.side_effect = OSError('temporary connection failure')
    with pytest.raises(OSError):
        store_completed(Mock(), upload, folder, storage)
    clear_unfinished_objects(upload, tmp_path, storage)
    deleted = [(call.kwargs['Bucket'], call.kwargs['Key']) for call in cloud.delete_object.call_args_list]
    assert deleted == [(buckets[kind], original_key)] + ([(buckets['image'], thumb_key)] if thumbnail else [])

    cloud.upload_file.reset_mock()
    cloud.upload_file.side_effect = None
    media = store_completed(Mock(), upload, folder, storage)
    cloud.upload_file.assert_any_call(str(folder / 'merged'), buckets[kind], original_key, ExtraArgs={'ContentType': mime})
    assert media.object_key == original_key
    assert media.thumbnail_key == (thumb_key if thumbnail else None)
    if thumbnail:
        cloud.upload_file.assert_any_call(str(thumb), buckets['image'], thumb_key, ExtraArgs={'ContentType': 'image/jpeg'})
    storage.get(media.object_key, 'bytes=0-2')
    cloud.get_object.assert_called_once_with(Bucket=buckets[kind], Key=original_key, Range='bytes=0-2')
    storage.get('media/old-id')
    local.get_object.assert_called_once_with(Bucket='legacy-bucket', Key='media/old-id')


def make_client(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "test.db"}', connect_args={'check_same_thread': False})
    settings = Settings(database_url=f'sqlite:///{tmp_path / "test.db"}', upload_dir=tmp_path / 'uploads',
        admin_gbzh_password='secret-admin', admin_gbzs_password='secret-two', secure_cookies=False)
    storage = FakeStorage()
    return TestClient(create_app(settings, engine, storage)), storage


HEADERS = {'X-Requested-With': 'Shengying'}


def post(client, path, data):
    return client.post(path, json=data, headers=HEADERS)


def register(client, name):
    return post(client, '/api/auth/register', {'name': name, 'password': 'memberpass', 'year': 2024, 'column': '总'})


def login(client, name, password='memberpass'):
    return post(client, '/api/auth/login', {'name': name, 'password': password})


def admin_login(client, name='gbzh', password='secret-admin'):
    return post(client, '/api/admin/login', {'name': name, 'password': password})


def test_feedback_validates_and_sends_to_fixed_mailbox(tmp_path, monkeypatch):
    monkeypatch.setenv('FEEDBACK_SMTP_HOST', 'smtp.example.test')
    monkeypatch.setenv('FEEDBACK_SMTP_PORT', '465')
    monkeypatch.setenv('FEEDBACK_SMTP_USER', 'sender@example.test')
    monkeypatch.setenv('FEEDBACK_SMTP_PASSWORD', 'smtp-test-token')
    messages = []

    class FakeSMTP:
        def __init__(self, host, port, *, timeout, context):
            assert (host, port) == ('smtp.example.test', 465)

        def login(self, user, password):
            assert (user, password) == ('sender@example.test', 'smtp-test-token')

        def send_message(self, message):
            messages.append(message)

        def close(self):
            pass

    monkeypatch.setattr('app.main.smtplib.SMTP_SSL', FakeSMTP)
    client, _ = make_client(tmp_path)
    with client:
        assert client.post('/api/feedback', json={'text': '测试'}).status_code == 403
        assert post(client, '/api/feedback', {'text': '   '}).status_code == 422
        rejected = post(client, '/api/feedback', {'text': '测试', 'to': 'other@example.test'})
        assert rejected.status_code == 422
        assert 'other@example.test' not in rejected.text
        assert post(client, '/api/feedback', {'text': '测试', 'category': '无效分类'}).status_code == 422
        assert post(client, '/api/feedback', {'text': '测试', 'username': '冒用姓名'}).status_code == 422
        assert client.post('/api/feedback', json={'text': '会话已失效'},
                           headers={**HEADERS, 'X-Session-User': 'stale'}).status_code == 401
        assert post(client, '/api/feedback', {'text': '访客也可以反馈'}).status_code == 204

        assert register(client, '验收成员').status_code == 201
        assert admin_login(client).status_code == 200
        member_id = client.get('/api/admin/users').json()[0]['id']
        assert client.patch(f'/api/admin/users/{member_id}', json={'status': 'pass'}, headers=HEADERS).status_code == 200
        assert login(client, '验收成员').status_code == 200
        for category in ('Bug', '修改意见', '新增功能', '其他'):
            assert post(client, '/api/feedback', {'text': '  2025 级馆藏反馈\n第二行  ', 'category': category}).status_code == 204
        assert post(client, '/api/feedback', {'text': '重复发送'}).status_code == 429

    assert len(messages) == 5
    assert all(message['To'] == '1244859104@qq.com' for message in messages)
    assert messages[0]['Subject'] == '声影 · 内容反馈'
    assert messages[0].get_content() == '访客：访客也可以反馈\n'
    assert [message['Subject'] for message in messages[1:]] == [
        '声影 · 内容反馈 · Bug', '声影 · 内容反馈 · 修改意见', '声影 · 内容反馈 · 新增功能', '声影 · 内容反馈 · 其他',
    ]
    assert all(message.get_content() == '验收成员：2025 级馆藏反馈\n第二行\n' for message in messages[1:])


def test_feedback_reports_unavailable_mail_configuration(tmp_path, monkeypatch):
    monkeypatch.delenv('FEEDBACK_SMTP_HOST', raising=False)
    client, _ = make_client(tmp_path)
    with client:
        assert post(client, '/api/feedback', {'text': '测试'}).status_code == 503


def test_registration_audit_permissions_and_logout(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        assert client.get('/api/config').json()['columns'][0] == '总'
        assert register(client, '甲').status_code == 201
        assert register(client, '甲').status_code == 409
        assert login(client, '甲').status_code == 403
        assert client.get('/api/admin/users').status_code == 403
        assert post(client, '/api/admin/login', {'name': 'gbzh', 'password': 'wrong'}).status_code == 401
        assert admin_login(client).status_code == 200
        assert admin_login(client, '焘焘', 'secret-two').status_code == 200
        user = client.get('/api/admin/users').json()[0]
        assert user['status'] == 'pending'
        assert client.patch(f"/api/admin/users/{user['id']}", json={'status': 'pass'}, headers=HEADERS).status_code == 200
        assert client.patch(f"/api/admin/users/{user['id']}", json={'status': 'rejected'}, headers=HEADERS).status_code == 409
        assert login(client, '甲').status_code == 200
        assert client.get('/api/admin/users').status_code == 403
        assert client.post('/api/auth/logout', headers=HEADERS).status_code == 200
        assert client.get('/api/auth/me').status_code == 401


@pytest.mark.parametrize(('filename', 'format_name', 'mime'), [
    ('phone.HEIC', 'HEIF', 'image/heic'),
    ('photo.avif', 'AVIF', 'image/avif'),
    ('scan.tiff', 'TIFF', 'image/tiff'),
    ('photo.bmp', 'BMP', 'image/bmp'),
])
def test_new_photo_formats_keep_original_and_publish_webp_preview(tmp_path, monkeypatch, filename, format_name, mime):
    client, _ = make_client(tmp_path)
    raw = BytesIO()
    Image.new('RGB', (20, 12), 'green').save(raw, format=format_name)
    payload = raw.getvalue()
    if format_name in ('HEIF', 'AVIF'):
        monkeypatch.setattr('app.storage.magic.from_file', lambda *args, **kwargs: 'application/octet-stream')
    with client:
        assert admin_login(client).status_code == 200
        extensions = client.get('/api/config').json()['upload_extensions']
        assert extensions[Path(filename).suffix.lower()] == 'image'
        assert extensions['.jpeg'] == 'image' and extensions['.wav'] == 'audio'
        intent = {'filename': filename, 'title': '照片', 'year': 2024, 'column': '总',
                  'size': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
        upload_id = post(client, '/api/uploads', intent).json()['id']
        assert client.put(f'/api/uploads/{upload_id}/parts/0', files={'file': ('chunk', payload)},
                          headers=HEADERS).status_code == 200
        media = client.post(f'/api/uploads/{upload_id}/complete', headers=HEADERS).json()
        assert (media['type'], media['mime']) == ('image', mime)
        assert client.get(media['download_url']).content == payload
        preview = client.get(media['url'])
        assert preview.headers['content-type'] == 'image/webp'
        with Image.open(BytesIO(preview.content)) as image:
            assert image.format == 'WEBP' and image.size == (20, 12)


def test_upload_resume_media_comments_and_ownership(tmp_path):
    client, storage = make_client(tmp_path)
    image = Image.new('RGB', (20, 20), 'green')
    raw = BytesIO(); image.save(raw, format='PNG'); payload = raw.getvalue()
    with client:
        assert register(client, '甲').status_code == 201
        assert register(client, '乙').status_code == 201
        assert admin_login(client).status_code == 200
        for user in client.get('/api/admin/users').json():
            assert client.patch(f"/api/admin/users/{user['id']}", json={'status': 'pass'}, headers=HEADERS).status_code == 200
        assert login(client, '甲').status_code == 200
        intent = {'filename': 'photo.png', 'title': '照片', 'year': 2024, 'column': '总',
            'size': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
        begin = post(client, '/api/uploads', intent)
        assert begin.status_code == 201
        upload_id = begin.json()['id']
        assert post(client, '/api/uploads', intent).json()['id'] == upload_id
        assert client.put(f'/api/uploads/{upload_id}/parts/0', files={'file': ('chunk', payload)}, headers=HEADERS).status_code == 200
        assert client.get(f'/api/uploads/{upload_id}').json()['received'] == [0]
        done = client.post(f'/api/uploads/{upload_id}/complete', headers=HEADERS)
        assert done.status_code == 200, done.text
        media = done.json()
        assert media['type'] == 'image' and media['url']
        assert client.post(f'/api/uploads/{upload_id}/complete', headers=HEADERS).status_code == 200
        assert len(client.get('/api/media?year=2024&column=总').json()) == 1
        assert client.get(media['file_url']).content == payload
        assert client.get(media['file_url'], headers={'Range': 'bytes=0-9'}).status_code == 206
        assert client.get(media['url']).status_code == 200
        assert client.get(media['file_url'] + '?download=true').headers['content-disposition'].startswith('attachment;')
        parent = post(client, f"/api/media/{media['id']}/comments", {'text': '第一条'}).json()['id']
        reply = post(client, f"/api/media/{media['id']}/comments", {'text': '回复', 'parent': parent}).json()['id']
        assert len(client.get(f"/api/media/{media['id']}/comments").json()) == 2
        assert login(client, '乙').status_code == 200
        assert client.delete(f'/api/comments/{parent}', headers=HEADERS).status_code == 403
        assert client.delete(f"/api/media/{media['id']}", headers=HEADERS).status_code == 403
        assert client.delete(f'/api/comments/{reply}', headers=HEADERS).status_code == 403
        assert login(client, '甲').status_code == 200
        assert client.delete(f'/api/comments/{parent}', headers=HEADERS).status_code == 200
        comments = client.get(f"/api/media/{media['id']}/comments").json()
        deleted = next(row for row in comments if row['id'] == parent)
        assert deleted['text'] == '该评论已删除' and deleted['name'] == '' and deleted['user'] is None
        assert next(row for row in comments if row['id'] == reply)['parent'] == parent
        assert post(client, f"/api/media/{media['id']}/comments", {'text': '继续回复', 'parent': parent}).status_code == 201

        assert admin_login(client).status_code == 200
        assert client.delete(f"/api/admin/media/{media['id']}", headers=HEADERS).status_code == 200
        assert not storage.objects


def test_home_covers_upload_select_reorder_and_survive_app_restart(tmp_path):
    client, storage = make_client(tmp_path)
    raw = BytesIO()
    Image.new('RGB', (20, 20), 'green').save(raw, format='PNG')
    payload = raw.getvalue()

    def save(version, covers, files=None):
        return client.put('/api/admin/home-covers', headers=HEADERS,
                          data={'manifest': json.dumps({'version': version, 'covers': covers})}, files=files)

    with client:
        assert client.get('/api/home-covers').status_code == 401
        assert register(client, '封面照片作者').status_code == 201
        assert admin_login(client).status_code == 200
        author = client.get('/api/admin/users').json()[0]
        assert client.patch(f"/api/admin/users/{author['id']}", json={'status': 'pass'}, headers=HEADERS).status_code == 200
        assert login(client, '封面照片作者').status_code == 200
        assert save(0, []).status_code == 403

        intent = {'filename': 'member.png', 'title': '成员照片', 'year': 2024, 'column': '总',
                  'size': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
        upload = post(client, '/api/uploads', intent).json()['id']
        assert client.put(f'/api/uploads/{upload}/parts/0', files={'file': ('chunk', payload)}, headers=HEADERS).status_code == 200
        media = client.post(f'/api/uploads/{upload}/complete', headers=HEADERS).json()

        assert admin_login(client).status_code == 200
        assert client.get('/api/admin/media?kind=image&search=成员照片').json()[0]['id'] == media['id']
        local = ('files', ('管理员封面.png', payload, 'image/png'))
        invalid = ('files', ('损坏.png', b'bad image', 'image/png'))
        sources = [{'type': 'upload', 'index': 0}, {'type': 'media', 'id': media['id']}]
        empty = {'version': 0, 'covers': []}
        assert save(0, [sources[0], {'type': 'upload', 'index': 1}], [local, invalid]).status_code == 415
        assert client.get('/api/home-covers').json() == empty
        assert not any(key.startswith('home-covers/') for key in storage.objects)

        result = save(0, sources, [local])
        assert result.status_code == 200, result.text
        first, second = result.json()['covers']
        assert [first['title'], second['title']] == ['管理员封面', '成员照片']
        assert save(0, []).status_code == 409
        assert client.delete(f"/api/admin/media/{media['id']}", headers=HEADERS).status_code == 200
        assert login(client, '封面照片作者').status_code == 200
        for cover, mime in ((first, 'image/jpeg'), (second, 'image/webp')):
            response = client.get(cover['url'])
            assert response.status_code == 200 and response.headers['content-type'] == mime
            assert Image.open(BytesIO(response.content)).size == (20, 20)
        assert admin_login(client).status_code == 200
        ordered = [{'type': 'cover', 'id': cover['id']} for cover in (second, first)]
        assert save(1, ordered).json() == {'version': 2, 'covers': [second, first]}

    with client:
        assert client.get('/api/home-covers').json() == {'version': 2, 'covers': [second, first]}
        assert client.get(second['url']).status_code == 200
        assert save(2, []).json() == {'version': 3, 'covers': []}
        assert client.get(second['url']).status_code == 404
        assert not storage.objects


def test_rejected_user_cannot_reenter_and_csrf(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        assert client.post('/api/auth/register', json={'name': '甲', 'password': 'memberpass', 'year': 2024, 'column': '总'}).status_code == 403
        register(client, '甲')
        admin_login(client)
        user = client.get('/api/admin/users').json()[0]
        client.patch(f"/api/admin/users/{user['id']}", json={'status': 'rejected'}, headers=HEADERS)
        assert login(client, '甲').status_code == 403
        assert client.get('/api/media').status_code == 200  # admin session remains valid


def test_upload_integrity_and_invalid_media(tmp_path):
    client, storage = make_client(tmp_path)
    with client:
        register(client, '甲')
        admin_login(client)
        user = client.get('/api/admin/users').json()[0]
        client.patch(f"/api/admin/users/{user['id']}", json={'status': 'pass'}, headers=HEADERS)
        login(client, '甲')
        payload = b'<script>alert(1)</script>'
        intent = {'filename': 'photo.png', 'title': '伪造图片', 'year': 2024,
                  'column': '总', 'size': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
        upload_id = post(client, '/api/uploads', intent).json()['id']
        assert client.put(f'/api/uploads/{upload_id}/parts/0', files={'file': ('chunk', payload)}, headers=HEADERS).status_code == 200
        assert client.post(f'/api/uploads/{upload_id}/complete', headers=HEADERS).status_code == 415
        assert not storage.objects
        assert client.get('/api/media').json() == []


@pytest.mark.parametrize('previous_login', ['郭铖焘_管', 'gbzs'])
def test_renamed_admin_preserves_identity_and_revokes_sessions(tmp_path, previous_login):
    engine = create_engine(f'sqlite:///{tmp_path / "migration.db"}', connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(User(login='gbzh123', name='旧管理员', year=2024, column='总', role='admin',
                    status='pass', password_hash=password_hash('legacy-test-password')))
        db.add(User(id='renamed-admin', login=previous_login, name=previous_login, year=2024, column='总', role='admin',
                    status='pass', password_hash=password_hash('legacy-test-password')))
        db.flush()
        db.add(LoginSession(token_hash=token_hash('legacy-admin-token'), user_id='renamed-admin', scope='admin',
                            expires_at=now() + timedelta(hours=1)))
        db.commit()
    settings = Settings(database_url=f'sqlite:///{tmp_path / "migration.db"}', upload_dir=tmp_path / 'uploads',
                        admin_gbzh_password='secret-admin', admin_gbzs_password='secret-two')
    with TestClient(create_app(settings, engine, FakeStorage())) as client:
        assert admin_login(client).status_code == 200
        assert client.get('/api/auth/me', headers={'Cookie': 'shengying_admin=legacy-admin-token'}).status_code == 401
        assert admin_login(client, previous_login, 'legacy-test-password').status_code == 401
        assert admin_login(client, '焘焘', 'legacy-test-password').status_code == 401
        renamed = admin_login(client, '焘焘', 'secret-two').json()
        assert (renamed['id'], renamed['name']) == ('renamed-admin', '焘焘')
        assert admin_login(client, 'gbzh123', 'legacy-test-password').status_code == 403
    with Session(engine) as db:
        active = db.scalars(select(User).where(User.role == 'admin', User.status == 'pass')).all()
        assert {u.login for u in active} == {'gbzh', '焘焘'}
