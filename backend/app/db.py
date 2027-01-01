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


def gen_secret(n=24):
    return secrets.token_urlsafe(n)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
