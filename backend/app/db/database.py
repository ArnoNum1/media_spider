"""Portable SQLite database setup using SQLAlchemy 2.x."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from sqlalchemy import Boolean, Engine, Float, Integer, String, Text, create_engine, event, select, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from backend.app.core.timezone import format_cst_iso


class Base(DeclarativeBase):
    """Base ORM declarative model."""


class SystemMeta(Base):
    """Minimal key-value metadata table for schema and startup tracking."""

    __tablename__ = "system_meta"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(255), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False)


class ExecutionRecord(Base):
    """Execution history table backing dashboard business metrics and records view."""

    __tablename__ = "execution_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plugin_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_url: Mapped[str] = mapped_column(Text, nullable=False)
    # Full JSON list of the original target URLs of the task (target_url keeps a short summary).
    target_urls: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", index=True)
    collected_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    log_file: Mapped[str | None] = mapped_column(String(255), nullable=True)
    export_file: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Columns restored from the original 20261126-1425 build; nullable and additive.
    script_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    script_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    params: Mapped[str | None] = mapped_column(Text, nullable=True)
    columns: Mapped[str | None] = mapped_column(Text, nullable=True)
    data: Mapped[str | None] = mapped_column(Text, nullable=True)
    logs: Mapped[str | None] = mapped_column(Text, nullable=True)
    row_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    started_at: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    finished_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)


class PlatformAccount(Base):
    """Platform login metadata persisted in SQLite (cookies live in shared Chrome profile)."""

    __tablename__ = "platform_accounts"

    platform_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    site_url: Mapped[str] = mapped_column(String(255), nullable=False)
    login_url: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="not_logged_in")
    last_login_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    last_login_display: Mapped[str | None] = mapped_column(String(32), nullable=True)
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False)


class Platform(Base):
    """Platform registry table (restored from the original 20261126-1425 build)."""

    __tablename__ = "platforms"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    login_url: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    logged_in: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_login_time: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False)


class Task(Base):
    """Collection task table (restored from the original 20261126-1425 build)."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    platform: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    task_type: Mapped[str] = mapped_column(String(64), nullable=False)
    keyword: Mapped[str | None] = mapped_column(String(255), nullable=True)
    target_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    max_items: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", index=True)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)
    started_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    completed_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    total_items: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    success_items: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_items: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class Item(Base):
    """Collected item table (restored from the original 20261126-1425 build)."""

    __tablename__ = "items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    platform: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    item_id: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    detail_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)


class Comment(Base):
    """Comment table (restored from the original 20261126-1425 build)."""

    __tablename__ = "comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    comment_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    user_avatar: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_level: Mapped[str | None] = mapped_column(String(64), nullable=True)
    post_time: Mapped[str | None] = mapped_column(String(64), nullable=True)
    like_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reply_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tags: Mapped[str | None] = mapped_column(Text, nullable=True)
    append_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)


class Reply(Base):
    """Reply table (restored from the original 20261126-1425 build)."""

    __tablename__ = "replies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_comment_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    reply_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    user_avatar: Mapped[str | None] = mapped_column(Text, nullable=True)
    post_time: Mapped[str | None] = mapped_column(String(64), nullable=True)
    like_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    extra_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)


DEFAULT_PLATFORMS: tuple[dict[str, str], ...] = (
    {
        "platform_key": "taobao",
        "name": "淘宝",
        "site_url": "https://www.taobao.com",
        "login_url": "https://www.taobao.com",
    },
    {
        "platform_key": "jd",
        "name": "京东",
        "site_url": "https://www.jd.com",
        "login_url": "https://www.jd.com",
    },
    {
        "platform_key": "xhs",
        "name": "小红书",
        "site_url": "https://www.xiaohongshu.com",
        "login_url": "https://www.xiaohongshu.com/login",
    },
)


class DatabaseManager:
    """Manages SQLite engine, sessions, and lifecycle metadata."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.engine: Engine = create_engine(
            f"sqlite:///{db_path.as_posix()}",
            connect_args={"check_same_thread": False, "timeout": 15},
            future=True,
        )
        event.listen(self.engine, "connect", self._configure_sqlite_connection)
        self.session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )

    @staticmethod
    def _configure_sqlite_connection(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.execute("PRAGMA busy_timeout=5000;")
        finally:
            cursor.close()

    def init_db(
        self,
        app_version: str,
        platform_seeds: Sequence[dict[str, Any]] | None = None,
    ) -> None:
        """Create tables if absent, seed default platforms, and record startup timestamp."""
        Base.metadata.create_all(self.engine)
        self._ensure_restored_columns()
        now_iso = format_cst_iso()
        with self.session_factory() as session:
            self._upsert_meta(session, "schema_version", "2", now_iso)
            self._upsert_meta(session, "app_version", app_version, now_iso)
            self._upsert_meta(session, "last_started_at", now_iso, now_iso)
            for item in DEFAULT_PLATFORMS:
                existing = session.scalar(
                    select(PlatformAccount).where(
                        PlatformAccount.platform_key == item["platform_key"]
                    )
                )
                if existing is None:
                    session.add(
                        PlatformAccount(
                            platform_key=item["platform_key"],
                            name=item["name"],
                            site_url=item["site_url"],
                            login_url=item["login_url"],
                            status="not_logged_in",
                            last_login_at=None,
                            last_login_display=None,
                            updated_at=now_iso,
                        )
                    )
            for item in platform_seeds or []:
                name = str(item.get("name") or "").strip()
                if not name:
                    continue
                existing = session.scalar(select(Platform).where(Platform.name == name))
                if existing is None:
                    session.add(
                        Platform(
                            name=name,
                            login_url=str(item.get("login_url") or ""),
                            description=item.get("description"),
                            logged_in=False,
                            last_login_time=None,
                            created_at=now_iso,
                            updated_at=now_iso,
                        )
                    )
            session.commit()

    def _ensure_restored_columns(self) -> None:
        """Add restored columns to pre-existing tables (SQLite cannot ALTER IF NOT EXISTS)."""
        additions = {
            "execution_records": (
                ("script_name", "VARCHAR(128)"),
                ("script_path", "TEXT"),
                ("params", "TEXT"),
                ("columns", "TEXT"),
                ("data", "TEXT"),
                ("logs", "TEXT"),
                ("row_count", "INTEGER"),
                ("duration", "FLOAT"),
                ("target_urls", "TEXT"),
            ),
        }
        with self.engine.begin() as conn:
            for table, columns in additions.items():
                existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
                if not existing:
                    continue
                for column, ddl in columns:
                    if column in existing:
                        continue
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))

    @staticmethod
    def _upsert_meta(session: Session, key: str, value: str, updated_at: str) -> None:
        existing = session.scalar(select(SystemMeta).where(SystemMeta.key == key))
        if existing is None:
            session.add(SystemMeta(key=key, value=value, updated_at=updated_at))
        else:
            existing.value = value
            existing.updated_at = updated_at

    def check_health(self) -> bool:
        """Verify SQLite connectivity with a lightweight SELECT 1 query."""
        try:
            with self.engine.connect() as conn:
                result = conn.execute(text("SELECT 1")).scalar()
                return result == 1
        except Exception:
            return False

    def dispose(self) -> None:
        """Release all pooled SQLite connections."""
        self.engine.dispose()
