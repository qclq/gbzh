import logging
import shutil
import subprocess
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import or_, select, text
from sqlalchemy.orm import Session

from .models import Media, VideoPlayback, now

PROFILES = {
    '720p': (1280, 720, '1500k', '1800k', '3000k', '96k'),
    '360p': (640, 360, '420k', '500k', '840k', '64k'),
}
HLS_BANDWIDTH = {'720p': 2_200_000, '360p': 650_000}
HLS_SEGMENT_SECONDS = 4
MAX_ATTEMPTS = 3
WORKER_LOCK = 70432602
log = logging.getLogger(__name__)


def playback_key(media_id, quality, object_prefix=None):
    return f'{object_prefix or f"playback/{media_id}"}/{quality}.mp4'


def hls_key(media_id, quality):
    return f'playback/{media_id}/hls/{quality}.ts'


def encode_playback(source, target, quality):
    long_edge, short_edge, rate, peak, buffer_size, audio_rate = PROFILES[quality]
    width = f'if(gte(iw,ih),min(iw,{long_edge}),min(iw,{short_edge}))'
    height = f'if(gte(iw,ih),min(ih,{short_edge}),min(ih,{long_edge}))'
    size = f"scale=w='{width}':h='{height}':force_original_aspect_ratio=decrease:force_divisible_by=2"
    subprocess.run([
        'ffmpeg', '-nostdin', '-v', 'error', '-protocol_whitelist', 'file,pipe',
        '-threads', '1', '-i', str(source), '-map', '0:V:0', '-map', '0:a:0?',
        '-filter_threads', '1', '-vf', f'{size},fps=30',
        '-c:v', 'libx264', '-preset', 'veryfast', '-threads', '1', '-pix_fmt', 'yuv420p',
        '-g', str(30 * HLS_SEGMENT_SECONDS), '-sc_threshold', '0', '-flags', '+cgop',
        '-b:v', rate, '-maxrate', peak, '-bufsize', buffer_size,
        '-c:a', 'aac', '-b:a', audio_rate, '-ac', '2', '-movflags', '+faststart', str(target),
    ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=3600)


def package_hls(source, playlist, segments):
    subprocess.run([
        'ffmpeg', '-nostdin', '-v', 'error', '-protocol_whitelist', 'file,pipe',
        '-i', str(source), '-c', 'copy', '-f', 'hls', '-hls_time', str(HLS_SEGMENT_SECONDS),
        '-hls_playlist_type', 'vod', '-hls_flags', 'single_file+independent_segments',
        '-hls_segment_filename', str(segments), str(playlist),
    ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=300)
    return playlist.read_text(encoding='utf-8')


def process_video(bind, storage, runtime):
    with Session(bind) as db:
        item = db.execute(select(Media.id, Media.object_key, Media.size)
            .outerjoin(VideoPlayback, VideoPlayback.media_id == Media.id)
            .where(Media.type == 'video', or_(VideoPlayback.media_id.is_(None),
                (VideoPlayback.hls.is_(None) & (VideoPlayback.attempts < MAX_ATTEMPTS)
                 & (VideoPlayback.retry_at <= now()))))
            .order_by(Media.created_at, Media.id).limit(1)).first()
    if item is None:
        return False

    media_id, object_key, source_size = item
    try:
        with TemporaryDirectory(prefix='gbzh-video-') as work:
            work = Path(work)
            source = work / 'original'
            obj = storage.get(object_key)
            with closing(obj['Body']) as body, source.open('wb') as output:
                shutil.copyfileobj(body, output, length=1024 * 1024)
            if source.stat().st_size != source_size:
                raise ValueError('Original video size does not match the media record')

            files = {quality: work / f'{quality}.mp4' for quality in PROFILES}
            for quality, path in files.items():
                encode_playback(source, path, quality)
            sizes = {quality: path.stat().st_size for quality, path in files.items()}
            if not all(sizes.values()):
                raise ValueError('FFmpeg produced an empty playback file')
            hls_files = {quality: work / f'{quality}.ts' for quality in PROFILES}
            variants = {}
            for quality, path in hls_files.items():
                playlist = package_hls(files[quality], path.with_suffix('.m3u8'), path)
                variants[quality] = {'playlist': playlist, 'size': path.stat().st_size,
                                     'key': storage.key_for(hls_key(media_id, quality), 'video')}

            with Session(bind) as db:
                # Lock only while publishing. Deletion can proceed during the download and transcode.
                media = db.get(Media, media_id, with_for_update=True)
                if media is None:
                    return True
                playback = db.get(VideoPlayback, media_id) or VideoPlayback(media_id=media_id)
                if playback.hls:
                    return True
                if not playback.ready:
                    playback.object_prefix = storage.key_for(f'playback/{media_id}', 'video')
                    for quality, path in files.items():
                        storage.put(playback_key(media_id, quality, playback.object_prefix), path, 'video/mp4')
                    playback.size_720, playback.size_360 = sizes['720p'], sizes['360p']
                for quality, path in hls_files.items():
                    storage.put(variants[quality]['key'], path, 'video/mp2t')
                playback.hls = variants
                db.add(playback)
                db.commit()
    except Exception:
        log.exception('Video playback conversion failed for %s', media_id)
        with Session(bind) as db:
            if db.get(Media, media_id, with_for_update=True) is not None:
                playback = db.get(VideoPlayback, media_id) or VideoPlayback(media_id=media_id, attempts=0)
                if not playback.hls:
                    playback.attempts += 1
                    playback.retry_at = now() + timedelta(minutes=2 ** playback.attempts)
                    db.add(playback)
                    db.commit()
    else:
        runtime.emit('media', media_id)
        log.info('720p and 360p MP4/HLS playback ready for %s', media_id)
    return True


def work_videos(engine, storage, runtime, stop):
    while not stop.is_set():
        try:
            with engine.connect() as connection:
                postgres = connection.dialect.name == 'postgresql'
                if postgres:
                    with connection.begin():
                        claimed = connection.scalar(text('SELECT pg_try_advisory_lock(:key)'), {'key': WORKER_LOCK})
                    if not claimed:
                        stop.wait(5)
                        continue
                try:
                    if process_video(connection, storage, runtime):
                        continue
                finally:
                    if postgres:
                        try:
                            with connection.begin():
                                connection.execute(text('SELECT pg_advisory_unlock(:key)'), {'key': WORKER_LOCK})
                        except Exception:
                            connection.invalidate()
                            raise
        except Exception:
            log.exception('Video playback worker could not process the queue')
        stop.wait(5)
