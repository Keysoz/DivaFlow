"""Local API: store gateway and Ops/POS API (TASK-E-12 skeleton).

The only component that talks to ERPNext. Every endpoint except /health requires
a bearer token; POS Next talks to ERPNext directly on the store LAN.
"""

from datetime import UTC, datetime
from decimal import Decimal

from fastapi import Depends, FastAPI, HTTPException

from erpnext_adapter import ErpNextClient
from local_api.auth import require_token
from local_api.deps import get_client
from local_api.models import (
    BarcodeCreated,
    BarcodeInfo,
    BarcodeRequest,
    CounterRequest,
    CounterResponse,
    GatewayChanges,
    GatewayDailySummary,
    GatewayHealth,
    GatewayItem,
    GatewayLargeDocument,
    GatewayLargeDocuments,
    GatewayLicense,
    GatewayLowStock,
    GatewayStockItem,
    GatewayWarehouseQty,
    Health,
    ItemDetail,
    ItemResponse,
    ItemSummary,
    LabelResponse,
)
from local_api.settings import get_settings
from rules_engine import (
    BarcodeError,
    LowStockItem,
    StockRow,
    build_low_stock_report,
    is_valid_ean13,
    next_internal_ean13,
    select_warehouses,
    summarise_day,
    validate_discount,
    validate_moq,
)
from rules_engine import (
    business_date as cairo_business_date,
)
from rules_engine.low_stock import PiecesPerUnit

app = FastAPI(title="Diva Local API")


@app.get("/health")
def health() -> Health:
    """Report that the service is up."""
    return Health(status="ok")


@app.get("/gateway/health", dependencies=[Depends(require_token)])
def gateway_health() -> GatewayHealth:
    """Liveness for the cloud link watchdog (TASK-PUB-02)."""
    return GatewayHealth()


def _gateway_item(row: dict[str, object]) -> GatewayItem:
    code = str(row.get("item_code") or row.get("name") or "")
    return GatewayItem(
        item_code=code,
        item_name=str(row.get("item_name") or code),
        item_group=str(row.get("item_group") or ""),
        stock_uom=str(row.get("stock_uom") or "Nos"),
        is_stock_item=bool(row.get("is_stock_item", 1)),
        has_batch_no=bool(row.get("has_batch_no", 0)),
        has_serial_no=bool(row.get("has_serial_no", 0)),
        description=str(row.get("description") or ""),
        image=str(row["image"]) if row.get("image") else None,
        modified=str(row["modified"]) if row.get("modified") else None,
    )


@app.get("/gateway/changes", dependencies=[Depends(require_token)])
def gateway_changes(
    cursor: str | None = None,
    full: bool = False,
    offset: int = 0,
    limit: int = 200,
    client: ErpNextClient = Depends(get_client),
) -> GatewayChanges:
    """Feed the cloud catalog cache (TASK-PUB-02).

    ``full=1`` pages every active item by name for the nightly reconcile;
    otherwise only items modified after ``cursor`` are returned. The next cursor
    is the newest ``modified`` value seen, so it is opaque to the caller.
    """
    limit = max(1, min(limit, 500))
    offset = max(0, offset)
    if full:
        rows = client.get_items_page(limit=limit, offset=offset)
    else:
        rows = client.get_items_changed_since(cursor, limit=limit)
    items = [_gateway_item(row) for row in rows]
    newest = max((item.modified for item in items if item.modified), default=None)
    return GatewayChanges(
        items=items,
        cursor=newest or cursor,
        full=full,
        has_more=len(items) == limit,
    )


