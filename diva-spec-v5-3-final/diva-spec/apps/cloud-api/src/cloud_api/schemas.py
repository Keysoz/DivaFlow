"""Request and response schemas for the cloud auth API (TASK-PUB-01)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, EmailStr, Field

Role = Literal["owner", "admin", "staff"]


class BootstrapRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class MfaSetupRequest(BaseModel):
    email: EmailStr
    password: str


class MfaEnableRequest(BaseModel):
    email: EmailStr
    password: str
    code: str = Field(min_length=6, max_length=8)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str
    totp: str | None = None
    recovery_code: str | None = None


class RefreshRequest(BaseModel):
    refresh_token: str


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)
    role: Role = "staff"


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class MfaSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str


class MfaEnableResponse(BaseModel):
    recovery_codes: list[str]


class UserOut(BaseModel):
    id: int
    email: str
    role: str
    mfa_enabled: bool
    is_active: bool
    created_at: datetime


class AuditOut(BaseModel):
    id: int
    actor: str | None
    action: str
    target: str | None
    result: str
    ip: str | None
    created_at: datetime


class GatewayItem(BaseModel):
    """One item from the local-api change feed (mirrors local_api.models)."""

    item_code: str
    item_name: str
    item_group: str = ""
    stock_uom: str = "Nos"
    is_stock_item: bool = True
    has_batch_no: bool = False
    has_serial_no: bool = False
    description: str = ""
    image: str | None = None
    modified: str | None = None


class GatewayChangesPage(BaseModel):
    items: list[GatewayItem] = Field(default_factory=list)
    cursor: str | None = None
    full: bool = False
    has_more: bool = False


class GatewayHealthResponse(BaseModel):
    status: str = "ok"
    service: str = "diva-local-api"


class LinkStateOut(BaseModel):
    state: str
    consecutive_failures: int
    consecutive_successes: int
    last_check_at: datetime | None
    last_success_at: datetime | None
    last_failure_at: datetime | None
    changed_at: datetime | None
    detail: str | None


class CatalogStateOut(BaseModel):
    cursor: str | None
    item_count: int
    last_delta_at: datetime | None
    last_full_at: datetime | None


class CatalogItemOut(BaseModel):
    item_code: str
    item_name: str
    item_group: str
    stock_uom: str
    is_stock_item: bool
    has_batch_no: bool
    has_serial_no: bool
    description: str
    image: str | None
    modified: str | None
    synced_at: datetime


class SyncResultOut(BaseModel):
    created: int
    updated: int
    pages: int
    cursor: str | None
    full: bool
    deleted: int = 0


class StoreSyncOut(BaseModel):
    link: LinkStateOut
    delta: SyncResultOut | None = None
    reconcile: SyncResultOut | None = None
