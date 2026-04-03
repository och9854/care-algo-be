from sqlalchemy import text
from sqlmodel import SQLModel, Session, create_engine
from app.core.config import settings

# psycopg3 requires postgresql+psycopg:// prefix
# strip channel_binding param which SQLAlchemy doesn't support natively
_url = settings.DATABASE_URL.replace("postgresql://", "postgresql+psycopg://")
_url = _url.split("&channel_binding")[0].split("?channel_binding")[0]

engine = create_engine(_url, connect_args={"sslmode": "require"})


def create_db_and_tables():
    SQLModel.metadata.create_all(engine)
    # Lightweight forward-compatible schema patch for existing dev DB.
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS child_channels
                ADD COLUMN IF NOT EXISTS youtube_subscription_id VARCHAR;
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS channels
                ADD COLUMN IF NOT EXISTS view_count BIGINT;
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS channels
                ALTER COLUMN view_count TYPE BIGINT USING view_count::BIGINT;
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS channels
                ADD COLUMN IF NOT EXISTS country VARCHAR;
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS channels
                ADD COLUMN IF NOT EXISTS kids BOOLEAN;
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE IF EXISTS channels
                ADD COLUMN IF NOT EXISTS meta_fetched_at TIMESTAMP;
                """
            )
        )


def get_session():
    with Session(engine) as session:
        yield session
