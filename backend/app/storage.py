import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
import boto3
import magic
from botocore.config import Config
from botocore.exceptions import ClientError
from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError


RAINYUN_PREFIX = 'rainyun/'
PREVIEW_URL_TTL_SECONDS = 7200
CHAT_BUCKET = 'gbzh-chat'


@dataclass
class S3Settings:
    endpoint: str
    region: str
    access_key: str = field(repr=False)
    secret_key: str = field(repr=False)
    buckets: dict[str, str]
    public_endpoint: str = ''

    @classmethod
    def from_env(cls):
        bucket_names = {kind: 'S3_' + kind.upper() + '_BUCKET' for kind in ('image', 'video', 'audio')}
        names = ('S3_ENDPOINT', 'S3_ACCESS_KEY', 'S3_SECRET_KEY', *bucket_names.values())
        values = {name: os.getenv(name, '').strip() for name in names}
        if not any(values.values()):
            return None
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise ValueError('Incomplete S3 configuration: ' + ', '.join(missing))
        buckets = {kind: values[name] for kind, name in bucket_names.items()}
        if len(set(buckets.values())) != len(buckets) or CHAT_BUCKET in buckets.values():
            raise ValueError('Configure a different S3 bucket for each media type')
        return cls(values['S3_ENDPOINT'], os.getenv('S3_REGION', '').strip() or 'rainyun',
                   values['S3_ACCESS_KEY'], values['S3_SECRET_KEY'], buckets,
                   os.getenv('S3_PUBLIC_ENDPOINT', '').strip())


def s3_client(endpoint, access_key, secret_key, region, *, addressing_style='path', **options):
    return boto3.client('s3', endpoint_url=endpoint, aws_access_key_id=access_key,
        aws_secret_access_key=secret_key, region_name=region,
        config=Config(signature_version='s3v4', s3={'addressing_style': addressing_style},
                      connect_timeout=5, read_timeout=30, max_pool_connections=32,
                      retries={'max_attempts': 3}, **options))


def validate_public_endpoint(endpoint):
    address = urlsplit(endpoint)
    if (address.scheme != 'https' or not address.hostname or address.username is not None
            or address.query or address.fragment):
        raise ValueError('Public S3 download endpoint must use HTTPS and contain no credentials or query')


class Storage:
    def __init__(self, endpoint, access_key, secret_key, bucket, s3=None, *, public_endpoint='',
                 region='us-east-1', addressing_style='path'):
        self.bucket = bucket
        self.client = s3_client(endpoint, access_key, secret_key, region, addressing_style=addressing_style)
        self.s3 = s3
        self.public_client = None
        if s3:
            options = {'request_checksum_calculation': 'when_required', 'response_checksum_validation': 'when_required'}
            self.cloud_client = s3_client(s3.endpoint, s3.access_key, s3.secret_key, s3.region, **options)
            if s3.public_endpoint:
                validate_public_endpoint(s3.public_endpoint)
                self.public_client = s3_client(s3.public_endpoint, s3.access_key, s3.secret_key, s3.region, **options)
            elif urlsplit(s3.endpoint).scheme == 'https':
                validate_public_endpoint(s3.endpoint)
                self.public_client = self.cloud_client
        elif public_endpoint:
            validate_public_endpoint(public_endpoint)
            self.public_client = s3_client(public_endpoint, access_key, secret_key, region,
                                            addressing_style=addressing_style)

    def key_for(self, key, kind):
        return f'{RAINYUN_PREFIX}{kind}/{key}' if self.s3 else key

    def location(self, key):
        if not key.startswith(RAINYUN_PREFIX):
            return self.client, self.bucket
        if self.s3 is None:
            raise RuntimeError('S3 configuration is required to access this object')
        kind = key.removeprefix(RAINYUN_PREFIX).split('/', 1)[0]
        return self.cloud_client, self.s3.buckets[kind]

    def check_s3_buckets(self):
        if self.s3:
            for bucket in self.s3.buckets.values():
                self.cloud_client.head_bucket(Bucket=bucket)

    @property
    def chat_client(self):
        return self.cloud_client if self.s3 else self.client

    def put_chat_message(self, key, payload):
        self.chat_client.put_object(Bucket=CHAT_BUCKET, Key=key,
                                    Body=payload.encode('utf-8'), ContentType='application/json')

    def recent_chat_keys(self, count):
        listing = self.chat_client.list_objects_v2(Bucket=CHAT_BUCKET, Prefix='messages/', MaxKeys=count)
        return [row['Key'] for row in listing.get('Contents', [])]

    def delete_chat_message(self, key):
        self.chat_client.delete_object(Bucket=CHAT_BUCKET, Key=key)

    def get_chat_message(self, key):
        body = self.chat_client.get_object(Bucket=CHAT_BUCKET, Key=key)['Body']
        try:
            return body.read().decode('utf-8')
        finally:
            body.close()

    def ensure_local_bucket(self, bucket):
        try:
            self.client.head_bucket(Bucket=bucket)
        except ClientError as exc:
            if exc.response['Error']['Code'] not in ('404', 'NoSuchBucket'):
                raise
            try:
                self.client.create_bucket(Bucket=bucket)
            except ClientError as create_exc:
                if create_exc.response['Error']['Code'] != 'BucketAlreadyOwnedByYou':
                    raise
    def initialize(self):
        self.ensure_local_bucket(self.bucket)
        if not self.s3 and self.bucket != CHAT_BUCKET:
            self.ensure_local_bucket(CHAT_BUCKET)
        # A dedicated, private application bucket; never expose direct anonymous reads.
        try:
            self.client.delete_bucket_policy(Bucket=self.bucket)
        except ClientError as exc:
            if exc.response['Error']['Code'] not in ('NoSuchBucketPolicy', 'NoSuchBucketPolicyError'):
                raise
        self.check_s3_buckets()

    def health(self):
        self.client.head_bucket(Bucket=self.bucket)
        self.check_s3_buckets()

    def put(self, key, path, mime):
        client, bucket = self.location(key)
        client.upload_file(str(path), bucket, key, ExtraArgs={'ContentType': mime})

    def get(self, key, byte_range=None):
        client, bucket = self.location(key)
        args = {'Bucket': bucket, 'Key': key}
        if byte_range:
            args['Range'] = byte_range
        return client.get_object(**args)

    def download_url(self, key, disposition):
        return self.signed_read_url(key, 900, {
            'ResponseContentDisposition': disposition,
            'ResponseCacheControl': 'private, no-store',
        })

    def preview_url(self, key, *, image=False):
        # Keep gallery URLs stable and allow short-lived caching in the viewer's browser.
        return self.signed_read_url(key, PREVIEW_URL_TTL_SECONDS, {
            'ResponseContentDisposition': 'inline',
            'ResponseCacheControl': 'private, max-age=300' if image else 'private, no-store',
        })

    def signed_read_url(self, key, lifetime, response_headers):
        if self.public_client is None or (self.s3 and not key.startswith(RAINYUN_PREFIX)):
            return None
        _, bucket = self.location(key)
        return self.public_client.generate_presigned_url('get_object', Params={
            'Bucket': bucket, 'Key': key, **response_headers,
        }, ExpiresIn=lifetime)

    def delete(self, key):
        client, bucket = self.location(key)
        client.delete_object(Bucket=bucket, Key=key)


