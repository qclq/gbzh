import asyncio
import hashlib
import json
import logging
import math
import os
import re
import secrets
import shutil
import smtplib
import ssl
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from types import SimpleNamespace
from typing import Literal
from urllib.parse import quote

from anyio import CancelScope, CapacityLimiter, to_thread
from fastapi import FastAPI, Depends, HTTPException, Request, Response, UploadFile, File
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import create_engine, select, delete, text, func
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session, defer

from .models import User, LoginSession, Media, VideoPlayback, Comment, CommunityEntry, ContentRevision, Upload, UploadJob, ModerationLog, now, uid
from .security import password_hash, verify_password, token_hash
from .storage import S3Settings, Storage, inspect_media

from .archive import ARCHIVE_YEARS, LEGACY_COLUMNS, check_archive, column_config, columns_for
from .chat import install_chat
from .community import install_community
from .home_covers import install_home_covers
from .runtime import Runtime
from .schema import initialize_database
from .uploads import (BATCH_LIMIT, CHUNK_SIZE, LIMITS, SUFFIXES, clean_expired, clear_unfinished_objects,
                      store_completed, validate_upload)
from .video_playback import ENCODING_VERSION, PROFILES, playback_key, playback_objects, playback_prefix, playlist_bandwidth

MAX_SIZE = max(LIMITS.values())
COOKIES = {'member': 'shengying_member', 'admin': 'shengying_admin'}
MAX_MEMBER_SESSION_SECONDS = 30 * 24 * 60 * 60
ADMIN_SESSION_SECONDS = 12 * 60 * 60
MEMBER_RESET_PASSWORD = '123456'
FEEDBACK_RECIPIENT = '1244859104@qq.com'
logger = logging.getLogger(__name__)


class MediaStream(StreamingResponse):
    def __init__(self, body, limiter, **kwargs):
        self.body = body
        self.limiter = limiter
        super().__init__(self.read_chunks(), **kwargs)

    async def read_chunks(self):
        # Yield a small first block while keeping subsequent reads efficient.
        size = 32 * 1024
        while chunk := await to_thread.run_sync(self.body.read, size, limiter=self.limiter):
            yield chunk
            size = 256 * 1024

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with CancelScope(shield=True):
                await to_thread.run_sync(self.body.close, limiter=self.limiter)


def media_range(value, size):
    unsatisfiable = HTTPException(416, '请求的范围超出文件大小',
                                 headers={'Content-Range': f'bytes */{size}'})
    match = re.fullmatch(r'bytes=([0-9]{0,19})-([0-9]{0,19})', value, re.IGNORECASE)
    if not match or not any(match.groups()) or size <= 0:
        raise unsatisfiable
    first, last = match.groups()
    if first:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
    else:
        start, end = max(0, size - int(last)), size - 1
    if start > end:
        raise unsatisfiable
    return f'bytes={start}-{end}' if last else f'bytes={start}-'


@dataclass
class Settings:
    database_url: object = field(default_factory=lambda: os.getenv('DATABASE_URL') or URL.create(
        'postgresql+psycopg', username=os.getenv('POSTGRES_USER', 'shengying'),
        password=os.environ.get('POSTGRES_PASSWORD', ''), host=os.getenv('POSTGRES_HOST', 'postgres'),
        database=os.getenv('POSTGRES_DB', 'shengying')))
    endpoint: str = field(default_factory=lambda: os.getenv('MINIO_ENDPOINT', 'http://minio:9000'))
    public_storage_endpoint: str = field(default_factory=lambda: os.getenv('MINIO_PUBLIC_ENDPOINT', '').strip())
    storage_region: str = field(default_factory=lambda: os.getenv('MINIO_REGION', 'us-east-1'))
    storage_addressing_style: str = field(default_factory=lambda: os.getenv('MINIO_ADDRESSING_STYLE', 'path'))
    access_key: str = field(default_factory=lambda: os.getenv('MINIO_ROOT_USER', ''))
    secret_key: str = field(default_factory=lambda: os.getenv('MINIO_ROOT_PASSWORD', ''))
    bucket: str = field(default_factory=lambda: os.getenv('MINIO_BUCKET', 'shengying'))
    s3: S3Settings | None = field(default_factory=S3Settings.from_env)
    admin_gbzh_password: str = field(default_factory=lambda: os.getenv('ADMIN_GBZH_PASSWORD', ''))
    admin_gbzs_password: str = field(default_factory=lambda: os.getenv('ADMIN_GBZS_PASSWORD', ''))
    upload_dir: Path = field(default_factory=lambda: Path(os.getenv('UPLOAD_DIR', '/app/uploads')))
    redis_url: str = field(default_factory=lambda: os.getenv('REDIS_URL', ''))
    redis_password: str | None = field(default_factory=lambda: os.getenv('REDIS_PASSWORD'))
    feedback_smtp_host: str = field(default_factory=lambda: os.getenv('FEEDBACK_SMTP_HOST', '').strip())
    feedback_smtp_port: int = field(default_factory=lambda: int(os.getenv('FEEDBACK_SMTP_PORT') or '465'))
    feedback_smtp_user: str = field(default_factory=lambda: os.getenv('FEEDBACK_SMTP_USER', '').strip())
    feedback_smtp_password: str = field(default_factory=lambda: os.getenv('FEEDBACK_SMTP_PASSWORD', ''))
    queued_uploads: bool = field(default_factory=lambda: os.getenv('QUEUED_UPLOADS', '').lower() == 'true')
    secure_cookies: bool = field(default_factory=lambda: os.getenv('COOKIE_SECURE', 'false').lower() == 'true')
    member_session_seconds: int = field(default_factory=lambda: int(os.getenv(
        'MEMBER_SESSION_SECONDS', str(MAX_MEMBER_SESSION_SECONDS))))
    allowed_origins: str = field(default_factory=lambda: os.getenv('ALLOWED_ORIGINS', 'http://localhost:8080,http://127.0.0.1:8080,http://localhost:4173,http://127.0.0.1:4173'))


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Credentials(Input):
    name: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=128)


