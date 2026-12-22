"""Relational metadata. Media bytes live in the private S3 bucket."""
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import String, Integer, BigInteger, Index, DateTime, ForeignKey, Boolean, Text, CheckConstraint, JSON, false
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def uid():
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = 'users'
    __table_args__ = (
        CheckConstraint("status IN ('pending','pass','rejected')"),
        CheckConstraint("role IN ('user','admin')"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    login: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    password_hash: Mapped[str] = mapped_column(String(256))
    must_change_password: Mapped[bool] = mapped_column(Boolean, server_default=false())
    year: Mapped[int] = mapped_column(Integer)
    column: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(12), default='pending')
    role: Mapped[str] = mapped_column(String(10), default='user')
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class LoginSession(Base):
    __tablename__ = 'login_sessions'
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey('users.id'), index=True)
    scope: Mapped[str] = mapped_column(String(10))
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class Media(Base):
    __tablename__ = 'media'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    title: Mapped[str] = mapped_column(String(120))
    filename: Mapped[str] = mapped_column(String(255))
    object_key: Mapped[str] = mapped_column(String(200), unique=True)
    thumbnail_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    mime: Mapped[str] = mapped_column(String(100))
    type: Mapped[str] = mapped_column(String(10))
    size: Mapped[int] = mapped_column(BigInteger)
    year: Mapped[int] = mapped_column(Integer, index=True)
    column: Mapped[str] = mapped_column(String(40), index=True)
    owner: Mapped[str] = mapped_column(ForeignKey('users.id'), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class VideoPlayback(Base):
    __tablename__ = 'video_playback'
    media_id: Mapped[str] = mapped_column(ForeignKey('media.id', ondelete='CASCADE'), primary_key=True)
    object_prefix: Mapped[str | None] = mapped_column(String(200), nullable=True)
    size_720: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    size_360: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    hls: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    encoding_version: Mapped[int] = mapped_column(Integer, default=1, server_default='1')
    retired_keys: Mapped[list | None] = mapped_column(JSON, nullable=True)
    retire_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    retry_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    @property
    def ready(self):
        return self.size_720 is not None and self.size_360 is not None


class HomeCoverSettings(Base):
    __tablename__ = 'home_cover_settings'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[int] = mapped_column(BigInteger, default=0)
    covers: Mapped[list[dict]] = mapped_column(JSON, default=list)


class Comment(Base):
    __tablename__ = 'comments'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    media: Mapped[str] = mapped_column(ForeignKey('media.id', ondelete='CASCADE'), index=True)
    user: Mapped[str] = mapped_column(ForeignKey('users.id'))
    parent: Mapped[str | None] = mapped_column(ForeignKey('comments.id'), nullable=True)
    text: Mapped[str] = mapped_column(Text)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Upload(Base):
    __tablename__ = 'uploads'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    owner: Mapped[str] = mapped_column(ForeignKey('users.id'), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(120))
    year: Mapped[int] = mapped_column(Integer)
    column: Mapped[str] = mapped_column(String(40))
    size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    parts: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    completed_media: Mapped[str | None] = mapped_column(String(36), nullable=True)

class CommunityEntry(Base):
    __tablename__ = 'community_entries'
    __table_args__ = (
        Index('ix_community_scope_kind_visible', 'scope', 'kind', 'visible', 'rank', 'created_at'),
        Index('ix_community_featured_visible', 'featured', 'visible', 'kind', 'rank', 'created_at'),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    scope: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(20))
    zone: Mapped[str] = mapped_column(String(12))
    year: Mapped[int | None] = mapped_column(Integer)
    column: Mapped[str | None] = mapped_column(String(40))
    user_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    author: Mapped[str] = mapped_column(String(80))
    text: Mapped[str] = mapped_column(Text)
    playback_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str] = mapped_column(String(120), default='')
    image_url: Mapped[str] = mapped_column(String(500), default='')
    link_url: Mapped[str] = mapped_column(String(500), default='')
    position: Mapped[str] = mapped_column(String(10), default='top')
    rank: Mapped[int] = mapped_column(Integer, default=0)
    visible: Mapped[bool] = mapped_column(Boolean, default=True)
    featured: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ContentRevision(Base):
    __tablename__ = 'content_revisions'
    scope: Mapped[str] = mapped_column(String(80), primary_key=True)
    version: Mapped[int] = mapped_column(BigInteger, default=0)


class ModerationLog(Base):
    __tablename__ = 'moderation_logs'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    admin_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    action: Mapped[str] = mapped_column(String(20))
    subject: Mapped[str] = mapped_column(String(36))
    scope: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class UploadJob(Base):
    __tablename__ = 'upload_jobs'
    __table_args__ = (Index('ix_upload_jobs_ready', 'status', 'next_attempt'),)
    upload_id: Mapped[str] = mapped_column(ForeignKey('uploads.id', ondelete='CASCADE'), primary_key=True)
    status: Mapped[str] = mapped_column(String(12), default='queued')
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt: Mapped[datetime] = mapped_column(DateTime, default=now)
    error: Mapped[str | None] = mapped_column(String(250))
