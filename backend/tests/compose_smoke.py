"""End-to-end checks against the isolated gbzh-refactor Compose project."""
import json
import os
import re
import statistics
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from threading import Event
from uuid import uuid4

import httpx
from PIL import Image

PROXY = 'http://127.0.0.1:18080'
API_A = 'http://127.0.0.1:18081'
API_B = 'http://127.0.0.1:18082'
REDIS = 'gbzh-refactor-redis-1'
POSTGRES = 'gbzh-refactor-postgres-1'
HEADERS = {'X-Requested-With': 'Shengying'}


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True).strip()


def request(client, method, path, status=200, **options):
    response = client.request(method, '/api' + path, **options)
    assert response.status_code == status, (path, response.status_code, response.text)
    return response


def prepare_users(proxy, a, b):
    suffix = uuid4().hex[:8]
    names = [f'并发验证甲-{suffix}', f'并发验证乙-{suffix}']
    for name in names:
        request(proxy, 'POST', '/auth/register', 201, json={
            'name': name, 'password': 'member-smoke', 'year': 2024, 'column': '读书时间',
        })
    request(proxy, 'POST', '/admin/login', json={
        'name': 'gbzh', 'password': os.environ['ADMIN_GBZH_PASSWORD'],
    })
    for row in request(proxy, 'GET', '/admin/users').json():
        if row['name'] in names:
            request(proxy, 'PATCH', f"/admin/users/{row['id']}", json={'status': 'pass'})
    for browser, name in zip((a, b), names):
        request(browser, 'POST', '/auth/login', json={'name': name, 'password': 'member-smoke'})
    return names


def stream_until(browser, ready, event_type, scope=None, subject=None):
    with browser.stream('GET', '/api/events', timeout=18) as response:
        assert response.status_code == 200
        for line in response.iter_lines():
            if not line.startswith('data: '):
                continue
            data = json.loads(line[6:])
            ready.set()
            if (data['type'] == event_type and (scope is None or scope == data.get('scope'))
                    and (subject is None or subject == data.get('subject'))):
                return data
    raise AssertionError(f'Event stream closed before {event_type}')


def upload(proxy, a, b, payload, label):
    intent = {'year': 2024, 'column': '读书时间', 'size': len(payload), 'title': label,
              'filename': label + '.png', 'sha256': sha256(payload).hexdigest()}
    result = request(a, 'POST', '/uploads', 201, json=intent).json()
    assert result['parts'] >= 2
    upload_id = result['id']
    url = f'/uploads/{upload_id}'
    step = result['chunk_size']
    for part in range(result['parts']):
        chunk = payload[part * step:(part + 1) * step]
        direct = a if part == 0 else proxy
        path = f'{url}/parts/{part}'
        files = {'file': ('chunk', chunk)}
        if part == 0:
            request(direct, 'PUT', path, 422, files=files,
                    headers={**HEADERS, 'X-Part-SHA256': '0' * 64})
        request(direct, 'PUT', path, files=files, headers={**HEADERS, 'X-Part-SHA256': sha256(chunk).hexdigest()})
        if part == 0:
            resumed = request(b, 'POST', '/uploads', 201, json=intent).json()
            assert resumed['id'] == upload_id and resumed['received'] == [0]
    request(b, 'POST', f'{url}/complete', 202)
    for _ in range(50):
        state = request(a, 'GET', url).json()
        assert state['status'] != 'failed', state
        if state['completed_media']:
            break
        time.sleep(0.3)
    assert state['completed_media'] == upload_id
    media = request(proxy, 'POST', f'{url}/complete').json()
    assert request(proxy, 'GET', f"/media/{media['id']}/file", 206,
                   headers={'Range': 'bytes=0-31'}).content == payload[:32]
    return media


def scans():
    command = "select seq_scan + idx_scan from pg_stat_user_tables where relname = 'community_entries'"
    return int(docker('exec', POSTGRES, 'sh', '-ec', f'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "{command}"'))


def redis_stats():
    raw = docker('exec', REDIS, 'sh', '-ec', 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli INFO stats')
    return [int(re.search(fr'^{field}:(\d+)', raw, re.M)[1]) for field in ('keyspace_hits', 'keyspace_misses')]


def benchmark(browsers, cache):
    initial = scans()
    redis_before = redis_stats() if cache else None

    def sample(index):
        browser = browsers[index % len(browsers)]
        start = time.perf_counter()
        response = browser.get('/api/community')
        return 1000 * (time.perf_counter() - start), response.status_code == 200

    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=24) as executor:
        samples = list(executor.map(sample, range(144)))
    elapsed = time.perf_counter() - start
    latencies = sorted(value for value, _ in samples)
    time.sleep(1.5)
    cache_delta = [actual - previous for actual, previous in zip(redis_stats(), redis_before)] if cache else None
    print(json.dumps({
        'redis': cache, 'requests': len(samples), 'concurrency': 24,
        'mean_ms': round(statistics.mean(latencies), 2), 'p95_ms': round(latencies[136], 2),
        'p99_ms': round(latencies[142], 2), 'rps': round(len(samples) / elapsed, 2),
        'success': sum(ok for _, ok in samples), 'community_table_scans': scans() - initial,
        'redis_keyspace_hit_miss_delta': cache_delta,
    }), flush=True)
    assert all(ok for _, ok in samples)