class Registration(Credentials):
    password: str = Field(min_length=6, max_length=128)
    year: int
    column: str


class Audit(Input):
    status: str = Field(pattern='^(pass|rejected)$')


class ChangePassword(Input):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=6, max_length=128)


class MemberAccess(Input):
    action: Literal['revoke', 'disable', 'enable', 'reset-password']


class UploadInput(Input):
    filename: str = Field(min_length=1, max_length=255)
    title: str = Field(min_length=1, max_length=120)
    year: int
    column: str
    size: int = Field(gt=0, le=MAX_SIZE)
    sha256: str = Field(pattern='^[a-f0-9]{64}$')

    @field_validator('filename')
    @classmethod
    def filename_safe(cls, value):
        if any(ord(c) < 32 for c in value) or '/' in value or '\\' in value:
            raise ValueError('无效的文件名')
        return value


class CommentInput(Input):
    text: str = Field(min_length=1, max_length=500)
    parent: str | None = None


class FeedbackInput(Input):
    text: str = Field(min_length=1, max_length=2000)
    category: Literal['Bug', '修改意见', '新增功能', '其他'] | None = None


def send_feedback_email(settings, content, category):
    message = EmailMessage()
    message['From'] = settings.feedback_smtp_user
    message['To'] = FEEDBACK_RECIPIENT
    message['Subject'] = f'声影 · 内容反馈 · {category}' if category else '声影 · 内容反馈'
    message['Date'] = formatdate(usegmt=True)
    message['Message-ID'] = make_msgid()
    message.set_content(content)
    smtp = smtplib.SMTP_SSL(settings.feedback_smtp_host, settings.feedback_smtp_port,
                            timeout=8, context=ssl.create_default_context())
    try:
        smtp.login(settings.feedback_smtp_user, settings.feedback_smtp_password)
        smtp.send_message(message)
    finally:
        smtp.close()


def public_user(user):
    profile = {key: getattr(user, key) for key in ('id', 'name', 'year', 'column', 'status', 'role', 'must_change_password')}
    return {**profile, 'columns': columns_for(user.year)}


def public_media(media, name, playback=None, has_hls=False):
    file_url = f'/api/media/{media.id}/file'
    return {'id': media.id, 'title': media.title, 'filename': media.filename,
        'type': media.type, 'mime': media.mime, 'size': media.size, 'year': media.year,
        'column': media.column, 'owner': media.owner, 'name': name,
        'date': media.created_at.date().isoformat(),
        'url': f'/api/media/{media.id}/thumbnail' if media.thumbnail_key else None,
        'file_url': file_url, 'download_url': f'{file_url}?download=true',
        'playback': {quality: f'{file_url}?quality={quality}' for quality in PROFILES}
        if playback and playback.ready else None,
        'hls_url': f'/api/media/{media.id}/hls/master.m3u8' if has_hls else None}


def media_disposition(filename, download=False):
    disposition = 'attachment' if download else 'inline'
    return f"{disposition}; filename*=UTF-8''{quote(filename, safe='')}"