@app.get("/gateway/low-stock", dependencies=[Depends(require_token)])
def gateway_low_stock(
    warehouses: str | None = None,
    client: ErpNextClient = Depends(get_client),
) -> GatewayLowStock:
    """Report every sellable warehouse below its low-stock threshold (ENH-I-02).

    The threshold is 10 Dozens converted into each item's stock UOM, unless the
    item carries its own ``Item Reorder`` level for that warehouse. Each
    warehouse is judged on its own; the report also lists the sibling
    warehouses so staff can move stock instead of re-ordering.
    """
    configured = (
        [part.strip() for part in warehouses.split(",") if part.strip()]
        if warehouses
        else list(get_settings().low_stock_warehouses)
    )
    matched, missing, skipped, report = _low_stock_report(client, configured)
    return GatewayLowStock(
        checked_at=datetime.now(UTC).isoformat(),
        warehouses=matched,
        missing_warehouses=missing,
        skipped_uom_items=len(skipped),
        items=[
            GatewayStockItem(
                item_code=item.item_code,
                item_name=item.item_name,
                stock_uom=item.stock_uom,
                warehouse=item.warehouse,
                qty=str(item.qty),
                threshold=str(item.threshold),
                state=item.state,
                other_warehouses=[
                    GatewayWarehouseQty(warehouse=name, qty=str(qty))
                    for name, qty in item.other_warehouses
                ],
            )
            for item in report
        ],
    )


def _low_stock_report(
    client: ErpNextClient, configured: list[str]
) -> tuple[list[str], list[str], set[str], list[LowStockItem]]:
    """Compute the low-stock report once, for the alert and the daily summary."""
    available = [str(row["name"]) for row in client.get_warehouses()]
    matched, missing = select_warehouses(available, configured)
    bins = client.get_bin_rows(matched) if matched else []
    codes = sorted({str(row["item_code"]) for row in bins})
    meta = client.get_item_stock_meta(codes)
    overrides = client.get_reorder_levels(codes, matched) if matched else {}

    rows: list[StockRow] = []
    skipped: set[str] = set()
    for row in bins:
        item_code = str(row["item_code"])
        info = meta.get(item_code, {})
        stock_uom = str(info.get("stock_uom") or row.get("stock_uom") or "Nos")
        if stock_uom not in PiecesPerUnit:
            skipped.add(item_code)
            continue
        rows.append(
            StockRow(
                item_code=item_code,
                item_name=str(info.get("item_name") or item_code),
                stock_uom=stock_uom,
                warehouse=str(row["warehouse"]),
                qty=Decimal(str(row.get("actual_qty") or 0)),
            )
        )

    return matched, missing, skipped, build_low_stock_report(rows, overrides)


@app.get("/gateway/daily-summary", dependencies=[Depends(require_token)])
def gateway_daily_summary(client: ErpNextClient = Depends(get_client)) -> GatewayDailySummary:
    """One trading day's sales, cash and stock exceptions (DEC-126).

    The day is the store's **Cairo** date, because a 23:30 sale belongs to that
    day even though UTC has already rolled over. Amounts are summed by
    ``rules_engine.daily_summary`` in ``Decimal`` and come from company-currency
    ``base_*`` fields. Stock counts reuse the same low-stock report as the alert,
    with the configured sellable warehouses.
    """
    moment = datetime.now(UTC)
    day = cairo_business_date(moment).isoformat()
    invoices = client.get_sales_invoices_for_date(day)
    payments = client.get_customer_payments_for_date(day)
    totals = summarise_day(invoices, payments)

    matched, missing, skipped, report = _low_stock_report(
        client, list(get_settings().low_stock_warehouses)
    )
    return GatewayDailySummary(
        checked_at=moment.isoformat(),
        business_date=day,
        currency=client.get_company_currency(),
        sales_total=str(totals.sales_total),
        invoice_count=totals.invoice_count,
        return_count=totals.return_count,
        return_total=str(totals.return_total),
        cash_collected=str(totals.cash_collected),
        low_stock_count=sum(1 for item in report if item.state == "low"),
        out_of_stock_count=sum(1 for item in report if item.state == "out"),
        warehouses=matched,
        missing_warehouses=missing,
        skipped_uom_items=len(skipped),
    )


