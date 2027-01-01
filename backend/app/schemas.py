from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_\u4e00-\u9fa5.-]+$")
    password: str = Field(min_length=6, max_length=128)
    email: Optional[str] = None


class PasswordChangeRequest(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=6, max_length=128)


class LoginRequest(BaseModel):
    username: str
    password: str


class UserOut(BaseModel):
    id: int
    username: str
    email: Optional[str] = None
    is_admin: bool = False
    created_at: Optional[datetime] = None


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class ChannelOut(BaseModel):
    ch: int
    relay: bool = False
    desired: bool = False
    mode: str = "toggle"
    pulse_ms: int = 1000
    name: str = ""


class DeviceOut(BaseModel):
    id: str
    name: str
    model: str = "ESP32-Relay1"
    fw: str = "1.0.0"
    online: bool = False
    relay: bool = False
    desired: bool = False
    mode: str = "toggle"
    pulse_ms: int = 1000
    created_at: Optional[datetime] = None
    state: dict = {}
    mqtt_user: str = ""
    ha_discovery_published: bool = False
    channel_count: int = 1
    channels: list[ChannelOut] = []
    channel_names: dict = {}


class BindTokenOut(BaseModel):
    exists: bool = False
    owner: str = ""
    token: str = ""
    created_at: Optional[datetime] = None


class BindTokenResetIn(BaseModel):
    pass


class DeviceCreate(BaseModel):
    device_id: str
    name: Optional[str] = None
    # Legacy claim token field kept for API compatibility; ignored by Step B
    # (claims are verified by HMAC with the account binding token).
    claim_token: Optional[str] = None


class DeviceUpdate(BaseModel):
    name: Optional[str] = None
    channel_names: Optional[dict] = None      # {"1": "客厅灯", "2": ...}


class ControlAction(BaseModel):
    action: str
    mode: Optional[str] = None
    ms: Optional[int] = None
    ch: Optional[int] = None                  # 1-based channel, default 1
    # ---- Step E scheduling pass-through fields (device-side source of truth) ----
    sched_id: Optional[str] = None            # schedule id 1..8 (string)
    enabled: Optional[bool] = None
    time: Optional[str] = None                # "HH:MM"
    state: Optional[bool] = None              # desired relay state for schedule/countdown
    days: Optional[list[int]] = None          # 0=Sunday..6=Saturday, [] = once
    delay: Optional[int] = None               # countdown seconds (device protocol: minutes converted)
    minutes: Optional[int] = None             # countdown minutes
    tz: Optional[str] = None                  # timezone POSIX name (e.g. CST-8)
    ntp: Optional[str] = None                 # NTP server host (optional update)
    # generic extras forwarded verbatim to device cmd (validated allow-list above)


class PairClaimRequest(BaseModel):
    """Legacy/compat: claim via 8-digit pairing code."""

    device_id: Optional[str] = None
    pairing_code: str
    name: Optional[str] = None
