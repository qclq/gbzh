"""Bounded Redis operations, with per-process fallbacks and a single SSE relay."""
import asyncio
import json
import logging
import os
import random
import socket
import time
from collections import OrderedDict
from hashlib import sha256
from threading import Event, Lock, Thread
from urllib.parse import urlsplit

from fastapi import HTTPException
from redis import Redis, asyncio as async_redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from .models import uid

log = logging.getLogger(__name__)

TOKEN_BUCKET = """
local state = redis.call('HMGET', KEYS[1], 'tokens', 'time')
local now = redis.call('TIME')
local t = tonumber(now[1]) + tonumber(now[2])/1000000
local cap, window = tonumber(ARGV[1]), tonumber(ARGV[2])
local tokens = math.min(cap, (tonumber(state[1]) or cap) + math.max(0, t - (tonumber(state[2]) or t))*cap/window)
local allowed = 0
if tokens >= 1 then tokens = tokens - 1; allowed = 1 end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'time', t)
redis.call('EXPIRE', KEYS[1], window)
return allowed
"""


class Runtime:
    def __init__(self, url='', password=None, prefix=None):
        self.prefix = prefix or os.getenv('REDIS_PREFIX', 'shengying:v1')
        self.channel = self.key('events')
        self.options = {'password': password, 'decode_responses': True, 'max_connections': 24,
                        'socket_connect_timeout': 0.3, 'socket_timeout': 0.3}
        self.redis = None
        self.stop_resolver = Event()
        self.url = url
        self.loop = None
        self.subscribers = set()
        self.chat_subscribers = set()
        self.connected = False
        self.cooldown = 0
        self.local_buckets = OrderedDict()
        self.bucket_lock = Lock()
        self.rebuild_locks = [Lock() for _ in range(32)]

    def start(self):
        address = urlsplit(self.url)
        if address.scheme != 'redis' or not address.hostname:
            if self.url:
                self.redis = self.connect(self.url)
            return

        def refresh_endpoint():
            current = None
            while not self.stop_resolver.is_set():
                try:
                    # Resolve away from request threads, including when Docker removes the
                    # redis DNS record during restart. Preserve the last working address.
                    found = socket.getaddrinfo(address.hostname, address.port or 6379, type=socket.SOCK_STREAM)
                    host, port = found[0][4][:2]
                    endpoint = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
                    credentials, separator, _ = address.netloc.rpartition('@')
                    if separator:
                        endpoint = f'{credentials}@{endpoint}'
                    if endpoint != current and not self.stop_resolver.is_set():
                        previous = self.redis
                        self.redis = self.connect(address._replace(netloc=endpoint).geturl())
                        current = endpoint
                        self.cooldown = 0
                        if previous:
                            previous.connection_pool.disconnect(inuse_connections=False)
                except OSError:
                    pass
                finally:
                    ready.set()
                self.stop_resolver.wait(3)

        ready = Event()
        Thread(target=refresh_endpoint, name='redis-address', daemon=True).start()
        ready.wait(0.12)

    def connect(self, url):
        return Redis.from_url(url, **self.options, retry=Retry(NoBackoff(), 0))

    def close(self):
        self.stop_resolver.set()
        if self.redis:
            self.redis.close()

    def key(self, *parts):
        return ':'.join((self.prefix, *map(str, parts)))

    def call(self, command, *args, **options):
        connection = self.redis
        if connection is None or time.monotonic() < self.cooldown:
            return None
        try:
            return getattr(connection, command)(*args, **options)
        except RedisError as exc:
            self.cooldown = time.monotonic() + 2
            log.warning('Redis %s unavailable, degrading for two seconds: %s', command, type(exc).__name__)
            return None

    def allow(self, lane, identity, capacity, window=60):
        identity = sha256(identity.encode()).hexdigest()[:32]
        key = self.key('rate', lane, identity)
        allowed = self.call('eval', TOKEN_BUCKET, 1, key, capacity, window)
        if allowed is None:
            stamp = time.monotonic()
            with self.bucket_lock:
                tokens, previous = self.local_buckets.pop(key, (capacity, stamp))
                tokens = min(capacity, tokens + (stamp - previous) * capacity / window)
                allowed = tokens >= 1
                self.local_buckets[key] = (tokens - int(allowed), stamp)
                if len(self.local_buckets) > 8192:
                    self.local_buckets.popitem(last=False)
        if not allowed:
            raise HTTPException(429, '请求过于频繁，请稍后重试',
                                headers={'Retry-After': str(max(1, window // capacity))})

    def cache(self, scope, version, load):
        if self.redis is None or time.monotonic() < self.cooldown:
            return load()
        key = self.key('content', scope, version)
        value = self.call('get', key)
        if value is not None:
            return json.loads(value)
        # DB revisions make old keys unreachable after a successful write, even
        # when Redis is down. Striped locks and short cross-instance leases bound rebuilds.
        with self.rebuild_locks[hash(key) % len(self.rebuild_locks)]:
            value = self.call('get', key)
            if value is not None:
                return json.loads(value)
            lease = key + ':build'
            if self.call('set', lease, '1', ex=2, nx=True):
                value = load()
                self.call('set', key, json.dumps(value, ensure_ascii=False), ex=random.randint(25, 45))
                return value
            if time.monotonic() >= self.cooldown:
                for _ in range(3):
                    time.sleep(0.02)
                    value = self.call('get', key)
                    if value is not None:
                        return json.loads(value)
            return load()

    def broadcast(self, payload):
        subscribers = self.chat_subscribers if payload['type'] in ('chat', 'chat-delete') else self.subscribers
        if payload['type'] == 'resync':
            subscribers = self.subscribers | self.chat_subscribers
        for queue in subscribers:
            if queue.full():
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait({'type': 'resync'})
            else:
                queue.put_nowait(payload)

    def emit(self, event_type, subject, *, owner=None, scope=None, featured=False, kinds=()):
        event = {'id': uid(), 'type': event_type, 'subject': subject, 'owner': owner, 'scope': scope}
        if featured:
            event['featured'] = True
        if kinds:
            event['kinds'] = kinds
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self.broadcast, event)
        self.call('publish', self.channel, json.dumps(event))

    async def relay(self):
        if not self.url:
            return
        options = {**self.options, 'socket_timeout': 2, 'health_check_interval': 6}
        async with async_redis.Redis.from_url(self.url, **options) as client:
            while True:
                try:
                    async with client.pubsub() as pubsub:
                        await pubsub.subscribe(self.channel)
                        # The subscription acknowledgement precedes any business messages.
                        while True:
                            message = await pubsub.get_message(timeout=1)
                            if not message:
                                continue
                            if message['type'] == 'subscribe':
                                self.connected = True
                                self.broadcast({'type': 'resync'})
                            elif message['type'] == 'message':
                                self.broadcast(json.loads(message['data']))
                except (RedisError, ValueError):
                    if self.connected:
                        log.warning('Redis event relay disconnected')
                    self.connected = False
                    await asyncio.sleep(1)