@app.get("/gateway/large-documents", dependencies=[Depends(require_token)])
def gateway_large_documents(
    doctype: str | None = None,
    since: str | None = None,
    limit: int = 200,
    client: ErpNextClient = Depends(get_client),
) -> GatewayLargeDocuments:
    """Report submitted documents above their configured threshold (DEC-123).

    Only ``Sales Invoice`` is on by default (``LARGE_SALE_THRESHOLD``, 50,000);
    ``Purchase Receipt`` is wired but off until ``LARGE_PURCHASE_THRESHOLD`` is
    set. The comparison is against ``base_grand_total`` in company currency.
    ``doctype`` narrows the feed so the caller can keep one cursor per document
    type; without ``since`` the newest rows are returned so it can seed without
    alerting on history.
    """
    settings = get_settings()
    rules = [
        ("Sales Invoice", settings.large_sale_threshold),
        ("Purchase Receipt", settings.large_purchase_threshold),
    ]
    thresholds = {name: str(limit_) for name, limit_ in rules if limit_ is not None}
    if doctype is not None:
        rules = [rule for rule in rules if rule[0] == doctype]
    limit = max(1, min(limit, 500))
    documents: list[dict[str, object]] = []
    for name, threshold in rules:
        if threshold is None:
            continue
        documents.extend(
            client.get_large_documents(
                name,
                since=since,
                threshold=threshold,
                limit=limit,
                newest_first=since is None,
            )
        )
    documents.sort(key=lambda doc: (str(doc["modified"]), str(doc["doctype"]), str(doc["name"])))
    cursor = max((str(doc["modified"]) for doc in documents), default=None)
    return GatewayLargeDocuments(
        checked_at=datetime.now(UTC).isoformat(),
        since=since,
        cursor=cursor,
        thresholds=thresholds,
        documents=[
            GatewayLargeDocument(
                doctype=str(doc["doctype"]),
                name=str(doc["name"]),
                party=str(doc.get("party") or ""),
                party_name=str(doc.get("party_name") or ""),
                total=str(doc["total"]),
                currency=str(doc.get("currency") or "EGP"),
                posting_date=str(doc.get("posting_date") or ""),
                posting_time=str(doc.get("posting_time") or ""),
                modified=str(doc.get("modified") or ""),
            )
            for doc in documents
        ],
    )


@app.get("/gateway/license", dependencies=[Depends(require_token)])
def gateway_license(client: ErpNextClient = Depends(get_client)) -> GatewayLicense:
    """Report the store's licence state for the owner alert (DEC-124).

    ``diva_guard`` owns verification and the trial/grace clock; this endpoint
    only forwards the snapshot, so the cloud never re-derives licensing rules.
    A store without the app reports ``available: false`` and the cloud stays
    quiet.
    """
    checked_at = datetime.now(UTC).isoformat()
    status = client.get_license_status()
    if status is None:
        return GatewayLicense(available=False, checked_at=checked_at)
    return GatewayLicense(
        checked_at=checked_at,
        state=str(status.get("state") or ""),
        reason=str(status.get("reason") or ""),
        read_only=bool(status.get("read_only")),
        in_grace=bool(status.get("in_grace")),
        days_left=_optional_int(status.get("days_left")),
        subscription_ends_on=_optional_text(status.get("subscription_ends_on")),
        trial_ends_on=_optional_text(status.get("trial_ends_on")),
        lifetime=bool(status.get("lifetime")),
        customer=str(status.get("customer") or ""),
        edition=str(status.get("edition") or ""),
        license_id=str(status.get("license_id") or ""),
        grace_days=_optional_int(status.get("grace_days")) or 0,
    )


def _optional_text(value: object) -> str | None:
    text = str(value or "").strip()
    return text or None


