"""Scoped member content and administrator moderation."""
from typing import Literal
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .archive import check_archive
from .models import CommunityEntry, ContentRevision, ModerationLog

Kind = Literal['message', 'danmaku', 'farewell', 'recommendation']


class EntryInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    kind: Kind
    zone: Literal['home', 'selection', 'column']
    year: int | None = None
    column: str | None = Field(None, max_length=40)
    text: str = Field(min_length=1, max_length=800)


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


def scope_key(zone, year=None, column=None):
    if zone == 'home' and year is None and column is None:
        return 'home'
    if zone == 'selection' and year is not None and column is None:
        check_archive(year, '总', historical=True)
        return f'selection:{year}'
    if zone == 'column' and year is not None and column:
        check_archive(year, column, historical=True)
        return f'column:{year}:{column}'
    raise HTTPException(422, '无效的内容范围')


def entry_scope(body):
    scope = scope_key(body.zone, body.year, body.column)
    if (body.kind in ('recommendation', 'danmaku') and body.zone != 'home'
            or body.kind == 'farewell' and body.zone != 'column'):
        raise HTTPException(422, '该内容类型不支持此展示范围')
    return scope


def serialize(row):
    return {key: getattr(row, key) for key in ('id', 'kind', 'zone', 'year', 'column', 'text',
            'author', 'title', 'image_url', 'link_url', 'position', 'rank', 'visible', 'featured')}


def touch(db, scope):
    insert = sqlite_insert if db.bind.dialect.name == 'sqlite' else pg_insert
    db.execute(insert(ContentRevision).values(scope=scope, version=1).on_conflict_do_update(
        index_elements=[ContentRevision.scope], set_={'version': ContentRevision.version + 1}))


def install_community(app, database, current_user, admin_user, runtime):
    def publish(scopes, entry_id):
        for scope in sorted(scopes):
            runtime.emit('community', entry_id, scope=scope)

    def read_content(db, scope, zone, fresh=False):
        revision = db.get(ContentRevision, scope)

        def load():
            query = select(CommunityEntry).where(CommunityEntry.visible.is_(True))
            scoped = query.where(CommunityEntry.scope == scope)
            entries = []
            kinds = ('message', 'recommendation', 'danmaku') if zone == 'home' else (
                ('message', 'farewell') if zone == 'column' else ('message',))
            for kind in kinds:
                entries.extend(serialize(row) for row in db.scalars(scoped.where(CommunityEntry.kind == kind)
                    .order_by(CommunityEntry.rank, CommunityEntry.created_at.desc()).limit(40)))
            featured = []
            if zone == 'home':
                featured = [serialize(row) for row in db.scalars(query.where(
                    CommunityEntry.featured.is_(True), CommunityEntry.kind == 'message')
                    .order_by(CommunityEntry.rank, CommunityEntry.created_at.desc()).limit(20))]
            return {'entries': entries, 'featured': featured}

        return load() if fresh else runtime.cache(scope, revision.version if revision else 0, load)

    @app.get('/api/community')
    def community(zone: Literal['home', 'selection', 'column'] = 'home', year: int | None = None,
                  column: str | None = None, fresh: bool = False,
                  user=Depends(current_user), db=Depends(database)):
        scope = scope_key(zone, year, column)
        runtime.allow('community-read', user.id, 180)
        return read_content(db, scope, zone, fresh)

    @app.post('/api/community', status_code=201)
    def post_entry(body: EntryInput, user=Depends(current_user), db=Depends(database)):
        if body.kind == 'recommendation':
            raise HTTPException(403, '推荐内容需要管理员维护')
        runtime.allow('community-write', user.id, 10 if user.role == 'admin' else 5)
        scope = entry_scope(body)
        row = CommunityEntry(**body.model_dump(), scope=scope, author=user.name, user_id=user.id)
        db.add(row)
        touch(db, scope)
        db.commit()
        publish({scope}, row.id)
        return serialize(row)

    @app.get('/api/admin/community')
    def list_entries(kind: Kind | None = None, zone: Literal['home', 'selection', 'column'] | None = None,
                     featured: bool | None = None, year: int | None = None, column: str | None = None,
                     offset: int = 0, user=Depends(admin_user), db=Depends(database)):
        filters = {'kind': kind, 'zone': zone, 'featured': featured, 'year': year, 'column': column}
        query = select(CommunityEntry).filter_by(**{key: value for key, value in filters.items() if value is not None})
        return [serialize(row) for row in db.scalars(query.order_by(
            CommunityEntry.created_at.desc(), CommunityEntry.id).offset(max(offset, 0)).limit(50))]

    def save(db, user, body, entry_id=None):
        scope = entry_scope(body)
        if body.featured and body.kind != 'message':
            raise HTTPException(422, '仅留言可以设置为精选')
        scopes = {scope}
        row = None
        if entry_id:
            row = db.scalar(select(CommunityEntry).where(CommunityEntry.id == entry_id).with_for_update())
            if not row:
                raise HTTPException(404, '内容不存在')
            scopes.add(row.scope)
            if row.featured:
                scopes.add('home')
        else:
            row = CommunityEntry(author=user.name, user_id=user.id)
            db.add(row)
        if body.featured:
            scopes.add('home')
        for key, value in body.model_dump().items():
            setattr(row, key, value)
        row.scope = scope
        db.flush()
        db.add(ModerationLog(admin_id=user.id, action='edit' if entry_id else 'create', subject=row.id, scope=scope))
        for key in sorted(scopes):
            touch(db, key)
        db.commit()
        publish(scopes, row.id)
        return serialize(row)

    @app.post('/api/admin/community', status_code=201)
    def create_entry(body: AdminEntry, user=Depends(admin_user), db=Depends(database)):
        return save(db, user, body)

    @app.put('/api/admin/community/{entry_id}')
    def update_entry(entry_id: str, body: AdminEntry, user=Depends(admin_user), db=Depends(database)):
        return save(db, user, body, entry_id)

    @app.delete('/api/admin/community/{entry_id}')
    def delete_entry(entry_id: str, user=Depends(admin_user), db=Depends(database)):
        row = db.scalar(select(CommunityEntry).where(CommunityEntry.id == entry_id).with_for_update())
        if not row:
            raise HTTPException(404, '内容不存在')
        scopes = {row.scope, 'home'} if row.featured else {row.scope}
        db.add(ModerationLog(admin_id=user.id, action='delete', subject=row.id, scope=row.scope))
        db.delete(row)
        for scope in sorted(scopes):
            touch(db, scope)
        db.commit()
        publish(scopes, entry_id)
        return {'ok': True}

    return lambda db: read_content(db, 'home', 'home')
