"""SQLAlchemy engine, session factory, and declarative base.

Sync SQLAlchemy 2.0: FastAPI runs sync route handlers in a threadpool, so a sync
Session is the simplest correct choice for Phase 1 (chat is synchronous request/
response — no background jobs).
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from obelisk_api.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


def make_engine(database_url: str) -> Engine:
    """Engine for the application's database.

    SQLite (local dev / E2E) is a single file; allow cross-thread use so it works under
    FastAPI's threadpool. pool_pre_ping avoids stale connections after Postgres idle
    timeouts. hide_parameters: a failed statement must not print its values (chat text,
    emails) into logs and error reports."""
    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    return create_engine(
        database_url,
        pool_pre_ping=True,
        future=True,
        connect_args=connect_args,
        hide_parameters=True,
    )


engine = make_engine(get_settings().database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


def get_db() -> Iterator[Session]:
    """FastAPI dependency yielding a scoped session, committed/rolled back per request."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
