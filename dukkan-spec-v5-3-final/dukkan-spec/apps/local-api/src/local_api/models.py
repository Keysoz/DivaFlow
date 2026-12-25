"""Request and response models for the local API (TASK-E-12)."""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class Health(BaseModel):
    status: str


class GatewayHealth(BaseModel):
    """Liveness answer for the cloud link watchdog (TASK-PUB-02)."""

    status: str = "ok"
    service: str = "dukkan-local-api"


class GatewayItem(BaseModel):
    """One item in the catalog change feed; field set is mirrored in cloud-api."""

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


class GatewayChanges(BaseModel):
    """A page of the catalog feed for delta sync or a full reconcile."""

    items: list[GatewayItem] = Field(default_factory=list)
    cursor: str | None = None
    full: bool = False
    has_more: bool = False


class GatewayWarehouseQty(BaseModel):
    """Stock of one item in one sellable warehouse (ENH-I-02)."""

    warehouse: str
    qty: str


class GatewayStockItem(BaseModel):
    """One item×warehouse below its threshold; quantities are exact strings."""

    item_code: str
    item_name: str
    stock_uom: str
    warehouse: str
    qty: str
    threshold: str
    state: Literal["low", "out"]
    other_warehouses: list[GatewayWarehouseQty] = Field(default_factory=list)


class GatewayLowStock(BaseModel):
    """The low-stock report the cloud poller turns into Telegram alerts."""

    checked_at: str
    warehouses: list[str] = Field(default_factory=list)
    missing_warehouses: list[str] = Field(default_factory=list)
    skipped_uom_items: int = 0
    items: list[GatewayStockItem] = Field(default_factory=list)


class GatewayDailySummary(BaseModel):
    """One trading day's numbers for the 21:00 owner message (DEC-126).

    Money is a decimal string in company currency; ``low_stock_count`` and
    ``out_of_stock_count`` count item×warehouse entries, not unique items.
    """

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


class GatewayLargeDocument(BaseModel):
    """One submitted document above its threshold (DEC-123)."""

    doctype: str
    name: str
    party: str = ""
    party_name: str = ""
    total: str
    currency: str = "EGP"
    posting_date: str = ""
    posting_time: str = ""
    modified: str = ""


class GatewayLargeDocuments(BaseModel):
    """The large-document feed; ``cursor`` is the newest ``modified`` seen."""

    checked_at: str
    since: str | None = None
    cursor: str | None = None
    thresholds: dict[str, str] = Field(default_factory=dict)
    documents: list[GatewayLargeDocument] = Field(default_factory=list)


class GatewayLicense(BaseModel):
    """The store's licence snapshot (DEC-124).

    ``available`` is false when ``dukkan_guard`` is not installed; every other
    field is then empty. The cloud only warns while the licence is still usable
    (active, trial or grace), so it reads ``state`` and ``days_left``.
    """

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


class ItemResponse(BaseModel):
    item_code: str
    item_name: str
    stock_uom: str
    barcode_uom: str | None = None
    price_dozen: str | None = None
    actual_qty: str = "0"
    reserved_qty: str = "0"


class CounterLine(BaseModel):
    item_code: str
    qty_dozens: Decimal
    min_qty: Decimal = Decimal("0")
    step: Decimal = Decimal("0")
    price_list_rate: Decimal
    net_rate: Decimal


class CounterRequest(BaseModel):
    # TODO(TASK-E-14a): the role must come from the authenticated principal, not the body.
    role: Literal["cashier", "manager"] = "cashier"
    lines: list[CounterLine] = Field(min_length=1)


class CounterResponse(BaseModel):
    ok: bool
    requires_manager: bool
    violations: list[dict[str, object]]
    audits: list[dict[str, object]]


class BarcodeInfo(BaseModel):
    barcode: str
    uom: str


class ItemSummary(BaseModel):
    item_code: str
    item_name: str
    item_group: str = ""
    stock_uom: str = "قطعة"
    is_stock_item: bool = True
    price_dozen: str | None = None
    price_nos: str | None = None
    actual_qty: str = "0"
    reserved_qty: str = "0"


class ItemDetail(ItemSummary):
    has_batch_no: bool = False
    has_serial_no: bool = False
    description: str = ""
    barcodes: list[BarcodeInfo] = Field(default_factory=list)


class BarcodeRequest(BaseModel):
    barcode: str | None = None
    uom: str = Field(min_length=1)


class BarcodeCreated(BaseModel):
    barcode: str
    uom: str
    generated: bool


class LabelResponse(BaseModel):
    item_code: str
    item_name: str
    uom: str
    barcode: str
    price: str | None = None
    copies: int = 1
    ean13: bool = False


# --- Ops writes (E-12/E-13): receive / transfer / count / collect / expense ---


class OpsLine(BaseModel):
    """One Ops line. Qty/rate are Decimal strings in the line UOM (دستة default)."""

    item_code: str
    qty: Decimal
    rate: Decimal | None = None
    uom: str | None = None


class OpsReceiveRequest(BaseModel):
    supplier: str
    warehouse: str
    company: str = ""
    bill_no: str = ""
    items: list[OpsLine]
    payment_mode: str = ""
    paid_amount: Decimal = Decimal("0")
    paid_from_account: str = ""
    paid_to_account: str = ""
    reference_no: str = ""


class OpsReceiveResponse(BaseModel):
    purchase_invoice: str
    payment_entry: str | None = None


class OpsTransferRequest(BaseModel):
    from_warehouse: str
    to_warehouse: str
    company: str = ""
    via_in_transit: bool = False
    items: list[OpsLine]


class OpsTransferResponse(BaseModel):
    stock_entries: list[str]


class OpsCountRequest(BaseModel):
    warehouse: str
    company: str = ""
    items: list[OpsLine]


class OpsCountResponse(BaseModel):
    stock_reconciliation: str


class OpsCollectRequest(BaseModel):
    """Allocate a payment FIFO across the party's outstanding invoices.

    Accounts are explicit (party receivable/payable GL and the cash/bank
    GL) because account resolution by mode of payment lives server-side
    in dukkan_guard's Desk flows; this machine API stays explicit.
    """

    party_type: Literal["Customer", "Supplier"]
    party: str
    amount: Decimal
    party_account: str
    cash_account: str
    company: str = ""
    reference_no: str = ""
    posting_date: str | None = None


class OpsAllocation(BaseModel):
    invoice: str
    allocated: Decimal


class OpsCollectResponse(BaseModel):
    payment_entry: str
    allocations: list[OpsAllocation]


class OpsExpenseRequest(BaseModel):
    account: str
    paid_from: str
    amount: Decimal
    company: str = ""
    posting_date: str | None = None
    category: str = ""
    remark: str = ""


class OpsExpenseResponse(BaseModel):
    journal_entry: str
