from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_\u4e00-\u9fa5.-]+$")
    password: str = Field(min_length=6, max_length=128)
    email: Optional[str] = None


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


class DeviceCreate(BaseModel):
    device_id: str
    name: Optional[str] = None
    # Claim secret shown in the device provisioning portal (24 hex chars).
    # Required for the manual/QR flow; auto-discovery claims may omit it.
    claim_token: Optional[str] = None


class DeviceUpdate(BaseModel):
    name: Optional[str] = None


class ControlAction(BaseModel):
    action: str
    mode: Optional[str] = None
    ms: Optional[int] = None


class PairClaimRequest(BaseModel):
    """Legacy/compat: claim via 8-digit pairing code."""

    device_id: Optional[str] = None
    pairing_code: str
    name: Optional[str] = None
