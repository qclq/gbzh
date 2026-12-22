from urllib.parse import parse_qs, urlsplit

from sqlalchemy.orm import Session

from app import video_playback
from app.models import Media, VideoPlayback, now
from app.storage import S3Settings, Storage
from test_api import HEADERS, admin_login, make_client


def fake_package(source, playlist, segments):
    segments.write_bytes(source.read_bytes())
    return f'#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\n#EXT-X-BYTERANGE:4@0\n{segments.name}\n#EXT-X-ENDLIST\n'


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
    monkeypatch.setattr(video_playback, 'package_hls', fake_package)
    monkeypatch.setattr(storage, 'key_for', lambda key, kind: f'rainyun/{kind}/{key}')
    with client:
        path = add_video(client, storage, admin_login(client).json()['id'])
        engine, runtime = client.app.state.engine, client.app.state.runtime
        assert client.get('/api/media').json()[0]['playback'] is None
        assert client.get(path, params={'quality': '720p'}).status_code == 404
        assert client.get(path).content == b'original'

        assert video_playback.process_video(engine, storage, runtime)
        assert not video_playback.process_video(engine, storage, runtime)
        assert 'rainyun/video/playback/existing-video/v2/720p.mp4' in storage.objects
        assert 'rainyun/video/playback/existing-video/v2/360p.mp4' in storage.objects
        media = client.get('/api/media').json()[0]
        urls = media['playback']
        assert list(urls) == ['720p', '360p']
        for quality, url in urls.items():
            response = client.get(url, headers={'Range': 'bytes=1-2'})
            assert (response.status_code, response.content) == (206, quality[1:3].encode())
            assert response.headers['Content-Range'] == 'bytes 1-2/4'
            assert client.head(url).headers['Content-Length'] == '4'
        master_url = media['hls_url']
        base = master_url.rsplit('/', 1)[0]
        master = client.get(master_url)
        assert master.status_code == 200
        assert '#EXT-X-STREAM-INF:BANDWIDTH=8\n720p.m3u8' in master.text
        assert master.text.index('720p.m3u8') < master.text.index('360p.m3u8')
        mobile_master = client.get(master_url, params={'start': '360p'}).text
        assert mobile_master.index('360p.m3u8') < mobile_master.index('720p.m3u8')
        assert client.get(f'{base}/720p.m3u8').text.splitlines()[-2] == '720p.ts'
        segment = client.get(f'{base}/720p.ts', headers={'Range': 'bytes=1-2'})
        assert (segment.status_code, segment.content) == (206, b'20')

        signer = Storage('http://internal-s3:9000', 'local-fixture', 'local-secret', 'legacy-bucket',
            S3Settings('https://example.test', 'rainyun', 'cloud-fixture', 'cloud-secret',
                       {'image': 'image-bucket', 'video': 'video-bucket', 'audio': 'audio-bucket'}))
        monkeypatch.setattr(storage, 'preview_url', signer.preview_url)
        signed = client.get(f'{base}/720p.m3u8').text.splitlines()[-2]
        address = urlsplit(signed)
        assert (address.hostname, address.path) == (
            'example.test', '/video-bucket/rainyun/video/playback/existing-video/v2/hls/720p.ts')
        assert parse_qs(address.query)['X-Amz-Expires'] == ['7200']
        redirect = client.get(urls['720p'], follow_redirects=False)
        assert redirect.status_code == 307
        assert urlsplit(redirect.headers['location']).path.endswith('/720p.mp4')
        download = client.get(path, params={'download': True, 'quality': '360p'})
        assert download.content == b'original' and download.headers['Content-Disposition'].startswith('attachment;')
        assert client.delete('/api/admin/media/existing-video', headers=HEADERS).status_code == 200
        assert not storage.objects
        with Session(engine) as db:
            assert db.get(VideoPlayback, 'existing-video') is None
        client.cookies.clear()
        for route in (master_url, f'{base}/720p.m3u8', f'{base}/720p.ts'):
            assert client.get(route).status_code == 401


def test_failed_conversion_keeps_original_and_retries(tmp_path, monkeypatch):
    client, storage = make_client(tmp_path)
    put = storage.put

    def fail_second_variant(key, path, mime):
        if key.endswith('/360p.mp4'):
            raise OSError('temporary write failure')
        put(key, path, mime)

    monkeypatch.setattr(video_playback, 'encode_playback', lambda _, path, quality: path.write_text(quality))
    monkeypatch.setattr(video_playback, 'package_hls', fake_package)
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


def test_hls_backfill_retires_previous_versions_only_after_publishing(tmp_path, monkeypatch):
    client, storage = make_client(tmp_path)
    monkeypatch.setattr(video_playback, 'encode_playback', lambda _, path, quality: path.write_text(quality))
    monkeypatch.setattr(video_playback, 'package_hls', fake_package)
    with client:
        path = add_video(client, storage, admin_login(client).json()['id'])
        engine, runtime = client.app.state.engine, client.app.state.runtime
        old_hls = {}
        for quality in video_playback.PROFILES:
            key = video_playback.hls_key('existing-video', quality)
            storage.objects[key] = (b'legacy', 'video/mp2t')
            old_hls[quality] = {'key': key, 'size': 6, 'playlist': '#EXTINF:4,\n#EXT-X-BYTERANGE:6@0\n'}
        with Session(engine) as db:
            db.add(VideoPlayback(media_id='existing-video', size_720=6, size_360=6, hls=old_hls))
            db.commit()
        for quality in video_playback.PROFILES:
            storage.objects[video_playback.playback_key('existing-video', quality)] = (b'legacy', 'video/mp4')

        put = storage.put
        def fail_hls(key, path, mime):
            if mime == 'video/mp2t':
                raise OSError('temporary write failure')
            put(key, path, mime)

        monkeypatch.setattr(storage, 'put', fail_hls)
        assert video_playback.process_video(engine, storage, runtime)
        assert client.get(path, params={'quality': '720p'}).content == b'legacy'
        with Session(engine) as db:
            playback = db.get(VideoPlayback, 'existing-video')
            assert playback.encoding_version == 1 and playback.attempts == 1
            playback.retry_at = now()
            db.commit()

        monkeypatch.setattr(storage, 'put', put)
        assert video_playback.process_video(engine, storage, runtime)
        assert not video_playback.process_video(engine, storage, runtime)
        assert client.get(path, params={'quality': '720p'}).content == b'720p'
        assert storage.objects[old_hls['720p']['key']][0] == b'legacy'
        video_playback.clean_retired_playback(engine, storage)
        assert old_hls['720p']['key'] in storage.objects
        with Session(engine) as db:
            playback = db.get(VideoPlayback, 'existing-video')
            playback.retire_at = now()
            db.commit()
        video_playback.clean_retired_playback(engine, storage)
        assert len(storage.objects) == 5
        assert old_hls['720p']['key'] not in storage.objects


def test_playlist_bandwidth_uses_only_segments_in_the_peak_window():
    assert video_playback.playlist_bandwidth('''#EXTM3U
#EXT-X-TARGETDURATION:4
#EXTINF:4,
#EXT-X-BYTERANGE:500000@0
#EXTINF:4,
#EXT-X-BYTERANGE:800000@500000
#EXTINF:0.25,
#EXT-X-BYTERANGE:60000@1300000
''') == 1618824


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
