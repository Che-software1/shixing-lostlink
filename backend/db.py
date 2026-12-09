"""Postgres 模型。启事、账号、消息都在这里，不在某台手机本地。"""
from __future__ import annotations

import os
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+psycopg://shixing:shixing@127.0.0.1:5432/shixing",
)
# 有的托管平台给的是 postgres://，SQLAlchemy 需要带驱动名
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len("postgres://"):]

engine = create_engine(DATABASE_URL, pool_pre_ping=True, hide_parameters=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    nickname: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    # Keep registration data separate from publishable aliases and claim contacts.
    real_name: Mapped[str | None] = mapped_column(String(50))
    student_id: Mapped[str | None] = mapped_column(String(24), index=True, unique=True)
    phone: Mapped[str | None] = mapped_column(String(16))
    qq: Mapped[str | None] = mapped_column(String(12))
    password_hash: Mapped[str] = mapped_column(String(200))
    contact: Mapped[str] = mapped_column(String(80), default="")
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class SessionToken(Base):
    __tablename__ = "sessions"
    token: Mapped[str] = mapped_column(String(80), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    user: Mapped[User] = relationship()


class Item(Base):
    __tablename__ = "items"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10), index=True)
    category: Mapped[str] = mapped_column(String(40))
    category_cn: Mapped[str] = mapped_column(String(40), default="")
    color: Mapped[str] = mapped_column(String(20), default="")
    title: Mapped[str] = mapped_column(String(80))
    desc: Mapped[str] = mapped_column(Text, default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    place: Mapped[str] = mapped_column(String(120), default="")
    spot: Mapped[str] = mapped_column(String(80), default="")
    verify_question: Mapped[str] = mapped_column(Text, default="")
    when_label: Mapped[str] = mapped_column(String(20), default="")
    time: Mapped[str] = mapped_column(String(32), default="")
    image: Mapped[str] = mapped_column(String(200), default="")
    contact: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(20), default="open", index=True)
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    demo: Mapped[bool] = mapped_column(Boolean, default=False)
    demo_hint: Mapped[str] = mapped_column(String(200), default="")
    display_name: Mapped[str] = mapped_column(String(40), default="")
    img_vec: Mapped[str] = mapped_column(Text, default="")
    txt_vec: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    owner: Mapped[User] = relationship()


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    item_id: Mapped[str] = mapped_column(String(40))
    match_item_id: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(Text, default="")
    score: Mapped[float] = mapped_column(Float, default=0)
    read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class Claim(Base):
    __tablename__ = "claims"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    item_id: Mapped[str] = mapped_column(String(40), index=True)
    claimer_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    answer: Mapped[str] = mapped_column(Text, default="")
    match_item_id: Mapped[str] = mapped_column(String(40), default="")
    score: Mapped[float] = mapped_column(Float, default=0)
    status: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    claimer: Mapped[User] = relationship()


class QqReveal(Base):
    """谁在什么时候查看了哪条启事的 QQ。用于每小时条数限制。"""
    __tablename__ = "qq_reveals"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    viewer_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    item_id: Mapped[str] = mapped_column(String(40), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)


def _add_column(conn, table: str, column: str, ddl: str, existing: set[str]) -> None:
    from sqlalchemy import text
    if column in existing:
        return
    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {ddl}"))


def migrate_schema() -> None:
    """给已有库加列，不删数据、不重建表。"""
    from sqlalchemy import inspect, text
    insp = inspect(engine)
    if not insp.has_table("users"):
        return
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            conn.execute(text("ALTER TABLE items ADD COLUMN IF NOT EXISTS img_vec TEXT DEFAULT ''"))
            conn.execute(text("ALTER TABLE items ADD COLUMN IF NOT EXISTS txt_vec TEXT DEFAULT ''"))
            conn.execute(text("ALTER TABLE items ADD COLUMN IF NOT EXISTS verify_question TEXT DEFAULT ''"))
            conn.execute(text("ALTER TABLE items ADD COLUMN IF NOT EXISTS when_label VARCHAR(20) DEFAULT ''"))
            conn.execute(text("ALTER TABLE items ALTER COLUMN place TYPE VARCHAR(120)"))
            conn.execute(text("ALTER TABLE items ALTER COLUMN spot TYPE VARCHAR(80)"))
            conn.execute(text("ALTER TABLE claims ADD COLUMN IF NOT EXISTS match_item_id VARCHAR(40) DEFAULT ''"))
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_admin BOOLEAN DEFAULT FALSE"))
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS real_name VARCHAR(50)"))
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS student_id VARCHAR(24)"))
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS phone VARCHAR(16)"))
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS qq VARCHAR(12)"))
        else:
            tables = {
                "items": {c["name"] for c in insp.get_columns("items")} if insp.has_table("items") else set(),
                "users": {c["name"] for c in insp.get_columns("users")},
                "claims": {c["name"] for c in insp.get_columns("claims")} if insp.has_table("claims") else set(),
            }
            _add_column(conn, "items", "img_vec", "img_vec TEXT DEFAULT ''", tables["items"])
            _add_column(conn, "items", "txt_vec", "txt_vec TEXT DEFAULT ''", tables["items"])
            _add_column(conn, "items", "verify_question", "verify_question TEXT DEFAULT ''", tables["items"])
            _add_column(conn, "items", "when_label", "when_label VARCHAR(20) DEFAULT ''", tables["items"])
            _add_column(conn, "claims", "match_item_id", "match_item_id VARCHAR(40) DEFAULT ''", tables["claims"])
            _add_column(conn, "users", "is_admin", "is_admin BOOLEAN DEFAULT 0", tables["users"])
            _add_column(conn, "users", "real_name", "real_name VARCHAR(50)", tables["users"])
            _add_column(conn, "users", "student_id", "student_id VARCHAR(24)", tables["users"])
            _add_column(conn, "users", "phone", "phone VARCHAR(16)", tables["users"])
            _add_column(conn, "users", "qq", "qq VARCHAR(12)", tables["users"])
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_student_id ON users (student_id)"))
        conn.execute(text("UPDATE users SET is_admin = FALSE WHERE is_admin IS NULL"))
        conn.execute(text("UPDATE items SET verify_question = '' WHERE verify_question IS NULL"))
        conn.execute(text("UPDATE items SET when_label = '' WHERE when_label IS NULL"))
        conn.execute(text("UPDATE claims SET match_item_id = '' WHERE match_item_id IS NULL"))


def init_db() -> None:
    Base.metadata.create_all(engine)
    migrate_schema()

