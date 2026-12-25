"""Request and response schemas for the cloud auth API (TASK-PUB-01)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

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
    email_verified: bool = False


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
    stock_uom: str = "قطعة"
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
    service: str = "dukkan-local-api"


class GatewayWarehouseQty(BaseModel):
    warehouse: str
    qty: str


class GatewayStockItem(BaseModel):
    """One item×warehouse below threshold (mirrors local_api.models)."""

    item_code: str
    item_name: str
    stock_uom: str
    warehouse: str
    qty: str
    threshold: str
    state: Literal["low", "out"]
    other_warehouses: list[GatewayWarehouseQty] = Field(default_factory=list)


class GatewayLowStockPage(BaseModel):
    checked_at: str
    warehouses: list[str] = Field(default_factory=list)
    missing_warehouses: list[str] = Field(default_factory=list)
    skipped_uom_items: int = 0
    items: list[GatewayStockItem] = Field(default_factory=list)


class GatewayLargeDocument(BaseModel):
    """One submitted document above its threshold (mirrors local_api.models)."""

    doctype: str
    name: str
    party: str = ""
    party_name: str = ""
    total: str
    currency: str = "EGP"
    posting_date: str = ""
    posting_time: str = ""
    modified: str = ""


class GatewayLargeDocumentsPage(BaseModel):
    checked_at: str
    since: str | None = None
    cursor: str | None = None
    thresholds: dict[str, str] = Field(default_factory=dict)
    documents: list[GatewayLargeDocument] = Field(default_factory=list)


class GatewayLicense(BaseModel):
    """The store's licence snapshot (mirrors local_api.models)."""

    available: bool = True
    checked_at: str
    state: str = ""
    reason: str = ""
    read_only: bool = False
    in_grace: bool = False
    days_left: int | None = None
    subscription_ends_on: str | None = None
    trial_ends_on: str | None = None
    lifetime: bool = False
    customer: str = ""
    edition: str = ""
    license_id: str = ""
    grace_days: int = 0


class GatewayDailySummary(BaseModel):
    """The store's one-day numbers (mirrors local_api.models)."""

    checked_at: str
    business_date: str
    currency: str
    sales_total: str
    invoice_count: int
    return_count: int
    return_total: str
    cash_collected: str
    low_stock_count: int
    out_of_stock_count: int
    warehouses: list[str] = Field(default_factory=list)
    missing_warehouses: list[str] = Field(default_factory=list)
    skipped_uom_items: int = 0


class DailySummaryOut(BaseModel):
    business_date: str | None
    currency: str
    sales_total: str
    invoice_count: int
    return_count: int
    cash_collected: str
    low_stock_count: int
    out_of_stock_count: int
    sent_at: datetime | None
    updated_at: datetime | None


class DailySummaryCheckOut(BaseModel):
    checked_at: datetime
    business_date: str
    due: bool
    sent: int = 0
    currency: str = ""
    sales_total: str = "0"
    invoice_count: int = 0
    cash_collected: str = "0"
    low_stock_count: int = 0
    out_of_stock_count: int = 0


class LicenseAlertOut(BaseModel):
    available: bool
    state: str
    days_left: int | None
    expires_on: str | None
    customer: str
    edition: str
    last_alerted_at: datetime | None
    updated_at: datetime | None


class LicenseCheckOut(BaseModel):
    checked_at: datetime
    available: bool = True
    state: str = ""
    days_left: int | None = None
    alerted: int = 0


class DocumentAlertOut(BaseModel):
    doctype: str
    name: str
    party: str
    party_name: str
    total: str
    currency: str
    posting_date: str
    posting_time: str
    modified: str
    alerted_at: datetime | None


class LargeDocumentCheckOut(BaseModel):
    checked_at: datetime
    scanned: int = 0
    alerted: int = 0
    seeded: bool = False


class StockAlertOut(BaseModel):
    item_code: str
    item_name: str
    warehouse: str
    stock_uom: str
    state: str
    qty: str
    threshold: str
    updated_at: datetime
    last_alerted_at: datetime | None


class StockCheckOut(BaseModel):
    checked_at: datetime
    warehouses: list[str] = Field(default_factory=list)
    missing_warehouses: list[str] = Field(default_factory=list)
    low: int = 0
    alerted: int = 0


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


class TelegramUserRef(BaseModel):
    """The ``from`` object of a Telegram update (only what the bot needs)."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    id: int
    is_bot: bool = False
    username: str | None = None
    first_name: str | None = None
    language_code: str | None = None


class TelegramChat(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int
    type: str = "private"


class TelegramMessage(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    message_id: int
    from_user: TelegramUserRef | None = Field(default=None, alias="from")
    chat: TelegramChat
    text: str | None = None


class TelegramCallbackQuery(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    id: str
    from_user: TelegramUserRef | None = Field(default=None, alias="from")
    data: str | None = None
    message: TelegramMessage | None = None


class TelegramUpdate(BaseModel):
    """One webhook update; extra fields Telegram adds are ignored."""

    model_config = ConfigDict(extra="ignore")

    update_id: int
    message: TelegramMessage | None = None
    callback_query: TelegramCallbackQuery | None = None


class TelegramWebhookOut(BaseModel):
    ok: bool = True
    duplicate: bool = False


class TelegramLinkRequest(BaseModel):
    telegram_user_id: int = Field(gt=0)
    email: EmailStr
    language: Literal["ar", "en"] = "ar"


class TelegramUserOut(BaseModel):
    telegram_user_id: int
    username: str | None
    email: str
    role: str
    language: str
    is_active: bool
    created_at: datetime


class TelegramStateOut(BaseModel):
    bot_token_set: bool
    webhook_secret_set: bool
    owner_chat_id_set: bool
    linked_users: int
    last_update_at: datetime | None


class TelegramAlertOut(BaseModel):
    delivered: bool