IMAGE_TYPES = {'JPEG': 'image/jpeg', 'PNG': 'image/png', 'WEBP': 'image/webp', 'GIF': 'image/gif'}
MEDIA_MIMES = {'video/mp4', 'video/quicktime', 'video/webm', 'audio/mpeg',
    'audio/wav', 'audio/x-wav', 'audio/aac', 'audio/x-m4a', 'audio/mp4', 'audio/webm'}


def inspect_media(path: Path):
    """Determine type from actual bytes. SVG/HTML and fake extensions are rejected."""
    mime = magic.from_file(str(path), mime=True)
    thumb = path.with_suffix('.jpg')
    if mime.startswith('image/'):
        try:
            with Image.open(path) as picture:
                detected = IMAGE_TYPES.get(picture.format)
                if not detected:
                    raise ValueError('unsupported image')
                picture.verify()
            with Image.open(path) as picture:
                picture = ImageOps.exif_transpose(picture)
                picture.thumbnail((1000, 1000))
                thumb = path.with_suffix('.webp')
                picture.convert('RGBA' if 'A' in picture.getbands() or 'transparency' in picture.info else 'RGB').save(
                    thumb, 'WEBP', quality=80)
            return 'image', detected, thumb
        except (ValueError, OSError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
            raise HTTPException(415, '图片格式不支持或文件已损坏') from exc
    if mime not in MEDIA_MIMES:
        raise HTTPException(415, '仅支持 JPG、PNG、WebP、GIF、MP4、WebM、MOV、MP3、WAV、AAC、M4A')
    try:
        # No network protocols: hostile containers cannot ask ffprobe to fetch remote URLs.
        result = subprocess.run(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe',
            '-show_streams', '-of', 'json', str(path)], capture_output=True, timeout=30, check=True)
        streams = json.loads(result.stdout)['streams']
        video = any(s.get('codec_type') == 'video' and not s.get('disposition', {}).get('attached_pic') for s in streams)
        audio = any(s.get('codec_type') == 'audio' for s in streams)
        if not (video or audio):
            raise ValueError('no playable streams')
        if video:
            subprocess.run(['ffmpeg', '-v', 'error', '-protocol_whitelist', 'file,pipe', '-i', str(path),
                '-frames:v', '1', '-vf', 'scale=800:-2', '-y', str(thumb)],
                capture_output=True, timeout=30, check=True)
        if not video and mime == 'video/mp4':
            mime = 'audio/mp4'
        if not video and mime == 'video/webm':
            mime = 'audio/webm'
        return ('video' if video else 'audio'), mime, (thumb if thumb.exists() else None)
    except (subprocess.SubprocessError, ValueError, KeyError) as exc:
        raise HTTPException(415, '音视频文件无法识别或已损坏') from exc
