import json
from contextlib import closing
from unittest.mock import Mock

from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

from app.storage import S3Settings, Storage
from test_api import HEADERS, admin_login, login, make_client, register


def test_admin_can_delete_chat_message_from_open_sockets_and_history(tmp_path, monkeypatch):
    admin, storage = make_client(tmp_path)
    with admin, closing(TestClient(admin.app)) as member:
        assert register(admin, '聊天成员').status_code == 201
        assert admin_login(admin).status_code == 200
        member_id = admin.get('/api/admin/users').json()[0]['id']
        assert admin.patch(f'/api/admin/users/{member_id}', json={'status': 'pass'}, headers=HEADERS).status_code == 200
        assert login(member, '聊天成员').status_code == 200

        legacy = {'id': 'fedcba98-7654-3210-fedc-ba9876543210', 'user_id': member_id,
                  'name': '聊天成员', 'text': '已有聊天记录', 'created_at': '2024-01-01T12:00:00+00:00'}
        legacy_name = f"9999999999999999-{legacy['id']}.json"
        storage.put_chat_message('messages/' + legacy_name, json.dumps(legacy))
        ws_headers = {'Origin': 'http://localhost:8080'}
        with member.websocket_connect('/api/chat/ws', headers=ws_headers) as socket:
            assert socket.receive_json()['messages'] == [{**legacy, 'object_name': legacy_name}]
            socket.send_json({'text': '保留这条消息'})
            assert socket.receive_json()['type'] == 'sent'
            kept_message = socket.receive_json()['message']
            assert kept_message['text'] == '保留这条消息'

            url = f'/api/admin/chat/messages/{legacy_name}'
            assert member.delete(url, headers=HEADERS).status_code == 403
            assert admin.delete('/api/admin/chat/messages/invalid.json', headers=HEADERS).status_code == 422
            assert 'messages/' + legacy_name in storage.chat_objects

            with monkeypatch.context() as m:
                failure = ClientError({'Error': {'Code': 'AccessDenied'}}, 'DeleteObject')
                m.setattr(storage, 'delete_chat_message', Mock(side_effect=failure))
                assert admin.delete(url, headers=HEADERS).status_code == 503
                assert 'messages/' + legacy_name in storage.chat_objects

            assert admin.delete(url, headers=HEADERS).status_code == 204
            assert socket.receive_json() == {'type': 'deleted', 'id': legacy['id']}
            assert list(storage.chat_objects) == ['messages/' + kept_message['object_name']]

        with member.websocket_connect('/api/chat/ws', headers=ws_headers) as reconnected:
            assert reconnected.receive_json() == {'type': 'history', 'messages': [kept_message]}


def test_delete_chat_message_targets_cloud_chat_bucket(monkeypatch):
    local, cloud = Mock(), Mock()
    monkeypatch.setattr('app.storage.s3_client', Mock(side_effect=[local, cloud]))
    settings = S3Settings('https://storage.example.test', 'rainyun', 'test-access', 'test-secret',
                          {'image': 'images', 'video': 'videos', 'audio': 'audio'})
    storage = Storage('http://minio:9000', 'local-user', 'local-password', 'media', settings)
    key = 'messages/9999999999999999-fedcba98-7654-3210-fedc-ba9876543210.json'
    storage.delete_chat_message(key)
    cloud.delete_object.assert_called_once_with(Bucket='gbzh-chat', Key=key)
    local.delete_object.assert_not_called()
