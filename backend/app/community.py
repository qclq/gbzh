"""Scoped member content and administrator moderation."""
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .archive import ARCHIVE_YEARS, check_archive
from .models import CommunityEntry, ContentRevision, Media, ModerationLog

Kind = Literal['message', 'danmaku', 'farewell', 'recommendation']
Zone = Literal['home', 'selection', 'column', 'media']
CommunityView = Literal['all', 'wall', 'danmaku']
PAGE_SIZE = 40


class EntryInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    kind: Kind
    zone: Zone
    year: int | None = None
    column: str | None = Field(None, max_length=40)
    media_id: str | None = Field(None, max_length=36)
    text: str = Field(min_length=1, max_length=800)
    playback_ms: int | None = Field(None, ge=0, le=2147483647, strict=True)


class AdminEntry(EntryInput):
    title: str = Field('', max_length=120)
    image_url: str = Field('', max_length=500)
    link_url: str = Field('', max_length=500)
    position: Literal['top', 'bottom'] = 'top'
    rank: int = Field(0, ge=0, le=10000)
    visible: bool = True
    featured: bool = False

    @field_validator('image_url', 'link_url')
    @classmethod
    def safe_url(cls, value):
        if value:
            try:
                url = urlsplit(value)
                if url.scheme != 'https' or not url.hostname or url.username or url.password:
                    raise ValueError
            except ValueError as exc:
                raise ValueError('请输入有效的 HTTPS 地址') from exc
        return value


def scope_key(zone, year=None, column=None, media_id=None):
    if zone == 'media' and media_id and year is None and column is None:
        return f'media:{media_id}'
    if media_id is not None:
        raise HTTPException(422, '无效的内容范围')
    if zone == 'home' and year is None and column is None:
        return 'home'
    if zone == 'selection' and year is not None and column is None:
        check_archive(year, '总', historical=True)
        return f'selection:{year}'
    if zone == 'column' and year is not None and column:
        check_archive(year, column, historical=True)
        return f'column:{year}:{column}'
    raise HTTPException(422, '无效的内容范围')


def entry_scope(db, body):
    scope = scope_key(body.zone, body.year, body.column, body.media_id)
    if (body.kind == 'recommendation' and body.zone != 'home'
            or body.kind == 'farewell' and body.zone != 'column'
            or body.zone == 'media' and body.kind != 'danmaku'):
        raise HTTPException(422, '该内容类型不支持此展示范围')
    if body.zone == 'media':
        media = db.get(Media, body.media_id, with_for_update=True)
        if media is None or media.year not in ARCHIVE_YEARS:
            raise HTTPException(404, '媒体不存在')
        if body.playback_ms is not None and media.type not in ('video', 'audio'):
            raise HTTPException(422, '只有视频和音频弹幕可以指定播放时间')
    elif body.playback_ms is not None:
        raise HTTPException(422, '只有视频和音频弹幕可以指定播放时间')
    return scope


def serialize(row):
    entry = {**{key: getattr(row, key) for key in ('id', 'kind', 'zone', 'year', 'column', 'text',
            'author', 'title', 'image_url', 'link_url', 'position', 'rank', 'visible', 'featured')},
            'created_at': row.created_at.isoformat(timespec='microseconds'),
            'media_id': row.scope.removeprefix('media:') if row.zone == 'media' else None}
    if row.zone == 'media':
        entry['playback_ms'] = row.playback_ms
    return entry


def cursor_key(value):
    try:
        rank, stamp, entry_id = value.split('|')
        rank, stamp = int(rank), datetime.fromisoformat(stamp)
        if not 0 <= rank <= 10000 or stamp.tzinfo is not None or not 1 <= len(entry_id) <= 36:
            raise ValueError
        return rank, stamp, entry_id
    except ValueError as exc:
        raise HTTPException(422, '无效的留言游标') from exc


def ranked(query):
    return query.order_by(CommunityEntry.rank, CommunityEntry.created_at.desc(), CommunityEntry.id.desc())


def entry_page(db, query, cursor):
    count = PAGE_SIZE + 1
    if cursor:
        rank, stamp, entry_id = cursor
        # Two index ranges keep deep pages cheap even when most rows share the same rank.
        tail = db.scalars(ranked(query.where(CommunityEntry.rank == rank,
            tuple_(CommunityEntry.created_at, CommunityEntry.id) < (stamp, entry_id))).limit(count)).all()
        if len(tail) == count:
            rows = tail
        else:
            rows = [*tail, *db.scalars(ranked(query.where(CommunityEntry.rank > rank)).limit(count - len(tail)))]
    else:
        rows = db.scalars(ranked(query).limit(count)).all()
    last = rows[PAGE_SIZE - 1] if len(rows) == count else None
    next_cursor = f'{last.rank}|{last.created_at.isoformat()}|{last.id}' if last else None
    return [serialize(row) for row in rows[:PAGE_SIZE]], next_cursor


