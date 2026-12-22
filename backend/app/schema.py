from sqlalchemy import inspect, insert, select, text

from .models import Base, HomeCoverSettings


def initialize_database(engine, configure):
    with engine.begin() as connection:
        if engine.dialect.name == 'postgresql':
            # Serialize DDL and administrator account setup across API replicas.
            connection.execute(text("SELECT pg_advisory_xact_lock(70432601)"))
            connection.execute(text("SET LOCAL lock_timeout = '15s'"))
        Base.metadata.create_all(connection)
        if not any(column['name'] == 'must_change_password' for column in inspect(connection).get_columns('users')):
            connection.execute(text('ALTER TABLE users ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT FALSE'))
        if connection.scalar(select(HomeCoverSettings.id).where(HomeCoverSettings.id == 1)) is None:
            connection.execute(insert(HomeCoverSettings).values(id=1, version=0, covers=[]))
        if not any(column['name'] == 'playback_ms' for column in inspect(connection).get_columns('community_entries')):
            connection.execute(text('ALTER TABLE community_entries ADD COLUMN playback_ms INTEGER'))
        playback_columns = {column['name'] for column in inspect(connection).get_columns('video_playback')}
        if 'object_prefix' not in playback_columns:
            connection.execute(text('ALTER TABLE video_playback ADD COLUMN object_prefix VARCHAR(200)'))
        if 'hls' not in playback_columns:
            connection.execute(text('ALTER TABLE video_playback ADD COLUMN hls JSON'))
        if 'encoding_version' not in playback_columns:
            connection.execute(text('ALTER TABLE video_playback ADD COLUMN encoding_version INTEGER NOT NULL DEFAULT 1'))
            connection.execute(text('UPDATE video_playback SET attempts = 0, retry_at = CURRENT_TIMESTAMP'))
        if 'retired_keys' not in playback_columns:
            connection.execute(text('ALTER TABLE video_playback ADD COLUMN retired_keys JSON'))
        if 'retire_at' not in playback_columns:
            connection.execute(text('ALTER TABLE video_playback ADD COLUMN retire_at TIMESTAMP'))
        if engine.dialect.name == 'postgresql':
            for table in ('uploads', 'media'):
                dtype = connection.scalar(text("""
                    SELECT data_type FROM information_schema.columns
                    WHERE table_schema=current_schema() AND table_name=:table AND column_name='size'
                """), {'table': table})
                if dtype == 'integer':
                    connection.execute(text(f'ALTER TABLE {table} ALTER COLUMN size TYPE BIGINT'))
            for ddl in (
                'CREATE INDEX IF NOT EXISTS ix_media_archive_date ON media (year, "column", created_at DESC)',
                'CREATE INDEX IF NOT EXISTS ix_comments_media_date ON comments (media, created_at)',
            ):
                connection.execute(text(ddl))
        connection.execute(text(
            'CREATE INDEX IF NOT EXISTS ix_community_wall_cursor ON community_entries '
            '(scope, kind, visible, rank, created_at DESC, id DESC)'))
        configure(connection)
