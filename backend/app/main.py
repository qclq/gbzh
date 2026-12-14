import hashlib
import logging
import math
import os
import re
import secrets
import shutil
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Depends, HTTPException, Request, Response, UploadFile, File
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import create_engine, select, delete, text, func
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import Base, User, LoginSession, Media, Comment, Upload, now, uid
from .security import password_hash, verify_password, token_hash
from .storage import Storage, inspect_media

COLUMNS = ['总', '读书时间', '新闻纵天下', '天下体育', '男生女生', '英语沙龙',
           '音乐咖啡屋', '人物访谈', '心理导航', '生活时尚', '神游天下']
CHUNK_SIZE = 5 * 1024 * 1024
MAX_SIZE = 100 * 1024 * 1024
COOKIES = {'member': 'shengying_member', 'admin': 'shengying_admin'}
logger = logging.getLogger(__name__)


@dataclass
class Settings:
    database_url: object = field(default_factory=lambda: os.getenv('DATABASE_URL') or URL.create(
        'postgresql+psycopg', username=os.getenv('POSTGRES_USER', 'shengying'),
        password=os.environ.get('POSTGRES_PASSWORD', ''), host=os.getenv('POSTGRES_HOST', 'postgres'),
        database=os.getenv('POSTGRES_DB', 'shengying')))
    endpoint: str = field(default_factory=lambda: os.getenv('MINIO_ENDPOINT', 'http://minio:9000'))
    access_key: str = field(default_factory=lambda: os.getenv('MINIO_ROOT_USER', ''))
    secret_key: str = field(default_factory=lambda: os.getenv('MINIO_ROOT_PASSWORD', ''))
    bucket: str = field(default_factory=lambda: os.getenv('MINIO_BUCKET', 'shengying'))
    admin_gbzh_password: str = field(default_factory=lambda: os.getenv('ADMIN_GBZH_PASSWORD', ''))
    admin_gbzs_password: str = field(default_factory=lambda: os.getenv('ADMIN_GBZS_PASSWORD', ''))
    upload_dir: Path = field(default_factory=lambda: Path(os.getenv('UPLOAD_DIR', '/app/uploads')))
    secure_cookies: bool = field(default_factory=lambda: os.getenv('COOKIE_SECURE', 'false').lower() == 'true')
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


def check_archive(year, column):
    if not 1999 <= year <= datetime.now().year or column not in COLUMNS:
        raise HTTPException(422, '年级或栏目不在固定列表内')


def public_user(user):
    return {key: getattr(user, key) for key in ('id', 'name', 'year', 'column', 'status', 'role')}


def public_media(media, name):
    return {'id': media.id, 'title': media.title, 'filename': media.filename,
        'type': media.type, 'mime': media.mime, 'size': media.size, 'year': media.year,
        'column': media.column, 'owner': media.owner, 'name': name,
        'date': media.created_at.date().isoformat(),
        'url': f'/api/media/{media.id}/thumbnail' if media.thumbnail_key else None,
        'file_url': f'/api/media/{media.id}/file',
        'download_url': f'/api/media/{media.id}/file?download=true'}