def create_app(settings=None, engine=None, storage=None):
    settings = settings or Settings()
    if not 1 <= settings.member_session_seconds <= MAX_MEMBER_SESSION_SECONDS:
        raise ValueError('MEMBER_SESSION_SECONDS must be between 1 and 2592000')
    session_seconds = {'member': settings.member_session_seconds, 'admin': ADMIN_SESSION_SECONDS}
    engine = engine or create_engine(settings.database_url, pool_pre_ping=True, pool_size=8, max_overflow=4, pool_timeout=3, pool_recycle=900)
    storage = storage or Storage(settings.endpoint, settings.access_key, settings.secret_key, settings.bucket, settings.s3,
        public_endpoint=settings.public_storage_endpoint, region=settings.storage_region,
        addressing_style=settings.storage_addressing_style)

    runtime = Runtime(settings.redis_url, settings.redis_password)

    def configure(connection):
        with Session(connection) as db:
            # Configured administrator accounts are the source of truth. Rotate changed
            # passwords and revoke their sessions; retire earlier admin logins.
            secondary_admin = '焘焘'
            accounts = {'gbzh': settings.admin_gbzh_password, secondary_admin: settings.admin_gbzs_password}
            if not all(accounts.values()):
                raise RuntimeError('管理员密码不能为空')
            for login, password in accounts.items():
                account = db.scalar(select(User).where(User.login == login).with_for_update())
                if account and account.role != 'admin':
                    raise RuntimeError(f'管理员账号 {login} 已被成员占用')
                if login == secondary_admin and account is None:
                    for previous_login in ('郭铖焘_管', 'gbzs'):
                        account = db.scalar(select(User).where(
                            User.login == previous_login, User.role == 'admin').with_for_update())
                        if account:
                            account.login = login
                            db.execute(delete(LoginSession).where(LoginSession.user_id == account.id))
                            break
                if account:
                    account.name = login
                    account.status = 'pass'
                    if not verify_password(password, account.password_hash):
                        account.password_hash = password_hash(password)
                        db.execute(delete(LoginSession).where(LoginSession.user_id == account.id))
                else:
                    db.add(User(login=login, name=login, year=ARCHIVE_YEARS[0],
                        column='总', role='admin', status='pass', password_hash=password_hash(password)))
            for retired in db.scalars(select(User).where(User.role == 'admin', User.login.not_in(accounts)).with_for_update()):
                retired.status = 'rejected'
                db.execute(delete(LoginSession).where(LoginSession.user_id == retired.id))
            db.commit()

    def purge_expired_sessions():
        try:
            with Session(engine) as db:
                db.execute(delete(LoginSession).where(LoginSession.expires_at <= now()))
                db.commit()
        except SQLAlchemyError:
            logger.warning('Could not purge expired sessions; will retry on the next interval')

    async def session_cleanup():
        while True:
            await asyncio.sleep(3600)
            await run_in_threadpool(purge_expired_sessions)

    @asynccontextmanager
    async def lifespan(app):
        app.state.media_io = CapacityLimiter(24)
        settings.upload_dir.mkdir(parents=True, exist_ok=True)
        storage.initialize()
        initialize_database(engine, configure)
        purge_expired_sessions()
        runtime.start()
        with Session(engine) as db:
            warm_community(db)
        if not settings.queued_uploads:
            with Session(engine) as db:
                clean_expired(db, settings.upload_dir, storage)
        runtime.loop = asyncio.get_running_loop()
        relay = asyncio.create_task(runtime.relay())
        cleanup = asyncio.create_task(session_cleanup())
        try:
            yield
        finally:
            for task in (relay, cleanup):
                task.cancel()
            for task in (relay, cleanup):
                with suppress(asyncio.CancelledError):
                    await task
            runtime.close()
            runtime.loop = None

    app = FastAPI(title='声影 · 播音中心', version='1.0.0', lifespan=lifespan, docs_url='/api/docs', openapi_url='/api/openapi.json')
    app.state.engine, app.state.storage, app.state.runtime = engine, storage, runtime

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        if request.url.path.startswith('/api/auth/') or request.url.path.rstrip('/') in ('/api/admin/login', '/api/feedback'):
            # Pydantic errors can include submitted passwords or feedback text.
            return JSONResponse({'detail': [{key: error[key] for key in ('loc', 'msg', 'type')}
                for error in exc.errors()]}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    @app.middleware('http')
    async def csrf_and_headers(request, call_next):
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            # All writes require a non-simple header. A foreign site cannot send it
            # without CORS approval; this application deliberately enables no CORS.
            origin = request.headers.get('origin')
            allowed = {x.strip().rstrip('/') for x in settings.allowed_origins.split(',')}
            if request.headers.get('x-requested-with') != 'Shengying' or (origin and origin.rstrip('/') not in allowed):
                return JSONResponse({'detail': '请求来源校验失败'}, status_code=403)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers.setdefault('Cache-Control', 'private, no-store')
        response.headers['X-Accel-Expires'] = '0'
        return response

    def database():
        with Session(engine) as db:
            yield db

    def clear_cookie(response, cookie):
        response.delete_cookie(cookie, path='/api', httponly=True, secure=settings.secure_cookies, samesite='lax')

    def session_user(request, db, scope):
        token = request.cookies.get(COOKIES[scope])
        if not token:
            return None
        return db.scalar(select(User).join(LoginSession, LoginSession.user_id == User.id)
            .where(LoginSession.token_hash == token_hash(token), LoginSession.scope == scope,
                LoginSession.expires_at > now(), User.status == 'pass',
                User.role == ('admin' if scope == 'admin' else 'user')))

    def authenticated_user(request, db):
        user = session_user(request, db, 'member') or session_user(request, db, 'admin')
        if not user:
            raise HTTPException(401, '请先登录，或登录状态已失效')
        require_session_match(request, user)
        return user

    def require_updated_password(user):
        if user is not None and user.must_change_password:
            raise HTTPException(403, '请先修改重置后的密码')

    def current_user(request: Request, db: Session = Depends(database)):
        user = authenticated_user(request, db)
        require_updated_password(user)
        return user

    def require_session_match(request, user):
        expected = request.headers.get('x-session-user')
        if expected and (user is None or expected != user.id):
            raise HTTPException(401, '此页面的会话已变更，请重新进入')

    def client_ip(request):
        return request.client.host if request.client else 'unknown'

    def admin_user(request: Request, db: Session = Depends(database)):
        user = session_user(request, db, 'admin')
        if not user:
            raise HTTPException(403, '需要管理员独立登录')
        require_session_match(request, user)
        return user

    def get_media(db, media_id):
        media = db.get(Media, media_id)
        if not media or media.year not in ARCHIVE_YEARS:
            raise HTTPException(404, '影像不存在')
        return media

    def owned_upload(db, upload_id, user, lock=False, nowait=False):
        statement = select(Upload).where(Upload.id == upload_id)
        if lock:
            statement = statement.with_for_update(nowait=nowait)
        try:
            upload = db.scalar(statement)
        except OperationalError as exc:
            if getattr(exc.orig, 'sqlstate', None) != '55P03':
                raise
            raise HTTPException(423, '文件正在处理，请稍后重试') from exc
        if not upload or upload.owner != user.id or upload.year not in ARCHIVE_YEARS:
            raise HTTPException(404, '上传任务不存在')
        if upload.expires_at < now():
            raise HTTPException(410, '上传任务已过期，请重新上传')
        return upload

    def upload_status(upload, db):
        job = db.get(UploadJob, upload.id)
        status = 'completed' if upload.completed_media else job.status if job else 'uploading'
        if status == 'queued' and engine.dialect.name == 'postgresql':
            try:
                with db.begin_nested():
                    db.execute(select(Upload.id).where(Upload.id == upload.id).with_for_update(nowait=True))
            except OperationalError as exc:
                if getattr(exc.orig, 'sqlstate', None) != '55P03':
                    raise
                status = 'processing'
        directory = settings.upload_dir / upload.id
        return {'id': upload.id, 'chunk_size': CHUNK_SIZE, 'parts': upload.parts,
            'received': [i for i in range(upload.parts) if (directory / str(i)).exists()],
            'completed_media': upload.completed_media, 'status': status, 'error': job.error if job else None}

    @app.get('/api/health')
    def health(db: Session = Depends(database)):
        try:
            db.execute(text('SELECT 1'))
            storage.health()
            return {'status': 'ok'}
        except Exception:
            return JSONResponse({'status': 'unavailable'}, status_code=503)

    @app.get('/api/config')
    def config():
        return {'years': ARCHIVE_YEARS, 'columns': LEGACY_COLUMNS,
            'column_config': column_config(), 'upload_limits': LIMITS, 'upload_extensions': SUFFIXES,
            'max_upload_size': MAX_SIZE, 'chunk_size': CHUNK_SIZE, 'upload_batch_limit': BATCH_LIMIT}

    @app.get('/api/stats')
    def stats(db: Session = Depends(database)):
        return {'registered': db.scalar(select(func.count()).select_from(User).where(User.role == 'user'))}

    @app.get('/api/archive/years')
    def approved_archive_years(user: User = Depends(current_user), db: Session = Depends(database)):
        years = db.scalars(select(User.year).where(
            User.role == 'user', User.status == 'pass', User.year.in_(ARCHIVE_YEARS)
        ).distinct().order_by(User.year.desc())).all()
        return {'years': years}

    @app.post('/api/feedback', status_code=204)
    def submit_feedback(body: FeedbackInput, request: Request, db: Session = Depends(database)):
        if not (settings.feedback_smtp_host and settings.feedback_smtp_user and settings.feedback_smtp_password):
            raise HTTPException(503, '站内邮件发送尚未配置，可以打开邮件应用发送。')
        user = session_user(request, db, 'member') or session_user(request, db, 'admin')
        require_session_match(request, user)
        require_updated_password(user)
        username = user.name if user else '访客'
        runtime.allow('feedback-ip', client_ip(request), 5, window=3600)
        runtime.allow('feedback-site', 'all', 40, window=3600)
        try:
            send_feedback_email(settings, f'{username}：{body.text}', body.category)
        except OSError as error:
            logger.warning('Feedback mail delivery failed: %s', type(error).__name__)
            raise HTTPException(502, '邮件发送失败，请稍后重试。') from None
        return Response(status_code=204)

    @app.get('/api/events')
    async def events(request: Request):
        def identity():
            with Session(engine) as db:
                user = current_user(request, db)
                return user.id

        owner = await run_in_threadpool(identity)
        await run_in_threadpool(runtime.allow, 'event-connect', client_ip(request), 45)
        if len(runtime.subscribers) >= 1000:
            raise HTTPException(503, '实时连接已达上限，请稍后重试')

        async def stream():
            queue = asyncio.Queue(maxsize=32)
            runtime.subscribers.add(queue)
            deadline = time.monotonic() + 15
            try:
                yield 'retry: 4000\ndata: {"type":"resync"}\n\n'
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), max(0, deadline - time.monotonic()))
                    except asyncio.TimeoutError:
                        try:
                            if await run_in_threadpool(identity) != owner:
                                return
                        except HTTPException:
                            return
                        deadline = time.monotonic() + 15
                        if runtime.connected or not runtime.url:
                            yield ': heartbeat\n\n'
                        else:
                            yield 'data: {"type":"resync"}\n\n'
                        continue
                    if event.get('owner') in (None, owner):
                        yield 'data: ' + json.dumps(event, ensure_ascii=False) + '\n\n'
            finally:
                runtime.subscribers.discard(queue)

        return StreamingResponse(stream(), media_type='text/event-stream',
                                 headers={'X-Accel-Buffering': 'no'})

    install_chat(app, engine, storage, runtime, current_user, admin_user, client_ip,
                 {origin.strip().rstrip('/') for origin in settings.allowed_origins.split(',') if origin.strip()})

    warm_community = install_community(app, database, current_user, admin_user, runtime)

    @app.post('/api/auth/register', status_code=201)
    def register(body: Registration, request: Request, db: Session = Depends(database)):
        runtime.allow('register', client_ip(request), 5)
        check_archive(body.year, body.column)
        user = User(login=body.name, name=body.name, year=body.year, column=body.column,
            password_hash=password_hash(body.password), role='user', status='pending')
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, '该姓名或账号已注册')
        return {'message': '注册成功，请等待管理员审核'}

    def authenticate(body, response, request, db, scope):
        runtime.allow(f'login-{scope}', client_ip(request), 12)
        # Serialize session issuance with password changes and administrative revocation.
        user = db.scalar(select(User).where(User.login == body.name).with_for_update())
        if not user or not verify_password(body.password, user.password_hash):
            raise HTTPException(401, '账号不存在或密码错误')
        if (scope == 'admin') != (user.role == 'admin'):
            raise HTTPException(403, '请使用对应的成员或管理员登录入口')
        if user.status != 'pass':
            raise HTTPException(403, '账号尚未审核，请等待管理员审核' if user.status == 'pending' else '账号审核未通过')
        # Replace this browser's previous sessions; never leave a stale privileged cookie.
        for previous_scope, cookie in COOKIES.items():
            old = request.cookies.get(cookie)
            if old:
                db.execute(delete(LoginSession).where(LoginSession.token_hash == token_hash(old),
                    LoginSession.scope == previous_scope))
            if previous_scope != scope:
                clear_cookie(response, cookie)
        token = secrets.token_urlsafe(48)
        lifetime = session_seconds[scope]
        db.add(LoginSession(token_hash=token_hash(token), user_id=user.id, scope=scope,
            expires_at=now() + timedelta(seconds=lifetime)))
        profile = public_user(user)
        db.commit()
        response.set_cookie(COOKIES[scope], token, httponly=True, secure=settings.secure_cookies,
            samesite='lax', max_age=lifetime, path='/api')
        return profile

    @app.post('/api/auth/login')
    def login(body: Credentials, response: Response, request: Request, db: Session = Depends(database)):
        return authenticate(body, response, request, db, 'member')

    @app.post('/api/admin/login')
    def admin_login(body: Credentials, response: Response, request: Request, db: Session = Depends(database)):
        return authenticate(body, response, request, db, 'admin')

    @app.post('/api/auth/logout')
    def logout(request: Request, response: Response, db: Session = Depends(database)):
        user = session_user(request, db, 'member') or session_user(request, db, 'admin')
        if user:
            require_session_match(request, user)
        for scope, cookie in COOKIES.items():
            token = request.cookies.get(cookie)
            if token:
                db.execute(delete(LoginSession).where(LoginSession.token_hash == token_hash(token),
                    LoginSession.scope == scope))
            clear_cookie(response, cookie)
        db.commit()
        return {'ok': True}

    @app.get('/api/auth/me')
    def me(request: Request, response: Response, db: Session = Depends(database)):
        member = session_user(request, db, 'member')
        admin = session_user(request, db, 'admin')
        user = member or admin
        if user:
            require_session_match(request, user)
        else:
            response = JSONResponse({'detail': '请先登录，或登录状态已失效'}, status_code=401)
        for scope, account in (('member', member), ('admin', admin)):
            if account is None and COOKIES[scope] in request.cookies:
                clear_cookie(response, COOKIES[scope])
        return public_user(user) if user else response

    @app.post('/api/auth/password')
    def change_password(body: ChangePassword, request: Request, response: Response,
                        db: Session = Depends(database)):
        user = authenticated_user(request, db)
        if user.role != 'user':
            raise HTTPException(403, '管理员密码由部署配置管理')
        runtime.allow('member-password', user.id, 5)
        account = db.scalar(select(User).where(User.id == user.id).with_for_update()
                            .execution_options(populate_existing=True))
        active = session_user(request, db, 'member')
        if not account or not active or active.id != account.id:
            raise HTTPException(401, '请先登录，或登录状态已失效')
        if not verify_password(body.current_password, account.password_hash):
            raise HTTPException(400, '当前密码不正确')
        if body.new_password == body.current_password:
            raise HTTPException(422, '新密码应与当前密码不同')
        account.password_hash = password_hash(body.new_password)
        account.must_change_password = False
        db.execute(delete(LoginSession).where(LoginSession.user_id == account.id))
        db.commit()
        clear_cookie(response, COOKIES['member'])
        return {'ok': True}

    @app.get('/api/admin/users')
    def users(user: User = Depends(admin_user), db: Session = Depends(database)):
        return [public_user(u) for u in db.scalars(select(User).where(User.role == 'user').order_by(User.created_at.desc()))]

    @app.patch('/api/admin/users/{user_id}')
    def audit(user_id: str, body: Audit, admin: User = Depends(admin_user), db: Session = Depends(database)):
        user = db.get(User, user_id, with_for_update=True)
        if not user or user.role == 'admin':
            raise HTTPException(404, '成员不存在')
        if user.status != 'pending':
            raise HTTPException(409, '只能审核待审核成员')
        user.status = body.status
        if user.status != 'pass':
            db.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
        db.add(ModerationLog(admin_id=admin.id, action='review', subject=user.id, scope=body.status))
        db.commit()
        if body.status == 'pass':
            runtime.emit('archive-years', user.year)
        return public_user(user)

    @app.post('/api/admin/users/{user_id}/access')
    def member_access(user_id: str, body: MemberAccess, admin: User = Depends(admin_user),
                      db: Session = Depends(database)):
        user = db.get(User, user_id, with_for_update=True)
        if not user or user.role != 'user':
            raise HTTPException(404, '成员不存在')
        if body.action == 'reset-password':
            user.password_hash = password_hash(MEMBER_RESET_PASSWORD)
            user.must_change_password = True
        else:
            expected_status = 'rejected' if body.action == 'enable' else 'pass'
            if user.status != expected_status:
                raise HTTPException(409, '当前账号状态不支持此操作')
            if body.action != 'revoke':
                user.status = 'rejected' if body.action == 'disable' else 'pass'
        db.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
        db.add(ModerationLog(admin_id=admin.id, action=body.action, subject=user.id, scope='member'))
        profile = public_user(user)
        db.commit()
        if body.action in ('disable', 'enable'):
            runtime.emit('archive-years', profile['year'])
        return profile

    @app.get('/api/media/counts')
    def media_counts(year: int | None = None, column: str | None = None, user: User = Depends(current_user), db: Session = Depends(database)):
        runtime.allow('archive-counts', user.id, 180)
        if year is None:
            query = select(Media.year, func.count()).group_by(Media.year)
        elif column is None:
            query = select(Media.column, func.count()).where(Media.year == year).group_by(Media.column)
        else:
            query = select(Media.type, func.count()).where(Media.year == year, Media.column == column).group_by(Media.type)
        return dict(db.execute(query.where(Media.year.in_(ARCHIVE_YEARS))).tuples().all())

    @app.get('/api/media')
    def media_list(year: int | None = None, column: str | None = None,
                   limit: int | None = None, offset: int = 0, kind: str | None = None,
                   search: str = '', user: User = Depends(current_user), db: Session = Depends(database)):
        runtime.allow('media-read', user.id, 200)
        query = select(Media, User.name, VideoPlayback, VideoPlayback.hls.is_not(None)).options(
            defer(VideoPlayback.hls)).join(User, User.id == Media.owner).outerjoin(
            VideoPlayback, VideoPlayback.media_id == Media.id).where(
            Media.year.in_(ARCHIVE_YEARS)).order_by(Media.created_at.desc(), Media.id)
        if limit is not None:
            query = query.limit(min(max(limit, 1), 101)).offset(max(0, offset))
        if year is not None:
            query = query.where(Media.year == year)
        if column is not None:
            query = query.where(Media.column == column)
        if kind is not None:
            query = query.where(Media.type == kind)
        if search:
            query = query.where(Media.title.contains(search[:120], autoescape=True))
        return [public_media(*row) for row in db.execute(query)]

    @app.get('/api/admin/media')
    def admin_media(limit: int | None = None, offset: int = 0, kind: str | None = None,
                    search: str = '', admin: User = Depends(admin_user), db: Session = Depends(database)):
        return media_list(limit=limit, offset=offset, kind=kind, search=search, user=admin, db=db)

    async def stream_file(media, key, request, download=False):
        image = not download and media.mime.startswith('image/')
        cache_headers = {'Cache-Control': 'private, max-age=300', 'Vary': 'Cookie'} if image else {}
        if request.method == 'GET':
            if download:
                url = await run_in_threadpool(storage.download_url, key, media_disposition(media.filename, True))
            else:
                url = await run_in_threadpool(storage.preview_url, key, image=image)
            if url:
                return RedirectResponse(url, status_code=307, headers=cache_headers)
        byte_range = request.headers.get('range') if request.method == 'GET' and 'if-range' not in request.headers else None
        if byte_range and media.size is not None:
            byte_range = media_range(byte_range, media.size)
        elif byte_range and not re.fullmatch(r'bytes=(?:[0-9]+-[0-9]*|-[0-9]+)', byte_range):
            raise HTTPException(416, '不支持此 Range 请求')
        headers = {**cache_headers, 'Accept-Ranges': 'bytes', 'X-Accel-Buffering': 'no',
                   'Content-Disposition': media_disposition(media.filename, download)}
        if request.method == 'HEAD':
            return Response(media_type=media.mime, headers={**headers, 'Content-Length': str(media.size)})
        limiter = request.app.state.media_io
        try:
            obj = await to_thread.run_sync(storage.get, key, byte_range, limiter=limiter)
        except Exception as exc:
            code = getattr(exc, 'response', {}).get('Error', {}).get('Code')
            if code in ('InvalidRange', '416'):
                headers = {'Content-Range': f'bytes */{media.size}'} if media.size is not None else {}
                raise HTTPException(416, '请求的范围超出文件大小', headers=headers) from exc
            logger.exception('Media read failed')
            raise HTTPException(503, '文件暂时无法读取，请稍后重试') from exc
        headers['Content-Length'] = str(obj['ContentLength'])
        if obj.get('ContentRange'):
            headers['Content-Range'] = obj['ContentRange']
        return MediaStream(obj['Body'], limiter, status_code=206 if obj.get('ContentRange') else 200,
            media_type=media.mime, headers=headers)

    install_home_covers(app, database, current_user, admin_user, storage, runtime, stream_file)

    def media_metadata(media_id, db, thumbnail=False, quality=None):
        media = get_media(db, media_id)
        if thumbnail and not media.thumbnail_key:
            raise HTTPException(404, '没有缩略图')
        if thumbnail:
            key = media.thumbnail_key
            media = SimpleNamespace(filename=Path(key).name, mime='image/webp' if key.endswith('.webp') else 'image/jpeg',
                                    size=None, object_key=key)
        if quality:
            playback = db.get(VideoPlayback, media_id) if media.type == 'video' else None
            if playback is None or not playback.ready:
                raise HTTPException(404, '此清晰度的视频尚未生成')
            size = playback.size_720 if quality == '720p' else playback.size_360
            media = SimpleNamespace(filename=f'{Path(media.filename).stem}-{quality}.mp4', mime='video/mp4',
                                    size=size, object_key=playback_key(media_id, quality, playback.object_prefix))
        # Return loaded metadata and release the connection before any storage I/O.
        db.close()
        return media

    @app.head('/api/media/{media_id}/file', include_in_schema=False)
    @app.get('/api/media/{media_id}/file')
    async def media_file(media_id: str, request: Request, download: bool = False,
                         quality: Literal['720p', '360p'] | None = None,
                         user: User = Depends(current_user), db: Session = Depends(database)):
        media = await run_in_threadpool(media_metadata, media_id, db, quality=None if download else quality)
        return await stream_file(media, media.object_key, request, download)

    @app.get('/api/media/{media_id}/thumbnail')
    async def thumbnail(media_id: str, request: Request, user: User = Depends(current_user),
                        db: Session = Depends(database)):
        media = await run_in_threadpool(media_metadata, media_id, db, True)
        return await stream_file(media, media.object_key, request)

    def hls_variants(media_id, db):
        variants = db.scalar(select(VideoPlayback.hls).where(VideoPlayback.media_id == media_id))
        db.close()
        if not variants:
            raise HTTPException(404, '自适应播放版尚未生成')
        return variants

    @app.get('/api/media/{media_id}/hls/master.m3u8')
    def hls_master(media_id: str, start: Literal['360p'] | None = None,
                   user: User = Depends(current_user), db: Session = Depends(database)):
        variants = hls_variants(media_id, db)
        qualities = ('360p', '720p') if start == '360p' else PROFILES
        lines = ['#EXTM3U', '#EXT-X-VERSION:4', '#EXT-X-INDEPENDENT-SEGMENTS']
        for quality in qualities:
            variant = variants[quality]
            bandwidth = variant.get('bandwidth') or playlist_bandwidth(variant['playlist'])
            lines.extend((f'#EXT-X-STREAM-INF:BANDWIDTH={bandwidth}', f'{quality}.m3u8'))
        return Response('\n'.join(lines) + '\n', media_type='application/vnd.apple.mpegurl')

    @app.get('/api/media/{media_id}/hls/{quality}.m3u8')
    def hls_playlist(media_id: str, quality: Literal['720p', '360p'],
                     user: User = Depends(current_user), db: Session = Depends(database)):
        variant = hls_variants(media_id, db)[quality]
        filename = f'{quality}.ts'
        url = storage.preview_url(variant['key']) or filename
        lines = [url if line == filename else line for line in variant['playlist'].splitlines()]
        return Response('\n'.join(lines) + '\n', media_type='application/vnd.apple.mpegurl')

    @app.get('/api/media/{media_id}/hls/{quality}.ts')
    async def hls_segments(media_id: str, quality: Literal['720p', '360p'], request: Request,
                           user: User = Depends(current_user), db: Session = Depends(database)):
        variants = await run_in_threadpool(hls_variants, media_id, db)
        variant = variants[quality]
        media = SimpleNamespace(filename=f'{quality}.ts', mime='video/mp2t', size=variant['size'])
        return await stream_file(media, variant['key'], request)

    def delete_media(media_id, user, db):
        media = db.get(Media, media_id, with_for_update=True)
        if media is None or media.year not in ARCHIVE_YEARS:
            raise HTTPException(404, '媒体不存在')
        if media.owner != user.id and user.role != 'admin':
            raise HTTPException(403, '只能删除自己上传的媒体')
        # Keep metadata if object storage fails, allowing a safe retry.
        if media.type == 'video':
            playback = db.get(VideoPlayback, media.id)
            keys = playback_objects(media.id, playback, storage)
            if not playback or playback.encoding_version < ENCODING_VERSION:
                prefix = storage.key_for(playback_prefix(media.id), 'video')
                for quality in PROFILES:
                    keys.update((f'{prefix}/{quality}.mp4', f'{prefix}/hls/{quality}.ts'))
            for key in sorted(keys):
                storage.delete(key)
            db.execute(delete(VideoPlayback).where(VideoPlayback.media_id == media.id))
        storage.delete(media.object_key)
        if media.thumbnail_key:
            storage.delete(media.thumbnail_key)
        # Remove replies before parents (portable across databases).
        db.execute(delete(Comment).where(Comment.media == media.id, Comment.parent.is_not(None)))
        db.execute(delete(Comment).where(Comment.media == media.id))
        scope = f'media:{media.id}'
        db.execute(delete(CommunityEntry).where(CommunityEntry.scope == scope))
        db.execute(delete(ContentRevision).where(ContentRevision.scope == scope))
        db.delete(media)
        if user.role == 'admin':
            db.add(ModerationLog(admin_id=user.id, action='delete-media', subject=media_id, scope='media'))
        db.commit()
        runtime.emit('media', media_id)
        return {'ok': True}

    @app.delete('/api/media/{media_id}')
    def member_delete(media_id: str, user: User = Depends(current_user), db: Session = Depends(database)):
        return delete_media(media_id, user, db)

    @app.delete('/api/admin/media/{media_id}')
    def admin_delete(media_id: str, user: User = Depends(admin_user), db: Session = Depends(database)):
        return delete_media(media_id, user, db)

    @app.get('/api/media/{media_id}/comments')
    def comments(media_id: str, user: User = Depends(current_user), db: Session = Depends(database)):
        get_media(db, media_id)
        runtime.allow('comment-read', user.id, 180)
        return [{'id': c.id, 'media': c.media, 'user': None if c.deleted else c.user,
            'name': '' if c.deleted else name, 'parent': c.parent,
            'text': '该评论已删除' if c.deleted else c.text, 'deleted': c.deleted}
            for c, name in db.execute(select(Comment, User.name).join(User, User.id == Comment.user)
                .where(Comment.media == media_id).order_by(Comment.created_at))]

    @app.post('/api/media/{media_id}/comments', status_code=201)
    def add_comment(media_id: str, body: CommentInput, user: User = Depends(current_user), db: Session = Depends(database)):
        get_media(db, media_id)
        runtime.allow('comment-write', user.id, 25 if user.role == 'admin' else 12)
        if body.parent:
            parent = db.scalar(select(Comment).where(Comment.id == body.parent).with_for_update())
            if not parent or parent.media != media_id or parent.parent:
                raise HTTPException(422, '只能回复当前媒体下的主评论')
        comment = Comment(media=media_id, user=user.id, text=body.text, parent=body.parent)
        db.add(comment)
        db.commit()
        runtime.emit('comments', media_id)
        return {'id': comment.id}

    @app.delete('/api/comments/{comment_id}')
    def remove_comment(comment_id: str, user: User = Depends(current_user), db: Session = Depends(database)):
        comment = db.scalar(select(Comment).where(Comment.id == comment_id).with_for_update())
        if not comment:
            raise HTTPException(404, '评论不存在')
        if user.role != 'admin' and comment.user != user.id:
            raise HTTPException(403, '只能删除自己的评论')
        if comment.deleted:
            return {'ok': True}
        media_id = comment.media
        comment.text, comment.deleted = '', True
        if user.role == 'admin':
            db.add(ModerationLog(admin_id=user.id, action='delete-comment', subject=comment.id, scope=f'media:{media_id}'))
        db.commit()
        runtime.emit('comments', media_id)
        return {'ok': True}

    @app.post('/api/uploads', status_code=201)
    def begin_upload(body: UploadInput, user: User = Depends(current_user), db: Session = Depends(database)):
        runtime.allow('upload-start', user.id, BATCH_LIMIT * 2)
        if body.year not in ARCHIVE_YEARS:
            raise HTTPException(422, '无效的入学年级')
        validate_upload(body.filename, body.size)
        db.execute(select(User.id).where(User.id == user.id).with_for_update())
        # Resume the exact same content and destination, without trusting client ownership.
        completed = db.scalar(select(Upload).where(Upload.owner == user.id,
            Upload.sha256 == body.sha256, Upload.filename == body.filename, Upload.size == body.size,
            Upload.year == body.year, Upload.column == body.column, Upload.title == body.title,
            Upload.completed_media.is_not(None), Upload.expires_at > now()))
        if completed and db.get(Media, completed.completed_media):
            return upload_status(completed, db)
        existing = db.scalar(select(Upload).where(Upload.owner == user.id,
            Upload.sha256 == body.sha256, Upload.filename == body.filename, Upload.size == body.size,
            Upload.year == body.year, Upload.column == body.column, Upload.title == body.title,
            Upload.completed_media.is_(None), Upload.expires_at > now()))
        if existing:
            return upload_status(existing, db)
        check_archive(body.year, body.column, historical=db.scalar(select(Media.id)
            .where(Media.year == body.year, Media.column == body.column).limit(1)) is not None
            or (user.year == body.year and user.column == body.column))
        count = db.scalar(select(func.count()).select_from(Upload).where(Upload.owner == user.id,
            Upload.completed_media.is_(None), Upload.expires_at > now()))
        if count >= BATCH_LIMIT:
            raise HTTPException(429, f'最多同时保留 {BATCH_LIMIT} 个上传任务，请先完成或取消已有上传')
        upload = Upload(**body.model_dump(), owner=user.id, parts=math.ceil(body.size / CHUNK_SIZE),
            expires_at=now() + timedelta(hours=24))
        db.add(upload)
        db.commit()
        return upload_status(upload, db)

    @app.get('/api/uploads/{upload_id}')
    def get_upload(upload_id: str, user: User = Depends(current_user), db: Session = Depends(database)):
        runtime.allow('upload-status', user.id, 240)
        return upload_status(owned_upload(db, upload_id, user), db)

    @app.put('/api/uploads/{upload_id}/parts/{part}')
    def put_part(upload_id: str, part: int, request: Request, file: UploadFile = File(...),
                 user: User = Depends(current_user), db: Session = Depends(database)):
        runtime.allow('upload-part', user.id, 480)
        upload = owned_upload(db, upload_id, user, lock=True)
        job = db.get(UploadJob, upload.id)
        if upload.completed_media or (job and job.status == 'queued'):
            raise HTTPException(409, '上传已完成')
        if not 0 <= part < upload.parts:
            raise HTTPException(422, '分片编号无效')
        expected = min(CHUNK_SIZE, upload.size - part * CHUNK_SIZE)
        payload = file.file.read(expected + 1)
        if len(payload) != expected:
            raise HTTPException(422, '分片大小与声明不一致')
        checksum = request.headers.get('x-part-sha256')
        if checksum and checksum != hashlib.sha256(payload).hexdigest():
            raise HTTPException(422, '分片完整性校验失败')
        directory = settings.upload_dir / upload.id
        directory.mkdir(parents=True, exist_ok=True)
        temporary = directory / f'{part}.{uid()}.tmp'
        target = directory / str(part)
        if not target.exists() or target.read_bytes() != payload:
            try:
                temporary.write_bytes(payload)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        db.commit()
        return {'part': part, 'received': len(payload)}

    @app.delete('/api/uploads/{upload_id}')
    def cancel_upload(upload_id: str, user: User = Depends(current_user), db: Session = Depends(database)):
        upload = owned_upload(db, upload_id, user, lock=True, nowait=True)
        if upload.completed_media:
            raise HTTPException(409, '文件已完成处理，无法取消上传')
        try:
            clear_unfinished_objects(upload, settings.upload_dir, storage)
        except Exception as exc:
            logger.exception('Could not cancel upload %s', upload_id)
            raise HTTPException(503, '暂时无法清理该上传，请稍后重试') from exc
        db.execute(delete(UploadJob).where(UploadJob.upload_id == upload.id))
        db.delete(upload)
        db.commit()
        shutil.rmtree(settings.upload_dir / upload_id, ignore_errors=True)
        runtime.emit('upload', upload_id, owner=user.id)
        return {'ok': True}

    @app.post('/api/uploads/{upload_id}/complete')
    def complete_upload(upload_id: str, user: User = Depends(current_user), db: Session = Depends(database)):
        upload = owned_upload(db, upload_id, user, lock=True)
        if upload.completed_media:
            media = get_media(db, upload.completed_media)
            return public_media(media, user.name)
        directory = settings.upload_dir / upload.id
        if any(not (directory / str(i)).exists() for i in range(upload.parts)):
            raise HTTPException(409, '分片尚未上传完整')
        if settings.queued_uploads:
            job = db.get(UploadJob, upload.id)
            if not job:
                db.add(UploadJob(upload_id=upload.id))
            elif job.status == 'failed':
                job.status, job.error, job.attempts, job.next_attempt = 'queued', None, 0, now()
            db.commit()
            return JSONResponse({'id': upload_id, 'status': 'queued'}, status_code=202)
        media = store_completed(db, upload, directory, storage)
        db.commit()
        shutil.rmtree(directory, ignore_errors=True)
        runtime.emit('media', media.id)
        return public_media(media, user.name)

    return app


app = create_app()
