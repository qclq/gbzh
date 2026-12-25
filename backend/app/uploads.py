import hashlib
import json
import logging
import shutil
import time
from datetime import timedelta
from pathlib import Path

from fastapi import HTTPException
from PIL import Image
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .models import LoginSession, Media, Upload, UploadJob, now
from .storage import inspect_media

BATCH_LIMIT = 30
CHUNK_SIZE = 5 * 1024 * 1024
LIMITS = {'video': 3 * 1024**3, 'image': 1024**3, 'audio': 1024**3}
SUFFIXES = {
    **dict.fromkeys(('.jpg', '.jpeg', '.png', '.webp', '.gif', '.heic', '.heif', '.avif', '.bmp', '.tif', '.tiff'), 'image'),
    **dict.fromkeys(('.mp4', '.webm', '.mov', '.m4v', '.mkv', '.avi', '.wmv', '.flv', '.mpg', '.mpeg',
                     '.ts', '.mts', '.m2ts', '.3gp', '.3g2'), 'video'),
    **dict.fromkeys(('.mp3', '.wav', '.aac', '.m4a'), 'audio'),
}
log = logging.getLogger(__name__)


def validate_upload(filename, size):
    kind = SUFFIXES.get(Path(filename).suffix.lower())
    if not kind:
        raise HTTPException(415, '不支持的文件扩展名')
    if size > LIMITS[kind]:
        raise HTTPException(413, '文件超过该类型的上传上限')


def store_completed(db, upload, directory, storage):
    merged = directory / 'merged'
    had_merged_file = merged.exists()
    digest = hashlib.sha256()
    with merged.open('wb') as target:
        for part in range(upload.parts):
            with (directory / str(part)).open('rb') as source:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    target.write(chunk)
    if merged.stat().st_size != upload.size or digest.hexdigest() != upload.sha256:
        for part in range(upload.parts):
            (directory / str(part)).unlink(missing_ok=True)
        merged.unlink(missing_ok=True)
        raise HTTPException(422, '文件完整性校验失败，请重新上传')
    kind, mime, thumb = inspect_media(merged)
    if upload.size > LIMITS[kind]:
        raise HTTPException(413, '文件超过实际媒体类型的上传上限')
    media_id = upload.id
    staged = directory / 'objects.json'
    if staged.exists():
        object_key, thumbnail_key = json.loads(staged.read_text(encoding='utf-8'))
    else:
        object_key = f'media/{media_id}'
        thumbnail_key = f'thumbnails/{media_id}{thumb.suffix}' if thumb else None
        # A prior attempt from before the upgrade may already have written to MinIO.
        if not had_merged_file:
            object_key = storage.key_for(object_key, kind)
            if thumbnail_key:
                thumbnail_key = storage.key_for(thumbnail_key, 'image')
        staged_temp = directory / 'objects.json.tmp'
        staged_temp.write_text(json.dumps([object_key, thumbnail_key]), encoding='utf-8')
        staged_temp.replace(staged)
    storage.put(object_key, merged, mime)
    if thumbnail_key:
        webp = thumbnail_key.endswith('.webp')
        if not webp and thumb.suffix == '.webp':
            # Previous workers may already have staged a JPEG key for this upload.
            with Image.open(thumb) as picture:
                thumb = thumb.with_suffix('.jpg')
                picture.convert('RGB').save(thumb, 'JPEG', quality=85)
        storage.put(thumbnail_key, thumb, 'image/webp' if webp else 'image/jpeg')
    media = Media(id=media_id, title=upload.title, filename=upload.filename,
        object_key=object_key, thumbnail_key=thumbnail_key, mime=mime, type=kind,
        size=upload.size, year=upload.year, column=upload.column, owner=upload.owner)
    db.add(media)
    upload.completed_media = media.id
    return media


def clear_unfinished_objects(upload, directory, storage):
    if upload.completed_media is not None:
        return
    folder = directory / upload.id
    staged = folder / 'objects.json'
    if staged.exists():
        for key in json.loads(staged.read_text(encoding='utf-8')):
            if key:
                storage.delete(key)
    elif (folder / 'merged').exists():
        storage.delete(f'media/{upload.id}')
        storage.delete(f'thumbnails/{upload.id}.jpg')


def clean_expired(db, directory, storage):
    db.execute(delete(LoginSession).where(LoginSession.expires_at < now()))
    expired = db.scalars(select(Upload).where(Upload.expires_at < now())
        .order_by(Upload.expires_at).limit(200).with_for_update(skip_locked=True)).all()
    removable = []
    for upload in expired:
        try:
            clear_unfinished_objects(upload, directory, storage)
        except Exception:
            log.exception('Could not clean expired upload %s', upload.id)
            continue
        db.execute(delete(UploadJob).where(UploadJob.upload_id == upload.id))
        db.delete(upload)
        removable.append(upload.id)
    db.commit()
    for upload_id in removable:
        shutil.rmtree(directory / upload_id, ignore_errors=True)


def process_upload(db, directory, storage, runtime):
    upload = db.scalar(select(Upload).join(UploadJob)
        .where(UploadJob.status == 'queued', UploadJob.next_attempt <= now(), Upload.expires_at > now())
        .order_by(UploadJob.next_attempt).limit(1).with_for_update(of=Upload, skip_locked=True))
    if not upload:
        return False
    job = db.get(UploadJob, upload.id)
    upload_id, owner = upload.id, upload.owner
    job.attempts += 1
    status = 'queued'
    try:
        with db.begin_nested():
            store_completed(db, upload, directory / upload.id, storage)
            db.flush()
    except HTTPException as exc:
        job.status, job.error = 'failed', exc.detail
        status = job.status
    except Exception:
        log.exception('Upload job %s failed', upload_id)
        status = 'failed' if job.attempts >= 3 else 'queued'
        job.status, job.error = status, '文件处理暂时失败，请重试'
        job.next_attempt = now() + timedelta(seconds=2 ** job.attempts)
    else:
        db.delete(job)
        status = 'completed'
    db.commit()
    if status == 'completed':
        shutil.rmtree(directory / upload_id, ignore_errors=True)
        runtime.emit('media', upload_id)
    if status != 'queued':
        runtime.emit('upload', upload_id, owner=owner)
    return True


def work_forever(engine, directory, storage, runtime):
    next_cleanup = 0
    while True:
        try:
            with Session(engine) as db:
                if time.monotonic() >= next_cleanup:
                    clean_expired(db, directory, storage)
                    next_cleanup = time.monotonic() + 60
                if process_upload(db, directory, storage, runtime):
                    continue
        except Exception:
            log.exception('Upload worker failed to read the job queue')
            time.sleep(4)
        time.sleep(0.5)
