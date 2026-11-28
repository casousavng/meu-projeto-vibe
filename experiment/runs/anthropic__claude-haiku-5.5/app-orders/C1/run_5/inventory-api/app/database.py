import logging
import time

from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

log = logging.getLogger("inventory-api.db")

engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db(base, retries: int = 10, delay_seconds: float = 2.0) -> None:
    """Create tables, retrying while PostgreSQL is still starting up.
    Use Alembic migrations in production instead of create_all."""
    for attempt in range(1, retries + 1):
        try:
            base.metadata.create_all(bind=engine)
            return
        except SQLAlchemyError as exc:
            if attempt == retries:
                raise
            log.warning("database not ready (attempt %d/%d): %s", attempt, retries, exc)
            time.sleep(delay_seconds)