def create_app(settings=None, engine=None, storage=None):
    settings = settings or Settings()
    engine = engine or create_engine(settings.database_url, pool_pre_ping=True)
    storage = storage or Storage(settings.endpoint, settings.access_key, settings.secret_key, settings.bucket)

    @asynccontextmanager
    async def lifespan(app):
        settings.upload_dir.mkdir(parents=True, exist_ok=True)
        Base.metadata.create_all(engine)
        storage.initialize()
        with Session(engine) as db:
            # Configured administrator accounts are the source of truth. Rotate changed
            # passwords and revoke their sessions; retire earlier admin logins.
            accounts = {'gbzh': settings.admin_gbzh_password, 'gbzs': settings.admin_gbzs_password}
            if not all(accounts.values()):
                raise RuntimeError('管理员密码不能为空')
            for login, password in accounts.items():
                account = db.scalar(select(User).where(User.login == login))
                if account and account.role != 'admin':
                    raise RuntimeError(f'管理员账号 {login} 已被成员占用')
                if account:
                    account.name = login
                    account.status = 'pass'
                    if not verify_password(password, account.password_hash):
                        account.password_hash = password_hash(password)
                        db.execute(delete(LoginSession).where(LoginSession.user_id == account.id))
                else:
                    db.add(User(login=login, name=login, year=datetime.now().year,
                        column='总', role='admin', status='pass', password_hash=password_hash(password)))
            for retired in db.scalars(select(User).where(User.role == 'admin', User.login.not_in(accounts))):
                retired.status = 'rejected'
                db.execute(delete(LoginSession).where(LoginSession.user_id == retired.id))
            db.commit()
            db.execute(delete(LoginSession).where(LoginSession.expires_at < now()))
            for upload in db.scalars(select(Upload).where(Upload.expires_at < now())):
                shutil.rmtree(settings.upload_dir / upload.id, ignore_errors=True)
                db.delete(upload)
            db.commit()
        yield

    app = FastAPI(title='声影 · 播音中心', version='1.0.0', lifespan=lifespan, docs_url='/api/docs', openapi_url='/api/openapi.json')
    app.state.engine, app.state.storage = engine, storage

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
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    def database():
        with Session(engine) as db:
            yield db

    def session_user(request, db, scope):
        token = request.cookies.get(COOKIES[scope])
        if not token:
            return None
        session = db.get(LoginSession, token_hash(token))
        if not session or session.scope != scope or session.expires_at <= now():
            return None
        user = db.get(User, session.user_id)
        if not user or user.status != 'pass' or (scope == 'admin') != (user.role == 'admin'):
            return None
        return user

    def current_user(request: Request, db: Session = Depends(database)):
        user = session_user(request, db, 'admin') or session_user(request, db, 'member')
        if not user:
            raise HTTPException(401, '请先登录，或登录状态已失效')
        return user

    def admin_user(request: Request, db: Session = Depends(database)):
        user = session_user(request, db, 'admin')
        if not user:
            raise HTTPException(403, '需要管理员独立登录')
        return user

    def get_media(db, media_id):
        media = db.get(Media, media_id)
        if not media:
            raise HTTPException(404, '影像不存在')
        return media

    def owned_upload(db, upload_id, user, lock=False):
        statement = select(Upload).where(Upload.id == upload_id)
        if lock:
            statement = statement.with_for_update()
        upload = db.scalar(statement)
        if not upload or upload.owner != user.id:
            raise HTTPException(404, '上传任务不存在')
        if upload.expires_at < now():
            raise HTTPException(410, '上传任务已过期，请重新上传')
        return upload

    def upload_status(upload):
        directory = settings.upload_dir / upload.id
        return {'id': upload.id, 'chunk_size': CHUNK_SIZE, 'parts': upload.parts,
            'received': [i for i in range(upload.parts) if (directory / str(i)).exists()],
            'completed_media': upload.completed_media}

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
        return {'years': list(range(datetime.now().year, 1998, -1)), 'columns': COLUMNS,
            'max_upload_size': MAX_SIZE, 'chunk_size': CHUNK_SIZE}

    @app.post('/api/auth/register', status_code=201)
    def register(body: Registration, db: Session = Depends(database)):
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
        user = db.scalar(select(User).where(User.login == body.name))
        if not user or not verify_password(body.password, user.password_hash):
            raise HTTPException(401, '账号不存在或密码错误')
        if (scope == 'admin') != (user.role == 'admin'):
            raise HTTPException(403, '请使用对应的成员或管理员登录入口')
        if user.status != 'pass':
            raise HTTPException(403, '账号尚未审核，请等待管理员审核' if user.status == 'pending' else '账号审核未通过')
        # Replace this browser's previous sessions; never leave a stale privileged cookie.
        for cookie in COOKIES.values():
            old = request.cookies.get(cookie)
            if old:
                db.execute(delete(LoginSession).where(LoginSession.token_hash == token_hash(old)))
            response.delete_cookie(cookie, path='/api', secure=settings.secure_cookies, samesite='lax')
        token = secrets.token_urlsafe(48)
        db.add(LoginSession(token_hash=token_hash(token), user_id=user.id, scope=scope,
            expires_at=now() + timedelta(hours=12)))
        db.commit()
        response.set_cookie(COOKIES[scope], token, httponly=True, secure=settings.secure_cookies,
            samesite='lax', max_age=43200, path='/api')
        return public_user(user)

    @app.post('/api/auth/login')
    def login(body: Credentials, response: Response, request: Request, db: Session = Depends(database)):
        return authenticate(body, response, request, db, 'member')

    @app.post('/api/admin/login')
    def admin_login(body: Credentials, response: Response, request: Request, db: Session = Depends(database)):
        return authenticate(body, response, request, db, 'admin')

    @app.post('/api/auth/logout')
    def logout(request: Request, response: Response, db: Session = Depends(database)):
        for cookie in COOKIES.values():
            token = request.cookies.get(cookie)
            if token:
                db.execute(delete(LoginSession).where(LoginSession.token_hash == token_hash(token)))
            response.delete_cookie(cookie, path='/api', secure=settings.secure_cookies, samesite='lax')
        db.commit()
        return {'ok': True}

    @app.get('/api/auth/me')
    def me(user: User = Depends(current_user)):
        return public_user(user)

    @app.get('/api/admin/users')
    def users(user: User = Depends(admin_user), db: Session = Depends(database)):
        return [public_user(u) for u in db.scalars(select(User).where(User.role == 'user').order_by(User.created_at.desc()))]

    @app.patch('/api/admin/users/{user_id}')
    def audit(user_id: str, body: Audit, admin: User = Depends(admin_user), db: Session = Depends(database)):
        user = db.get(User, user_id)
        if not user or user.role == 'admin':
            raise HTTPException(404, '成员不存在')
        if user.status != 'pending':
            raise HTTPException(409, '只能审核待审核成员')
        user.status = body.status
        if user.status != 'pass':
            db.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
        db.commit()
        return public_user(user)

    @app.get('/api/media')
    def media_list(year: int | None = None, column: str | None = None,
                   user: User = Depends(current_user), db: Session = Depends(database)):
        query = select(Media, User.name).join(User, User.id == Media.owner).order_by(Media.created_at.desc())
        if year is not None:
            query = query.where(Media.year == year)
        if column is not None:
            query = query.where(Media.column == column)
        return [public_media(m, name) for m, name in db.execute(query)]

    @app.get('/api/admin/media')
    def admin_media(admin: User = Depends(admin_user), db: Session = Depends(database)):
        return media_list(user=admin, db=db)

    def stream_file(media, key, request, download=False, thumbnail=False):
        byte_range = request.headers.get('range')
        if byte_range and not re.fullmatch(r'bytes=\d*-\d*', byte_range):
            raise HTTPException(416, '不支持此 Range 请求')
        try:
            obj = storage.get(key, byte_range)
        except Exception as exc:
            code = getattr(exc, 'response', {}).get('Error', {}).get('Code')
            if code in ('InvalidRange', '416'):
                raise HTTPException(416, '请求的范围超出文件大小', headers={'Content-Range': f'bytes */{media.size}'})
            logger.exception('Media read failed')
            raise HTTPException(503, '文件暂时无法读取，请稍后重试')
        def chunks():
            try:
                while chunk := obj['Body'].read(128 * 1024):
                    yield chunk
            finally:
                obj['Body'].close()
        headers = {'Accept-Ranges': 'bytes', 'Content-Length': str(obj['ContentLength'])}
        if obj.get('ContentRange'):
            headers['Content-Range'] = obj['ContentRange']
        disposition = 'attachment' if download else 'inline'
        headers['Content-Disposition'] = f"{disposition}; filename*=UTF-8''{quote(media.filename, safe='')}"
        return StreamingResponse(chunks(), status_code=206 if obj.get('ContentRange') else 200,
            media_type='image/jpeg' if thumbnail else media.mime, headers=headers)

    @app.get('/api/media/{media_id}/file')
    def media_file(media_id: str, request: Request, download: bool = False,
                   user: User = Depends(current_user), db: Session = Depends(database)):
        media = get_media(db, media_id)
        return stream_file(media, media.object_key, request, download)

    @app.get('/api/media/{media_id}/thumbnail')
    def thumbnail(media_id: str, request: Request, user: User = Depends(current_user), db: Session = Depends(database)):
        media = get_media(db, media_id)
        if not media.thumbnail_key:
            raise HTTPException(404, '没有缩略图')
        return stream_file(media, media.thumbnail_key, request, thumbnail=True)

    def delete_media(media_id, user, db):
        media = get_media(db, media_id)
        if media.owner != user.id and user.role != 'admin':
            raise HTTPException(403, '只能删除自己上传的媒体')
        # Keep metadata if object storage fails, allowing a safe retry.
        storage.delete(media.object_key)
        if media.thumbnail_key:
            storage.delete(media.thumbnail_key)
        # Remove replies before parents (portable across databases).
        db.execute(delete(Comment).where(Comment.media == media.id, Comment.parent.is_not(None)))
        db.execute(delete(Comment).where(Comment.media == media.id))
        db.delete(media)
        db.commit()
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
        return [{'id': c.id, 'media': c.media, 'user': c.user, 'name': name, 'parent': c.parent,
            'text': '这条留言已删除' if c.deleted else c.text, 'deleted': c.deleted}
            for c, name in db.execute(select(Comment, User.name).join(User, User.id == Comment.user)
                .where(Comment.media == media_id).order_by(Comment.created_at))]

    @app.post('/api/media/{media_id}/comments', status_code=201)
    def add_comment(media_id: str, body: CommentInput, user: User = Depends(current_user), db: Session = Depends(database)):
        get_media(db, media_id)
        if body.parent:
            parent = db.get(Comment, body.parent)
            if not parent or parent.media != media_id or parent.deleted or parent.parent:
                raise HTTPException(422, '只能回复当前媒体下未删除的主评论')
        comment = Comment(media=media_id, user=user.id, text=body.text, parent=body.parent)
        db.add(comment)
        db.commit()
        return {'id': comment.id}

    @app.delete('/api/comments/{comment_id}')
    def remove_comment(comment_id: str, user: User = Depends(current_user), db: Session = Depends(database)):
        comment = db.get(Comment, comment_id)
        if not comment:
            raise HTTPException(404, '评论不存在')
        if comment.user != user.id:
            raise HTTPException(403, '只能删除自己的评论')
        comment.text, comment.deleted = '', True
        db.commit()
        return {'ok': True}

    @app.post('/api/uploads', status_code=201)
    def begin_upload(body: UploadInput, user: User = Depends(current_user), db: Session = Depends(database)):
        check_archive(body.year, body.column)
        # Resume the exact same content and destination, without trusting client ownership.
        completed = db.scalar(select(Upload).where(Upload.owner == user.id,
            Upload.sha256 == body.sha256, Upload.filename == body.filename, Upload.size == body.size,
            Upload.year == body.year, Upload.column == body.column, Upload.title == body.title,
            Upload.completed_media.is_not(None), Upload.expires_at > now()))
        if completed and db.get(Media, completed.completed_media):
            return upload_status(completed)
        existing = db.scalar(select(Upload).where(Upload.owner == user.id,
            Upload.sha256 == body.sha256, Upload.filename == body.filename, Upload.size == body.size,
            Upload.year == body.year, Upload.column == body.column, Upload.title == body.title,
            Upload.completed_media.is_(None), Upload.expires_at > now()))
        if existing:
            return upload_status(existing)
        count = db.scalar(select(func.count()).select_from(Upload).where(Upload.owner == user.id,
            Upload.completed_media.is_(None), Upload.expires_at > now()))
        if count >= 10:
            raise HTTPException(429, '最多同时保留 10 个上传任务，请先完成或取消已有上传')
        upload = Upload(**body.model_dump(), owner=user.id, parts=math.ceil(body.size / CHUNK_SIZE),
            expires_at=now() + timedelta(hours=24))
        db.add(upload)
        db.commit()
        return upload_status(upload)

    @app.get('/api/uploads/{upload_id}')
    def get_upload(upload_id: str, user: User = Depends(current_user), db: Session = Depends(database)):
        return upload_status(owned_upload(db, upload_id, user))

    @app.put('/api/uploads/{upload_id}/parts/{part}')
    def put_part(upload_id: str, part: int, file: UploadFile = File(...),
                 user: User = Depends(current_user), db: Session = Depends(database)):
        upload = owned_upload(db, upload_id, user, lock=True)
        if upload.completed_media:
            raise HTTPException(409, '上传已完成')
        if not 0 <= part < upload.parts:
            raise HTTPException(422, '分片编号无效')
        expected = min(CHUNK_SIZE, upload.size - part * CHUNK_SIZE)
        payload = file.file.read(expected + 1)
        if len(payload) != expected:
            raise HTTPException(422, '分片大小与声明不一致')
        directory = settings.upload_dir / upload.id
        directory.mkdir(parents=True, exist_ok=True)
        temporary = directory / f'{part}.{uid()}.tmp'
        temporary.write_bytes(payload)
        temporary.replace(directory / str(part))
        db.commit()
        return {'part': part, 'received': len(payload)}

    @app.delete('/api/uploads/{upload_id}')
    def cancel_upload(upload_id: str, user: User = Depends(current_user), db: Session = Depends(database)):
        upload = owned_upload(db, upload_id, user, lock=True)
        shutil.rmtree(settings.upload_dir / upload.id, ignore_errors=True)
        db.delete(upload)
        db.commit()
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
        merged = directory / 'merged'
        digest = hashlib.sha256()
        with merged.open('wb') as target:
            for i in range(upload.parts):
                with (directory / str(i)).open('rb') as source:
                    while chunk := source.read(1024 * 1024):
                        digest.update(chunk)
                        target.write(chunk)
        if merged.stat().st_size != upload.size or digest.hexdigest() != upload.sha256:
            raise HTTPException(422, '文件完整性校验失败，请重新上传')
        kind, mime, thumb = inspect_media(merged)
        media_id = upload.id  # Stable keys make completion retries idempotent.
        object_key, thumbnail_key = f'media/{media_id}', f'thumbnails/{media_id}.jpg' if thumb else None
        storage.put(object_key, merged, mime)
        if thumb:
            storage.put(thumbnail_key, thumb, 'image/jpeg')
        media = Media(id=media_id, title=upload.title, filename=upload.filename,
            object_key=object_key, thumbnail_key=thumbnail_key, mime=mime, type=kind,
            size=upload.size, year=upload.year, column=upload.column, owner=user.id)
        db.add(media)
        upload.completed_media = media.id
        db.commit()
        shutil.rmtree(directory, ignore_errors=True)
        return public_media(media, user.name)

    return app


app = create_app()