def _optional_int(value: object) -> int | None:
    """Read a number from the store without guessing at nonsense.

    ``diva_guard`` sends JSON numbers, but a hand-edited response or a probe
    could send ``"22"``. Anything that is not a whole number is reported as
    missing so the cloud stays quiet instead of warning on a wrong day count.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


@app.get("/api/items/by-barcode/{barcode}", dependencies=[Depends(require_token)])
def item_by_barcode(barcode: str, client: ErpNextClient = Depends(get_client)) -> ItemResponse:
    """Look up an item by barcode, with its per-Dozen price and stock."""
    item = client.get_item_by_barcode(barcode)
    if item is None:
        raise HTTPException(status_code=404, detail=f"no item for barcode {barcode}")
    item_code = str(item["item_code"])
    rate = client.get_price_list_rate(item_code, "Standard Selling", "Dozen")
    stock = client.get_bin(item_code)
    return ItemResponse(
        item_code=item_code,
        item_name=str(item.get("item_name", "")),
        stock_uom=str(item.get("stock_uom", "Nos")),
        barcode_uom=str(item["barcode_uom"]) if item.get("barcode_uom") else None,
        price_dozen=None if rate is None else str(rate),
        actual_qty=str(stock.get("actual_qty", 0)),
        reserved_qty=str(stock.get("reserved_qty", 0)),
    )


def _prices_for(client: ErpNextClient, item_code: str) -> dict[str, str | None]:
    prices = client.get_item_prices([item_code]).get(item_code, {})
    return {
        "price_dozen": str(prices["Dozen"]) if "Dozen" in prices else None,
        "price_nos": str(prices["Nos"]) if "Nos" in prices else None,
    }


def _stock_for(client: ErpNextClient, item_code: str) -> dict[str, str]:
    stock = client.get_bins([item_code]).get(item_code, {})
    return {
        "actual_qty": str(stock.get("actual_qty", 0)),
        "reserved_qty": str(stock.get("reserved_qty", 0)),
    }


@app.get("/api/items", dependencies=[Depends(require_token)])
def list_items(
    search: str | None = None,
    limit: int = 50,
    client: ErpNextClient = Depends(get_client),
) -> list[ItemSummary]:
    """List active items for the Ops Items screen (TASK-E-13)."""
    limit = max(1, min(limit, 100))
    items = client.get_items(search=search, limit=limit)
    codes = [str(item.get("item_code") or item.get("name")) for item in items]
    prices = client.get_item_prices(codes)
    bins = client.get_bins(codes)
    result: list[ItemSummary] = []
    for item in items:
        code = str(item.get("item_code") or item.get("name"))
        item_prices = prices.get(code, {})
        stock = bins.get(code, {})
        result.append(
            ItemSummary(
                item_code=code,
                item_name=str(item.get("item_name") or code),
                item_group=str(item.get("item_group") or ""),
                stock_uom=str(item.get("stock_uom") or "Nos"),
                is_stock_item=bool(item.get("is_stock_item", 1)),
                price_dozen=str(item_prices["Dozen"]) if "Dozen" in item_prices else None,
                price_nos=str(item_prices["Nos"]) if "Nos" in item_prices else None,
                actual_qty=str(stock.get("actual_qty", 0)),
                reserved_qty=str(stock.get("reserved_qty", 0)),
            )
        )
    return result


@app.get("/api/items/{item_code}", dependencies=[Depends(require_token)])
def get_item(item_code: str, client: ErpNextClient = Depends(get_client)) -> ItemDetail:
    """Return one item with barcodes, prices and stock."""
    try:
        item = client.get_item(item_code)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"item not found: {item_code}") from exc
    barcodes = [
        BarcodeInfo(barcode=str(row.get("barcode")), uom=str(row.get("uom") or ""))
        for row in client.get_barcodes(item_code)
        if row.get("barcode")
    ]
    prices = _prices_for(client, item_code)
    stock = _stock_for(client, item_code)
    return ItemDetail(
        item_code=item_code,
        item_name=str(item.get("item_name") or item_code),
        item_group=str(item.get("item_group") or ""),
        stock_uom=str(item.get("stock_uom") or "Nos"),
        is_stock_item=bool(item.get("is_stock_item", 1)),
        has_batch_no=bool(item.get("has_batch_no", 0)),
        has_serial_no=bool(item.get("has_serial_no", 0)),
        description=str(item.get("description") or ""),
        barcodes=barcodes,
        price_dozen=prices["price_dozen"],
        price_nos=prices["price_nos"],
        actual_qty=stock["actual_qty"],
        reserved_qty=stock["reserved_qty"],
    )


@app.post(
    "/api/items/{item_code}/barcodes",
    status_code=201,
    dependencies=[Depends(require_token)],
)
def add_item_barcode(
    item_code: str,
    request: BarcodeRequest,
    client: ErpNextClient = Depends(get_client),
) -> BarcodeCreated:
    """Add a barcode to an item, generating an internal EAN-13 when blank."""
    try:
        client.get_item(item_code)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"item not found: {item_code}") from exc

    uom = request.uom.strip()
    if not uom:
        raise HTTPException(status_code=422, detail="uom is required")

    barcode = (request.barcode or "").strip()
    generated = not barcode
    if barcode:
        if not is_valid_ean13(barcode):
            raise HTTPException(status_code=422, detail="barcode must be a valid EAN-13")
    else:
        try:
            barcode = next_internal_ean13(client.get_internal_barcodes(), prefix=20)
        except BarcodeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    existing = client.get_item_by_barcode(barcode)
    if existing is not None:
        raise HTTPException(status_code=409, detail=f"barcode already used: {barcode}")

    try:
        client.add_item_barcode(item_code, barcode, uom)
    except Exception as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BarcodeCreated(barcode=barcode, uom=uom, generated=generated)


@app.get("/api/labels", dependencies=[Depends(require_token)])
def label_data(
    item_code: str,
    uom: str = "Dozen",
    copies: int = 1,
    client: ErpNextClient = Depends(get_client),
) -> LabelResponse:
    """Return the data needed to draw one EAN-13 label (Tauri-free, app-drawn)."""
    copies = max(1, min(copies, 100))
    try:
        item = client.get_item(item_code)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"item not found: {item_code}") from exc
    barcodes = [
        row
        for row in client.get_barcodes(item_code)
        if str(row.get("uom")) == uom and row.get("barcode")
    ]
    if not barcodes:
        raise HTTPException(status_code=404, detail=f"no {uom} barcode for {item_code}")
    barcode = str(barcodes[0]["barcode"])
    price = client.get_price_list_rate(item_code, "Standard Selling", uom)
    return LabelResponse(
        item_code=item_code,
        item_name=str(item.get("item_name") or item_code),
        uom=uom,
        barcode=barcode,
        price=None if price is None else str(price),
        copies=copies,
        ean13=is_valid_ean13(barcode),
    )


@app.post("/api/rules/counter/evaluate", dependencies=[Depends(require_token)])
def evaluate_counter(request: CounterRequest) -> CounterResponse:
    """Run the counter rules (MOQ + effective discount) for the provided lines.

    TODO(TASK-E-14a): re-check price_list_rate/net_rate against the server price list
    (diva_guard owns the enforced check); this endpoint is advisory for the UI.
    """
    violations: list[dict[str, object]] = []
    audits: list[dict[str, object]] = []
    requires_manager = False
    for line in request.lines:
        violations.extend(validate_moq(line.qty_dozens, line.min_qty, line.step))
        discount = validate_discount(line.price_list_rate, line.net_rate)
        violations.extend(discount["violations"])  # type: ignore[arg-type]
        audits.append(discount["audit"])  # type: ignore[arg-type]
        requires_manager = requires_manager or bool(discount["requires_manager"])
    if request.role == "cashier" and requires_manager:
        violations.append(
            {
                "rule": "discount_manager_required",
                "message": "a manager PIN is required for this discount",
            }
        )
    return CounterResponse(
        ok=not violations,
        requires_manager=requires_manager,
        violations=violations,
        audits=audits,
    )
