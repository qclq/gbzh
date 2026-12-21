import logging
import shutil
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Annotated, Literal

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from PIL import Image, ImageOps
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .archive import ARCHIVE_YEARS
from .models import HomeCoverSettings, Media, uid
from .storage import IMAGE_TYPES

MAX_COVERS = 8
MAX_FILE_BYTES = 8 * 1024 * 1024
logger = logging.getLogger(__name__)


class ExistingCover(BaseModel):
    type: Literal['cover', 'media']
    id: str = Field(min_length=1, max_length=36)


class UploadedCover(BaseModel):
    type: Literal['upload']
    index: int = Field(ge=0, lt=MAX_COVERS)


class CoverSelection(BaseModel):
    version: int = Field(ge=0, le=2**63 - 1)
    covers: list[Annotated[ExistingCover | UploadedCover, Field(discriminator='type')]] = Field(max_length=MAX_COVERS)


def cover_key(cover_id):
    return f'home-covers/{cover_id}.jpg'


def stored_cover_key(row):
    return row.get('object_key') or cover_key(row['id'])


def public_covers(version, covers):
    return {'version': version, 'covers': [
        {'id': row['id'], 'title': row['title'], 'url': f"/api/home-covers/{row['id']}/image"}
        for row in covers
    ]}


def prepare_upload(upload, destination):
    if upload.size is None or upload.size > MAX_FILE_BYTES:
        raise HTTPException(413, '每张封面图片最多 8 MB')
    try:
        with Image.open(upload.file) as picture:
            if picture.format not in IMAGE_TYPES or picture.width * picture.height > 30_000_000:
                raise ValueError('unsupported cover')
            picture.thumbnail((1600, 1600))
            corrected = ImageOps.exif_transpose(picture).convert('RGBA')
            background = Image.new('RGB', corrected.size, 'white')
            background.paste(corrected, mask=corrected.getchannel('A'))
            background.save(destination, 'JPEG', quality=88)
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise HTTPException(415, '请选择有效的 JPG、PNG、WebP 或 GIF 图片，像素总数不能超过 3000 万') from exc
    name = (upload.filename or '').replace('\\', '/').rsplit('/', 1)[-1]
    return (Path(name).stem.strip() or '首页封面')[:120]


def install_home_covers(app, database, current_user, admin_user, storage, runtime, stream_file):
    @app.get('/api/home-covers')
    def home_covers(user=Depends(current_user), db: Session = Depends(database)):
        settings = db.get(HomeCoverSettings, 1)
        return public_covers(settings.version, settings.covers)

    @app.get('/api/home-covers/{cover_id}/image')
    async def image(cover_id: str, request: Request, user=Depends(current_user), db: Session = Depends(database)):
        def metadata():
            covers = db.get(HomeCoverSettings, 1).covers
            row = next((cover for cover in covers if cover['id'] == cover_id), None)
            db.close()
            if row is None:
                raise HTTPException(404, '封面不存在')
            key = stored_cover_key(row)
            media = SimpleNamespace(filename=Path(key).name, mime=row.get('mime', 'image/jpeg'), size=row['size'])
            return media, key

        media, key = await run_in_threadpool(metadata)
        return await stream_file(media, key, request)

    def remove_objects(keys):
        for key in keys:
            try:
                storage.delete(key)
            except Exception:
                logger.warning('Could not remove unused home cover %s', key, exc_info=True)

    @app.put('/api/admin/home-covers')
    def save_home_covers(manifest: Annotated[str, Form(max_length=8192)],
                         files: Annotated[list[UploadFile] | None, File()] = None,
                         admin=Depends(admin_user), db: Session = Depends(database)):
        runtime.allow('home-cover-write', admin.id, 15)
        try:
            selection = CoverSelection.model_validate_json(manifest)
        except ValidationError as exc:
            raise HTTPException(422, '封面配置无效，最多可以保存 8 张图片') from exc
        files = files or []
        sources = [(row.type, row.index if row.type == 'upload' else row.id) for row in selection.covers]
        indices = sorted(value for kind, value in sources if kind == 'upload')
        if len(set(sources)) != len(sources) or indices != list(range(len(files))):
            raise HTTPException(422, '封面列表里有重复或缺失的图片')

        settings = db.get(HomeCoverSettings, 1)
        conflict = HTTPException(409, '首页封面已被更新，请重新载入后再保存')
        if settings.version != selection.version:
            raise conflict
        existing = {row['id']: row for row in settings.covers}
        rows, created = [], []
        try:
            with TemporaryDirectory() as directory:
                destination = Path(directory) / 'cover.jpg'
                for kind, value in sources:
                    if kind == 'cover':
                        if value not in existing:
                            raise HTTPException(422, '所选封面已不存在')
                        rows.append(existing[value])
                        continue
                    mime, suffix = 'image/jpeg', '.jpg'
                    if kind == 'upload':
                        title = prepare_upload(files[value], destination)
                    else:
                        media = db.get(Media, value)
                        if not media or media.year not in ARCHIVE_YEARS or media.type != 'image' or not media.thumbnail_key:
                            raise HTTPException(422, '所选照片已不存在或无法用作封面')
                        title = media.title
                        if media.thumbnail_key.endswith('.webp'):
                            mime, suffix = 'image/webp', '.webp'
                        with closing(storage.get(media.thumbnail_key)['Body']) as body, destination.open('wb') as output:
                            shutil.copyfileobj(body, output)
                    cover_id = uid()
                    key = storage.key_for(f'home-covers/{cover_id}{suffix}', 'image')
                    created.append(key)
                    storage.put(key, destination, mime)
                    rows.append({'id': cover_id, 'title': title, 'size': destination.stat().st_size,
                                 'object_key': key, 'mime': mime})
            version = selection.version + 1
            saved = db.execute(update(HomeCoverSettings).where(
                HomeCoverSettings.id == 1, HomeCoverSettings.version == selection.version
            ).values(version=version, covers=rows))
            if saved.rowcount != 1:
                raise conflict
        except Exception as exc:
            db.rollback()
            remove_objects(created)
            if isinstance(exc, HTTPException):
                raise
            logger.exception('Could not prepare home covers')
            raise HTTPException(503, '封面暂时无法保存，请稍后重试') from exc

        # A failed commit confirmation can leave the new rows published. Retain their objects in that case.
        db.commit()
        runtime.emit('home-covers', 'home')
        retained_ids = {row['id'] for row in rows}
        remove_objects(stored_cover_key(row) for identifier, row in existing.items() if identifier not in retained_ids)
        return public_covers(version, rows)
