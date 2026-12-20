from urllib.parse import parse_qs, urlsplit

from sqlalchemy.orm import Session

from app import video_playback
from app.models import Media, VideoPlayback, now
from app.storage import S3Settings, Storage
from test_api import HEADERS, admin_login, make_client


def add_video(client, storage, owner, key='media/original'):
    with Session(client.app.state.engine) as db:
        db.add(Media(id='existing-video', title='视频', filename='原片.mp4', object_key=key,
                     year=2024, column='总', owner=owner, type='video', mime='video/mp4', size=8))
        db.commit()
    storage.objects[key] = (b'original', 'video/mp4')
    return '/api/media/existing-video/file'


def test_backfill_publishes_both_qualities_and_retains_original(tmp_path, monkeypatch):
    client, storage = make_client(tmp_path)

    def encode(source, target, quality):
        assert source.read_bytes() == b'original'
        target.write_bytes(quality.encode())

    monkeypatch.setattr(video_playback, 'encode_playback', encode)
    monkeypatch.setattr(storage, 'key_for', lambda key, kind: f'rainyun/{kind}/{key}')
    with client:
        path = add_video(client, storage, admin_login(client).json()['id'])
        engine, runtime = client.app.state.engine, client.app.state.runtime
        assert client.get('/api/media').json()[0]['playback'] is None
        assert client.get(path, params={'quality': '720p'}).status_code == 404
        assert client.get(path).content == b'original'

        assert video_playback.process_video(engine, storage, runtime)
        assert not video_playback.process_video(engine, storage, runtime)
        assert 'rainyun/video/playback/existing-video/720p.mp4' in storage.objects
        assert 'rainyun/video/playback/existing-video/360p.mp4' in storage.objects
        urls = client.get('/api/media').json()[0]['playback']
        assert list(urls) == ['720p', '360p']
        for quality, url in urls.items():
            response = client.get(url, headers={'Range': 'bytes=1-2'})
            assert (response.status_code, response.content) == (206, quality[1:3].encode())
            assert response.headers['Content-Range'] == 'bytes 1-2/4'
            assert client.head(url).headers['Content-Length'] == '4'
        download = client.get(path, params={'download': True, 'quality': '360p'})
        assert download.content == b'original' and download.headers['Content-Disposition'].startswith('attachment;')
        assert client.delete('/api/admin/media/existing-video', headers=HEADERS).status_code == 200
        assert not storage.objects
        with Session(engine) as db:
            assert db.get(VideoPlayback, 'existing-video') is None


def test_failed_conversion_keeps_original_and_retries(tmp_path, monkeypatch):
    client, storage = make_client(tmp_path)
    put = storage.put

    def fail_second_variant(key, path, mime):
        if key.endswith('/360p.mp4'):
            raise OSError('temporary write failure')
        put(key, path, mime)

    monkeypatch.setattr(video_playback, 'encode_playback', lambda _, path, quality: path.write_text(quality))
    monkeypatch.setattr(storage, 'put', fail_second_variant)
    with client:
        path = add_video(client, storage, admin_login(client).json()['id'])
        engine, runtime = client.app.state.engine, client.app.state.runtime
        assert video_playback.process_video(engine, storage, runtime)
        assert not video_playback.process_video(engine, storage, runtime)
        assert client.get(path, params={'quality': '720p'}).status_code == 404
        assert client.get(path).content == b'original'
        with Session(engine) as db:
            playback = db.get(VideoPlayback, 'existing-video')
            assert playback.attempts == 1 and not playback.ready
            playback.retry_at = now()
            db.commit()
        monkeypatch.setattr(storage, 'put', put)
        assert video_playback.process_video(engine, storage, runtime)
        assert client.get(path, params={'quality': '720p'}).content == b'720p'


def test_cloud_download_redirect_is_signed_for_original_and_requires_login(tmp_path, monkeypatch):
    endpoint = 'https://cn-nb2.rains3.com'
    monkeypatch.setenv('MINIO_PUBLIC_ENDPOINT', endpoint)
    client, storage = make_client(tmp_path)
    signer = Storage('http://internal-s3:9000', 'fixture-access', 'fixture-secret', 'private-bucket',
                     public_endpoint=endpoint)
    monkeypatch.setattr(storage, 'download_url', signer.download_url, raising=False)
    with client:
        path = '/api/media/existing-video/file'
        assert client.get(path, params={'download': True}, follow_redirects=False).status_code == 401
        add_video(client, storage, admin_login(client).json()['id'])
        assert client.get(path).content == b'original'
        response = client.get(path, params={'download': True, 'quality': '360p'}, follow_redirects=False)
        assert response.status_code == 307 and response.headers['Cache-Control'] == 'private, no-store'
        address = urlsplit(response.headers['Location'])
        assert (address.scheme, address.hostname, address.path) == (
            'https', 'cn-nb2.rains3.com', '/private-bucket/media/original')
        fields = parse_qs(address.query)
        assert fields['X-Amz-Expires'] == ['900'] and fields['X-Amz-Signature']
        assert fields['response-content-disposition'][0].startswith('attachment;')
        assert fields['response-cache-control'] == ['private, no-store']


def test_rainyun_download_signs_the_recorded_bucket_and_preserves_minio_fallback(tmp_path, monkeypatch):
    endpoint = 'https://cn-nb2.rains3.com'
    client, storage = make_client(tmp_path)
    signer = Storage('http://internal-s3:9000', 'local-fixture', 'local-secret', 'legacy-bucket',
        S3Settings(endpoint, 'rainyun', 'cloud-fixture', 'cloud-secret',
                   {'image': 'image-bucket', 'video': 'video-bucket', 'audio': 'audio-bucket'}),
        public_endpoint=endpoint)
    monkeypatch.setattr(storage, 'download_url', signer.download_url)
    with client:
        owner = admin_login(client).json()['id']
        cloud_key = 'rainyun/video/media/original'
        path = add_video(client, storage, owner, cloud_key)
        response = client.get(path, params={'download': True, 'quality': '360p'}, follow_redirects=False)
        assert response.status_code == 307
        address = urlsplit(response.headers['Location'])
        assert (address.hostname, address.path) == ('cn-nb2.rains3.com', f'/video-bucket/{cloud_key}')
        credentials = parse_qs(address.query)['X-Amz-Credential'][0].split('/')
        assert credentials[0] == 'cloud-fixture' and credentials[2] == 'rainyun'
        for kind in ('image', 'audio'):
            signed = signer.download_url(f'rainyun/{kind}/media/fixture', 'attachment')
            assert urlsplit(signed).path == f'/{kind}-bucket/rainyun/{kind}/media/fixture'

        with Session(client.app.state.engine) as db:
            db.get(Media, 'existing-video').object_key = 'media/legacy'
            db.commit()
        storage.objects['media/legacy'] = (b'legacy!!', 'video/mp4')
        response = client.get(path, params={'download': True}, follow_redirects=False)
        assert (response.status_code, response.content) == (200, b'legacy!!')
