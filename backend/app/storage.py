import json
import subprocess
from pathlib import Path
from urllib.parse import urlsplit
import boto3
import magic
from botocore.config import Config
from botocore.exceptions import ClientError
from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError


class Storage:
    def __init__(self, endpoint, access_key, secret_key, bucket, *, public_endpoint='',
                 region='us-east-1', addressing_style='path'):
        self.bucket = bucket
        config = Config(signature_version='s3v4', s3={'addressing_style': addressing_style},
            connect_timeout=5, read_timeout=30, max_pool_connections=32, retries={'max_attempts': 3})

        def client(url):
            return boto3.client('s3', endpoint_url=url, aws_access_key_id=access_key,
                aws_secret_access_key=secret_key, region_name=region, config=config)

        if public_endpoint:
            address = urlsplit(public_endpoint)
            if (address.scheme != 'https' or not address.hostname or address.username is not None
                    or address.query or address.fragment):
                raise ValueError('MINIO_PUBLIC_ENDPOINT must be a public HTTPS S3 endpoint')
        self.client = client(endpoint)
        self.public_client = client(public_endpoint) if public_endpoint else None

    def initialize(self):
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError as exc:
            if exc.response['Error']['Code'] not in ('404', 'NoSuchBucket'):
                raise
            try:
                self.client.create_bucket(Bucket=self.bucket)
            except ClientError as create_exc:
                if create_exc.response['Error']['Code'] != 'BucketAlreadyOwnedByYou':
                    raise
        # A dedicated, private application bucket; never expose direct anonymous reads.
        try:
            self.client.delete_bucket_policy(Bucket=self.bucket)
        except ClientError as exc:
            if exc.response['Error']['Code'] not in ('NoSuchBucketPolicy', 'NoSuchBucketPolicyError'):
                raise

    def health(self):
        self.client.head_bucket(Bucket=self.bucket)

    def put(self, key, path, mime):
        self.client.upload_file(str(path), self.bucket, key, ExtraArgs={'ContentType': mime})

    def get(self, key, byte_range=None):
        args = {'Bucket': self.bucket, 'Key': key}
        if byte_range:
            args['Range'] = byte_range
        return self.client.get_object(**args)

    def download_url(self, key, disposition):
        return self.public_client.generate_presigned_url('get_object', Params={
            'Bucket': self.bucket, 'Key': key, 'ResponseContentDisposition': disposition,
            'ResponseCacheControl': 'private, no-store',
        }, ExpiresIn=900)

    def delete(self, key):
        self.client.delete_object(Bucket=self.bucket, Key=key)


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
                picture.thumbnail((1000, 1000))
                picture.convert('RGB').save(thumb, 'JPEG', quality=85)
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