def main():
    with (httpx.Client(base_url=PROXY, headers=HEADERS, timeout=15, trust_env=False) as proxy,
          httpx.Client(base_url=API_A, headers=HEADERS, timeout=15, trust_env=False) as a,
          httpx.Client(base_url=API_B, headers=HEADERS, timeout=15, trust_env=False) as b):
        names = prepare_users(proxy, a, b)
        with ThreadPoolExecutor(max_workers=12) as executor:
            profiles = list(executor.map(lambda i: request(a if i % 2 == 0 else b, 'GET', '/auth/me').json()['name'],
                                         range(48)))
            assert all(name == names[i % 2] for i, name in enumerate(profiles))
            ready = Event()
            monitor = executor.submit(stream_until, b, ready, 'community', 'home')
            assert ready.wait(8)
            message = request(a, 'POST', '/community', 201,
                              json={'zone': 'home', 'kind': 'message', 'text': '跨实例验证'}).json()
            assert monitor.result(18)['subject'] == message['id']

        responses = [a.post('/api/community', json={'zone': 'home', 'kind': 'message', 'text': '限流验证'})
                     for _ in range(5)]
        assert responses[-1].status_code == 429, [response.status_code for response in responses]
        print('API A/B identities, Redis SSE relay and rate limit OK', flush=True)

        image = BytesIO()
        Image.frombytes('RGB', (1500, 1500), os.urandom(1500 * 1500 * 3)).save(image, 'PNG')
        payload = image.getvalue()
        a_cookie, b_cookie = a.cookies.get('shengying_member'), b.cookies.get('shengying_member')

        def transfer(label, token):
            headers = {**HEADERS, 'Cookie': 'shengying_member=' + token}
            with (httpx.Client(base_url=PROXY, headers=headers, timeout=15, trust_env=False) as gateway,
                  httpx.Client(base_url=API_A, headers=headers, timeout=15, trust_env=False) as direct_a,
                  httpx.Client(base_url=API_B, headers=headers, timeout=15, trust_env=False) as direct_b):
                return upload(gateway, direct_a, direct_b, payload, label)

        with ThreadPoolExecutor(max_workers=2) as executor:
            one = executor.submit(transfer, '验证影像甲', a_cookie)
            two = executor.submit(transfer, '验证影像乙', b_cookie)
            uploaded = [one.result(), two.result()]
        media_id = uploaded[0]['id']
        ready = Event()
        with ThreadPoolExecutor(max_workers=1) as executor:
            monitor = executor.submit(stream_until, b, ready, 'comments', None, media_id)
            assert ready.wait(8)
            parent = request(a, 'POST', f'/media/{media_id}/comments', 201, json={'text': '删除后保留回复'}).json()
            assert monitor.result(18)['subject'] == media_id
        reply = request(b, 'POST', f'/media/{media_id}/comments', 201,
                        json={'text': '子回复', 'parent': parent['id']}).json()
        request(a, 'DELETE', f"/comments/{parent['id']}")
        comments = request(b, 'GET', f'/media/{media_id}/comments').json()
        assert comments[0]['text'] == '该评论已删除' and comments[1]['id'] == reply['id']
        print(f'Two concurrent {len(payload):,}-byte uploads, cross-instance resume and comment events OK', flush=True)

        request(a, 'GET', '/community')
        benchmark((a, b), True)
        docker('stop', REDIS)
        try:
            payload = {'kind': 'message', 'zone': 'home', 'text': 'Redis 暂停后提交', 'featured': True}
            changed = request(proxy, 'PUT', f"/admin/community/{message['id']}", json=payload).json()
            assert any(row['id'] == changed['id'] for row in request(b, 'GET', '/community').json()['featured'])
            benchmark((a, b), False)
            assert request(a, 'GET', '/auth/me').json()['name'] == names[0]
        finally:
            docker('start', REDIS)
        time.sleep(3)
        assert any(row['text'] == 'Redis 暂停后提交' for row in request(a, 'GET', '/community').json()['featured'])
        print('Redis outage, DB fallback, and cache recovery OK', flush=True)


if __name__ == '__main__':
    main()