def touch(db, scope):
    insert = sqlite_insert if db.bind.dialect.name == 'sqlite' else pg_insert
    db.execute(insert(ContentRevision).values(scope=scope, version=1).on_conflict_do_update(
        index_elements=[ContentRevision.scope], set_={'version': ContentRevision.version + 1}))


def install_community(app, database, current_user, admin_user, runtime):
    def publish(scopes, entry_id, kinds, featured=False):
        for scope in sorted(scopes):
            runtime.emit('community', entry_id, scope=scope, kinds=sorted(kinds), featured=featured and scope == 'home')

    archive_entries = select(CommunityEntry).where(
        CommunityEntry.year.is_(None) | CommunityEntry.year.in_(ARCHIVE_YEARS))
    visible = archive_entries.where(CommunityEntry.visible.is_(True))

    def featured_content(db):
        return [serialize(row) for row in db.scalars(ranked(visible.where(
            CommunityEntry.featured.is_(True), CommunityEntry.kind == 'message')).limit(20))]

    def read_content(db, scope, zone, fresh=False, cursor=None, view: CommunityView = 'all'):
        scoped = visible.where(CommunityEntry.scope == scope)
        if cursor:
            kind = 'danmaku' if zone == 'media' else 'message'
            entries, next_cursor = entry_page(db, scoped.where(CommunityEntry.kind == kind), cursor)
            return {'entries': entries, 'featured': [], 'next_cursor': next_cursor}

        def load():
            if zone == 'media':
                entries, next_cursor = entry_page(db, scoped.where(CommunityEntry.kind == 'danmaku'), None)
                return {'entries': entries, 'featured': [], 'next_cursor': next_cursor}
            if view == 'danmaku':
                kinds, entries, next_cursor = ('danmaku',), [], None
            else:
                extras = {'home': ('recommendation',), 'column': ('farewell',)}
                kinds = extras.get(zone, ())
                if view == 'all':
                    kinds = (*kinds, 'danmaku')
                entries, next_cursor = entry_page(db, scoped.where(CommunityEntry.kind == 'message'), None)
            for kind in kinds:
                limit = 20 if kind == 'danmaku' else PAGE_SIZE
                entries.extend(serialize(row) for row in db.scalars(ranked(
                    scoped.where(CommunityEntry.kind == kind)).limit(limit)))
            featured = featured_content(db) if zone == 'home' and view != 'danmaku' else []
            return {'entries': entries, 'featured': featured, 'next_cursor': next_cursor}

        if fresh:
            return load()
        revision = db.get(ContentRevision, scope)
        cache_scope = 'community:v4'
        return runtime.cache(f'{cache_scope}:{scope}:{view}', revision.version if revision else 0, load)

    def checked_scope(db, zone, year, column, media_id):
        scope = scope_key(zone, year, column, media_id)
        if zone == 'media':
            media = db.get(Media, media_id)
            if media is None or media.year not in ARCHIVE_YEARS:
                raise HTTPException(404, '媒体不存在')
        return scope

    @app.get('/api/community')
    def community(zone: Zone = 'home', year: int | None = None, column: str | None = None,
                  media_id: Annotated[str | None, Query(max_length=36)] = None, fresh: bool = False,
                  cursor: Annotated[str | None, Query(max_length=100)] = None, view: CommunityView = 'all',
                  user=Depends(current_user), db=Depends(database)):
        scope = checked_scope(db, zone, year, column, media_id)
        runtime.allow('community-read', user.id, 180)
        if cursor is not None and zone != 'media' and view == 'danmaku':
            raise HTTPException(422, '此范围不支持留言分页')
        return read_content(db, scope, zone, fresh, cursor_key(cursor) if cursor is not None else None, view)

    @app.get('/api/community/changes')
    def changes(id: Annotated[list[Annotated[str, Query(min_length=1, max_length=36)]], Query(min_length=1, max_length=32)],
                zone: Zone = 'home', year: int | None = None, column: str | None = None,
                media_id: Annotated[str | None, Query(max_length=36)] = None, include_featured: bool = False,
                user=Depends(current_user), db=Depends(database)):
        scope = checked_scope(db, zone, year, column, media_id)
        runtime.allow('community-read', user.id, 180)
        rows = db.scalars(visible.where(CommunityEntry.scope == scope, CommunityEntry.id.in_(id)))
        result = {'entries': [serialize(row) for row in rows]}
        if include_featured and zone == 'home':
            result['featured'] = featured_content(db)
        return result

    @app.post('/api/community', status_code=201)
    def post_entry(body: EntryInput, user=Depends(current_user), db=Depends(database)):
        if body.kind == 'recommendation':
            raise HTTPException(403, '推荐内容需要管理员维护')
        if body.kind == 'danmaku' and len(body.text) > 100:
            raise HTTPException(422, '弹幕最多 100 个字')
        runtime.allow('community-write', user.id, 10 if user.role == 'admin' else 5)
        scope = entry_scope(db, body)
        row = CommunityEntry(**body.model_dump(exclude={'media_id'}), scope=scope, author=user.name, user_id=user.id)
        db.add(row)
        touch(db, scope)
        db.commit()
        publish({scope}, row.id, {row.kind})
        return serialize(row)

    @app.get('/api/community/danmaku')
    def manageable_danmaku(zone: Zone = 'home', year: int | None = None, column: str | None = None,
                           media_id: Annotated[str | None, Query(max_length=36)] = None,
                           page: Annotated[int, Query(ge=0)] = 0,
                           user=Depends(current_user), db=Depends(database)):
        scope = checked_scope(db, zone, year, column, media_id)
        runtime.allow('community-read', user.id, 180)
        query = select(CommunityEntry).where(CommunityEntry.scope == scope, CommunityEntry.kind == 'danmaku')
        if user.role != 'admin':
            query = query.where(CommunityEntry.user_id == user.id)
        rows = db.scalars(ranked(query).offset(page * PAGE_SIZE).limit(PAGE_SIZE + 1)).all()
        return {'entries': [serialize(row) for row in rows[:PAGE_SIZE]], 'has_more': len(rows) > PAGE_SIZE}

    @app.delete('/api/community/danmaku/{entry_id}')
    def delete_danmaku(entry_id: str, user=Depends(current_user), db=Depends(database)):
        row = db.scalar(select(CommunityEntry).where(CommunityEntry.id == entry_id,
                        CommunityEntry.kind == 'danmaku').with_for_update())
        if not row:
            raise HTTPException(404, '弹幕不存在')
        if user.role != 'admin' and row.user_id != user.id:
            raise HTTPException(403, '只能删除自己的弹幕')
        return remove_entry(db, user, row)

    @app.get('/api/admin/community')
    def list_entries(kind: Kind | None = None, zone: Zone | None = None,
                     featured: bool | None = None, year: int | None = None, column: str | None = None,
                     offset: int = 0, user=Depends(admin_user), db=Depends(database)):
        filters = {'kind': kind, 'zone': zone, 'featured': featured, 'year': year, 'column': column}
        query = archive_entries.filter_by(**{key: value for key, value in filters.items() if value is not None})
        return [serialize(row) for row in db.scalars(query.order_by(
            CommunityEntry.created_at.desc(), CommunityEntry.id).offset(max(offset, 0)).limit(50))]

    def save(db, user, body, entry_id=None):
        scope = entry_scope(db, body)
        if body.featured and body.kind != 'message':
            raise HTTPException(422, '仅留言可以设置为精选')
        scopes = {scope}
        kinds = {body.kind}
        featured = body.featured
        row = None
        if entry_id:
            row = db.scalar(select(CommunityEntry).where(CommunityEntry.id == entry_id).with_for_update())
            if not row:
                raise HTTPException(404, '内容不存在')
            scopes.add(row.scope)
            kinds.add(row.kind)
            if row.featured:
                scopes.add('home')
                featured = True
        if body.kind == 'danmaku' and len(body.text) > 100 and (row is None or row.text != body.text):
            raise HTTPException(422, '弹幕最多 100 个字')
        if row is None:
            row = CommunityEntry(author=user.name, user_id=user.id)
            db.add(row)
        if body.featured:
            scopes.add('home')
        for key, value in body.model_dump(exclude={'media_id'}).items():
            setattr(row, key, value)
        row.scope = scope
        db.flush()
        db.add(ModerationLog(admin_id=user.id, action='edit' if entry_id else 'create', subject=row.id, scope=scope))
        for key in sorted(scopes):
            touch(db, key)
        db.commit()
        publish(scopes, row.id, kinds, featured)
        return serialize(row)

    @app.post('/api/admin/community', status_code=201)
    def create_entry(body: AdminEntry, user=Depends(admin_user), db=Depends(database)):
        return save(db, user, body)

    @app.put('/api/admin/community/{entry_id}')
    def update_entry(entry_id: str, body: AdminEntry, user=Depends(admin_user), db=Depends(database)):
        return save(db, user, body, entry_id)

    def remove_entry(db, user, row):
        entry_id = row.id
        featured = row.featured
        kind = row.kind
        scopes = {row.scope, 'home'} if featured else {row.scope}
        if user.role == 'admin':
            db.add(ModerationLog(admin_id=user.id, action='delete', subject=entry_id, scope=row.scope))
        db.delete(row)
        for scope in sorted(scopes):
            touch(db, scope)
        db.commit()
        publish(scopes, entry_id, {kind}, featured)
        return {'ok': True}

    @app.delete('/api/admin/community/{entry_id}')
    def delete_entry(entry_id: str, user=Depends(admin_user), db=Depends(database)):
        row = db.scalar(select(CommunityEntry).where(CommunityEntry.id == entry_id).with_for_update())
        if not row:
            raise HTTPException(404, '内容不存在')
        return remove_entry(db, user, row)

    return lambda db: read_content(db, 'home', 'home', view='wall')
