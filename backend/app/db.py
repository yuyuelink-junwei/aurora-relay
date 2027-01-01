import secrets
import os
from pathlib import Path

from sqlalchemy import (
    Boolean, Column, DateTime, ForeignKey, Integer, String, Text, create_engine, func, event,
)
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import get_settings

settings = get_settings()
DATA_DIR = Path(settings.data_dir)
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "aurora.db"

engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False, "timeout": 15},
    pool_pre_ping=True,
)


@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_connection, _record):
    cur = dbapi_connection.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def utcnow():
    return __import__("datetime").datetime.now(__import__("datetime").timezone.utc)


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    email = Column(String(128), unique=True, nullable=True, index=True)
    password_hash = Column(String(256), nullable=False)
    is_admin = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    # Step B: account binding token (encrypted at rest; see app.binding)
    bind_token_enc = Column(Text, nullable=True)
    bind_token_created_at = Column(DateTime(timezone=True), nullable=True)


class PairNonce(Base):
    """One-time claim nonces (replay protection for signed claims)."""
    __tablename__ = "pair_nonces"
    nonce = Column(String(64), primary_key=True)
    device_id = Column(String(64), nullable=False, index=True)
    owner = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=True)
    used = Column(Boolean, default=True, nullable=False)


# Extra columns on existing tables (Step B)
_USER_NEW_COLUMNS = {
    "bind_token_enc": "TEXT",
    "bind_token_created_at": "DATETIME",
}


class Device(Base):
    __tablename__ = "devices"
    id = Column(String(64), primary_key=True)                # hardware id, e.g. esp32-1a2b3c4d
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(64), nullable=False, default="我的继电器")
    model = Column(String(32), default="ESP32-Relay1")
    fw = Column(String(24), default="1.0.0")
    token = Column(String(64), unique=True, nullable=False, index=True)  # per-device pairing secret
    pairing_code = Column(String(16), default="")
    mqtt_user = Column(String(48), unique=True, nullable=False)
    mqtt_pass = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    # live / reported state mirrors what the device publishes on MQTT
    online = Column(Boolean, default=False)
    relay = Column(Boolean, default=False)
    desired = Column(Boolean, default=False)
    mode = Column(String(16), default="toggle")               # toggle | momentary
    pulse_ms = Column(Integer, default=1000)
    last_state_json = Column(Text, default="{}")
    ha_discovery_published = Column(Boolean, default=False)
    # Multi-channel (Step A): channels_json is a JSON list of
    #   {"ch":1,"relay":false,"desired":false,"mode":"toggle","pulse_ms":1000}
    # channel_count is reported by the device (defaults to 1 for legacy devices).
    channel_count = Column(Integer, default=1)
    channels_json = Column(Text, default="[]")
    channel_names_json = Column(Text, default="{}")


# Columns added after the initial schema; ensure_existing_schema() adds them in
# place on already deployed SQLite databases without touching existing rows.
_DEVICE_NEW_COLUMNS = {
    "channel_count": "INTEGER DEFAULT 1",
    "channels_json": "TEXT DEFAULT '[]'",
    "channel_names_json": "TEXT DEFAULT '{}'",
}


def ensure_schema():
    """Idempotent in-place schema upgrade for existing databases."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    tables = inspector.get_table_names()
    if "devices" in tables:
        existing = {c["name"] for c in inspector.get_columns("devices")}
        with engine.begin() as conn:
            for name, ddl in _DEVICE_NEW_COLUMNS.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE devices ADD COLUMN {name} {ddl}"))
    if "users" in tables:
        existing = {c["name"] for c in inspector.get_columns("users")}
        with engine.begin() as conn:
            for name, ddl in _USER_NEW_COLUMNS.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE users ADD COLUMN {name} {ddl}"))
    if "devices" not in tables:
        return
    # Backfill metadata for legacy single-channel rows.
    with engine.begin() as conn:
        conn.execute(text("UPDATE devices SET channel_count = 1 WHERE channel_count IS NULL OR channel_count < 1"))
        conn.execute(text("UPDATE devices SET channels_json = '[]' WHERE channels_json IS NULL OR channels_json = ''"))
        conn.execute(text("UPDATE devices SET channel_names_json = '{}' WHERE channel_names_json IS NULL OR channel_names_json = ''"))


class EventLog(Base):
    __tablename__ = "event_logs"
    id = Column(Integer, primary_key=True)
    device_id = Column(String(64), nullable=True, index=True)
    user_id = Column(Integer, nullable=True)
    action = Column(String(48), nullable=False)
    detail = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


def init_db():
    Base.metadata.create_all(engine)
    ensure_schema()


def gen_secret(n=24):
    return secrets.token_urlsafe(n)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
