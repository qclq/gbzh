import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Annotated

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends, HTTPException, Path, Response, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .models import uid

log = logging.getLogger(__name__)
HISTORY_SIZE = 50
HEARTBEAT_SECONDS = 15
OBJECT_NAME_PATTERN = r'^[0-9]{16}-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.json$'


def install_chat(app, engine, storage, runtime, current_user, admin_user, client_ip, allowed_origins):
    def message_cache(key):
        return runtime.key('chat', key)

    def history():
        keys = storage.recent_chat_keys(HISTORY_SIZE)
        cached = runtime.call('mget', [message_cache(key) for key in keys]) if keys else []
        messages = []
        for key, payload in zip(keys, cached or [None] * len(keys)):
            if payload is None:
                try:
                    payload = storage.get_chat_message(key)
                except ClientError as exc:
                    # A moderator may delete this object while history is loading.
                    if exc.response['Error']['Code'] in ('404', 'NoSuchKey', 'NotFound'):
                        continue
                    raise
                runtime.call('set', message_cache(key), payload, ex=600)
            messages.append({**json.loads(payload), 'object_name': key.removeprefix('messages/')})
        return list(reversed(messages))

    def save_message(author, text):
        stamp = datetime.now(timezone.utc)
        message = {'id': uid(), 'user_id': author.id, 'name': author.name,
                   'text': text, 'created_at': stamp.isoformat()}
        # S3 lists keys in lexical order. The inverted timestamp puts the latest
        # objects first without a shared file or a Redis-dependent history index.
        reverse_time = 9999999999999999 - time.time_ns() // 1000
        object_name = f"{reverse_time:016d}-{message['id']}.json"
        key = f'messages/{object_name}'
        payload = json.dumps(message, ensure_ascii=False)
        storage.put_chat_message(key, payload)
        runtime.call('set', message_cache(key), payload, ex=600)
        runtime.emit('chat', {**message, 'object_name': object_name})

    @app.delete('/api/admin/chat/messages/{object_name}', status_code=204)
    def delete_message(object_name: Annotated[str, Path(pattern=OBJECT_NAME_PATTERN)],
                       admin=Depends(admin_user)):
        runtime.allow('chat-delete', admin.id, 60)
        key = f'messages/{object_name}'
        try:
            storage.delete_chat_message(key)
        except (ClientError, BotoCoreError) as exc:
            log.exception('Could not delete chat message %s', object_name)
            raise HTTPException(503, '暂时无法删除消息，请稍后重试') from exc
        runtime.call('delete', message_cache(key))
        message_id = object_name.split('-', 1)[1].removesuffix('.json')
        runtime.emit('chat-delete', message_id)
        return Response(status_code=204)

    def identity(socket, expected=None):
        with Session(engine) as db:
            user = current_user(socket, db)
            if expected is not None and user.id != expected:
                raise HTTPException(401, '登录状态已变更')
            return user

    async def send_history(socket):
        try:
            messages = await run_in_threadpool(history)
        except Exception:
            log.exception('Could not load chat history')
            await socket.send_json({'type': 'error', 'message': '暂时无法读取聊天记录'})
        else:
            await socket.send_json({'type': 'history', 'messages': messages})

    async def receive_message(socket, packet, user_id):
        if packet.get('type') == 'websocket.disconnect':
            raise WebSocketDisconnect(packet['code'])
        raw = packet.get('text') or ''
        try:
            body = json.loads(raw) if len(raw) <= 4096 else None
        except ValueError:
            body = None
        text = body.get('text') if isinstance(body, dict) else None
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 500 or '\x00' in text:
            await socket.send_json({'type': 'send_error', 'message': '消息须为 1–500 个字符'})
            return
        author = await run_in_threadpool(identity, socket, user_id)
        try:
            await run_in_threadpool(runtime.allow, 'chat-message', author.id, 20)
            await run_in_threadpool(save_message, author, text.strip())
        except HTTPException as exc:
            await socket.send_json({'type': 'send_error', 'message': exc.detail})
        except Exception:
            log.exception('Could not save chat message')
            await socket.send_json({'type': 'send_error', 'message': '消息保存失败，请重试'})
        else:
            await socket.send_json({'type': 'sent'})

    @app.websocket('/api/chat/ws')
    async def room(socket: WebSocket):
        origin = socket.headers.get('origin', '').rstrip('/')
        if origin not in allowed_origins:
            await socket.close(code=1008)
            return
        try:
            user = await run_in_threadpool(identity, socket)
            await run_in_threadpool(runtime.allow, 'chat-connect', client_ip(socket), 30)
        except HTTPException:
            await socket.close(code=1008)
            return
        if len(runtime.chat_subscribers) >= 250:
            await socket.close(code=1013)
            return

        await socket.accept()
        queue = asyncio.Queue(maxsize=64)
        runtime.chat_subscribers.add(queue)
        incoming = event = None
        try:
            await send_history(socket)
            incoming = asyncio.create_task(socket.receive())
            event = asyncio.create_task(queue.get())
            deadline = time.monotonic() + HEARTBEAT_SECONDS
            while True:
                ready, _ = await asyncio.wait((incoming, event), timeout=max(0, deadline - time.monotonic()),
                                              return_when=asyncio.FIRST_COMPLETED)
                if time.monotonic() >= deadline:
                    await run_in_threadpool(identity, socket, user.id)
                    deadline = time.monotonic() + HEARTBEAT_SECONDS
                    await socket.send_json({'type': 'heartbeat'})
                    if runtime.url and not runtime.connected:
                        await send_history(socket)
                if incoming in ready:
                    await receive_message(socket, incoming.result(), user.id)
                    incoming = asyncio.create_task(socket.receive())
                if event in ready:
                    item = event.result()
                    if item['type'] == 'chat':
                        await socket.send_json({'type': 'message', 'message': item['subject']})
                    elif item['type'] == 'chat-delete':
                        await socket.send_json({'type': 'deleted', 'id': item['subject']})
                    else:
                        await send_history(socket)
                    event = asyncio.create_task(queue.get())
        except WebSocketDisconnect:
            pass
        except HTTPException:
            await socket.close(code=1008)
        finally:
            runtime.chat_subscribers.discard(queue)
            tasks = [task for task in (incoming, event) if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
