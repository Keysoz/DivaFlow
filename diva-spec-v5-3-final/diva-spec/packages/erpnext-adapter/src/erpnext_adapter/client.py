"""Typed ERPNext REST client (TASK-E-12)."""

import json
from decimal import Decimal
from typing import Any, cast

import httpx


class ErpNextError(RuntimeError):
    """An ERPNext call failed."""


def _flag(value: object) -> int:
    """Read an ERPNext checkbox as 0/1, including the string form from JSON."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int | float):
        return 1 if value else 0
    return 1 if str(value or "").strip().lower() in {"1", "true", "yes"} else 0


class ErpNextClient:
    """Thin typed client over the ERPNext REST API (session or API-token auth)."""

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        api_secret: str | None = None,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(base_url=self.base_url, timeout=timeout)
        if api_key and api_secret:
            self._http.headers["Authorization"] = f"token {api_key}:{api_secret}"
        elif username and password:
            response = self._http.post("/api/method/login", data={"usr": username, "pwd": password})
            if response.status_code != 200:
                raise ErpNextError(f"login failed: {response.status_code}")
        else:
            raise ValueError("provide api_key/api_secret or username/password")

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "ErpNextClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        response = self._http.get(path, params=params)
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise ErpNextError(f"GET {path} failed: {response.status_code} {response.text[:200]}")
        return response.json()

    def _put(self, path: str, payload: dict[str, object]) -> Any:
        response = self._http.put(path, json=payload)
        if response.status_code >= 400:
            raise ErpNextError(f"PUT {path} failed: {response.status_code} {response.text[:200]}")
        return response.json() if response.content else {}

    def ping(self) -> bool:
        payload = self._get("/api/method/ping")
        return isinstance(payload, dict) and payload.get("message") == "pong"

    def get_item(self, item_code: str) -> dict[str, object]:
        payload = self._get(f"/api/resource/Item/{item_code}")
        if payload is None:
            raise ErpNextError(f"item not found: {item_code}")
        return cast(dict[str, object], payload["data"])

    def get_item_by_barcode(self, barcode: str) -> dict[str, object] | None:
        filters = [["barcode", "=", barcode]]
        payload = self._get(
            "/api/resource/Item Barcode",
            {
                "filters": str(filters).replace("'", '"'),
                "fields": '["name"]',
                "limit_page_length": "1",
            },
        )
        rows = (payload or {}).get("data") or []
        if not rows:
            return None
        # Child tables ignore the fields selection; read the row by name.
        row = self._get("/api/resource/Item Barcode/" + str(rows[0]["name"]))
        if row is None:
            return None
        data = row["data"]
        item = self.get_item(str(data["parent"]))
        item["barcode_uom"] = data.get("uom")
        return item

    def get_price_list_rate(
        self, item_code: str, price_list: str, uom: str = "Dozen"
    ) -> Decimal | None:
        filters = [
            ["item_code", "=", item_code],
            ["price_list", "=", price_list],
            ["uom", "=", uom],
        ]
        payload = self._get(
            "/api/resource/Item Price",
            {
                "filters": str(filters).replace("'", '"'),
                "fields": '["price_list_rate"]',
                "limit_page_length": "1",
            },
        )
        rows = (payload or {}).get("data") or []
        if not rows:
            return None
        return Decimal(str(rows[0]["price_list_rate"]))

    def get_license_status(self) -> dict[str, object] | None:
        """Read the store's licence status from ``diva_guard`` (DEC-124).

        Returns ``None`` when the app is not installed (ERPNext answers 404), so
        a store without licensing is reported as "not available" instead of
        failing every poll.
        """
        payload = self._get("/api/method/diva_guard.api.get_license_status")
        if payload is None:
            return None
        message = payload.get("message") if isinstance(payload, dict) else None
        if not isinstance(message, dict):
            raise ErpNextError("license status response has no message")
        return cast(dict[str, object], message)

    def get_large_documents(
        self,
        doctype: str,
        *,
        since: str | None,
        threshold: Decimal,
        limit: int = 200,
        newest_first: bool = False,
    ) -> list[dict[str, object]]:
        """Return submitted documents whose company-currency total crosses a limit.

        Only the two doctypes the alert rule knows are accepted; the party field
        differs between them, so it is resolved here rather than guessed by the
        caller. ``base_grand_total`` is in company currency, which is what the
        threshold means.
        """
        party_fields = {
            "Sales Invoice": ("customer", "customer_name"),
            "Purchase Receipt": ("supplier", "supplier_name"),
        }
        if doctype not in party_fields:
            raise ValueError(f"unsupported large-document doctype: {doctype}")
        party, party_name = party_fields[doctype]
        filters: list[list[object]] = [
            ["docstatus", "=", 1],
            ["base_grand_total", ">", str(threshold)],
        ]
        if since:
            filters.append(["modified", ">", since])
        payload = self._get(
            f"/api/resource/{doctype}",
            {
                "filters": json.dumps(filters),
                "fields": json.dumps(
                    [
                        "name",
                        "base_grand_total",
                        "currency",
                        "posting_date",
                        "posting_time",
                        "modified",
                        party,
                        party_name,
                    ]
                ),
                "limit_page_length": str(limit),
                "order_by": f"modified {'desc' if newest_first else 'asc'}",
            },
        )
        rows = cast(list[dict[str, object]], (payload or {}).get("data") or [])
        return [
            {
                "doctype": doctype,
                "name": str(row["name"]),
                "total": str(row["base_grand_total"]),
                "currency": str(row.get("currency") or "EGP"),
                "posting_date": str(row.get("posting_date") or ""),
                "posting_time": str(row.get("posting_time") or ""),
                "modified": str(row.get("modified") or ""),
                "party": str(row.get(party) or ""),
                "party_name": str(row.get(party_name) or row.get(party) or ""),
            }
            for row in rows
        ]

    def get_sales_invoices_for_date(self, posting_date: str) -> list[dict[str, object]]:
        """Submitted Sales Invoices posted on one trading day (DEC-126).

        The caller passes the store's Cairo date. Returns only the fields the
        summary rule needs, so the amount stays ``base_grand_total`` in company
        currency and is never re-rounded here.
        """
        payload = self._get(
            "/api/resource/Sales Invoice",
            {
                "filters": json.dumps([["docstatus", "=", 1], ["posting_date", "=", posting_date]]),
                "fields": json.dumps(["name", "base_grand_total", "is_return"]),
                "limit_page_length": "0",
            },
        )
        rows = cast(list[dict[str, object]], (payload or {}).get("data") or [])
        return [
            {
                "name": str(row["name"]),
                "base_grand_total": str(row.get("base_grand_total") or "0"),
                "is_return": _flag(row.get("is_return")),
            }
            for row in rows
        ]

    def get_customer_payments_for_date(self, posting_date: str) -> list[dict[str, object]]:
        """Submitted customer Payment Entries posted on one trading day (DEC-126).

        Only customer money is counted: supplier payments and internal transfers
        are not "cash collected" at the counter.
        """
        payload = self._get(
            "/api/resource/Payment Entry",
            {
                "filters": json.dumps(
                    [
                        ["docstatus", "=", 1],
                        ["posting_date", "=", posting_date],
                        ["party_type", "=", "Customer"],
                    ]
                ),
                "fields": json.dumps(["name", "payment_type", "base_paid_amount"]),
                "limit_page_length": "0",
            },
        )
        rows = cast(list[dict[str, object]], (payload or {}).get("data") or [])
        return [
            {
                "name": str(row["name"]),
                "payment_type": str(row.get("payment_type") or ""),
                "base_paid_amount": str(row.get("base_paid_amount") or "0"),
            }
            for row in rows
        ]

    def get_company_currency(self) -> str:
        """The company's default currency, used to label summary amounts."""
        payload = self._get(
            "/api/resource/Company",
            {
                "fields": json.dumps(["default_currency"]),
                "limit_page_length": "1",
            },
        )
        rows = cast(list[dict[str, object]], (payload or {}).get("data") or [])
        if not rows:
            raise ErpNextError("no Company found to read the default currency")
        currency = str(rows[0].get("default_currency") or "").strip()
        if not currency:
            raise ErpNextError("Company has no default_currency")
        return currency

    def get_warehouses(self) -> list[dict[str, object]]:
        """List enabled, non-group warehouses (a group holds no stock)."""
        payload = self._get(
            "/api/resource/Warehouse",
            {
                "filters": json.dumps([["is_group", "=", 0], ["disabled", "=", 0]]),
                "fields": json.dumps(["name"]),
                "limit_page_length": "0",
            },
        )
        return cast(list[dict[str, object]], (payload or {}).get("data") or [])

    def get_bin_rows(self, warehouses: list[str]) -> list[dict[str, object]]:
        """Return every non-empty Bin row in the given warehouses (ENH-I-02).

        ``Bin.actual_qty`` is in the item's stock UOM. A negative row is real
        (an oversold item) and is returned too, so the caller can call it out.
        """
        if not warehouses:
            return []
        payload = self._get(
            "/api/resource/Bin",
            {
                "filters": json.dumps([["warehouse", "in", warehouses], ["actual_qty", "!=", 0]]),
                "fields": json.dumps(["item_code", "warehouse", "actual_qty", "stock_uom"]),
                "limit_page_length": "0",
            },
        )
        return cast(list[dict[str, object]], (payload or {}).get("data") or [])

    def get_item_stock_meta(self, item_codes: list[str]) -> dict[str, dict[str, object]]:
        """Return ``{item_code: {item_name, stock_uom}}`` for the given items."""
        if not item_codes:
            return {}
        payload = self._get(
            "/api/resource/Item",
            {
                "filters": json.dumps([["name", "in", item_codes]]),
                "fields": json.dumps(["name", "item_name", "stock_uom"]),
                "limit_page_length": "0",
            },
        )
        rows = cast(list[dict[str, object]], (payload or {}).get("data") or [])
        return {str(row["name"]): row for row in rows}

    def get_reorder_levels(
        self, item_codes: list[str], warehouses: list[str]
    ) -> dict[tuple[str, str], Decimal]:
        """Return per-item, per-warehouse reorder levels (item's stock UOM).

        These are ERPNext's own ``Item Reorder`` rows, so the owner sets an
        exception on the Item form without any custom field (DEC-29).
        """
        if not item_codes or not warehouses:
            return {}
        payload = self._get(
            "/api/resource/Item Reorder",
            {
                "filters": json.dumps(
                    [
                        ["parenttype", "=", "Item"],
                        ["parent", "in", item_codes],
                        ["warehouse", "in", warehouses],
                    ]
                ),
                "fields": json.dumps(["parent", "warehouse", "warehouse_reorder_level"]),
                "limit_page_length": "0",
            },
        )
        levels: dict[tuple[str, str], Decimal] = {}
        for row in cast(list[dict[str, object]], (payload or {}).get("data") or []):
            value = row.get("warehouse_reorder_level")
            if value in (None, ""):
                continue
            levels[(str(row["parent"]), str(row["warehouse"]))] = Decimal(str(value))
        return levels

    def get_bin(self, item_code: str, warehouse: str | None = None) -> dict[str, object]:
        filters = [["item_code", "=", item_code]]
        if warehouse:
            filters.append(["warehouse", "=", warehouse])
        payload = self._get(
            "/api/resource/Bin",
            {
                "filters": str(filters).replace("'", '"'),
                "fields": '["warehouse","actual_qty","reserved_qty","stock_uom"]',
                "limit_page_length": "1",
            },
        )
        rows = (payload or {}).get("data") or []
        return cast(dict[str, object], rows[0]) if rows else {"actual_qty": 0, "reserved_qty": 0}

    def get_items_changed_since(
        self, since: str | None, limit: int = 200
    ) -> list[dict[str, object]]:
        """Return active items modified after ``since`` (TASK-PUB-02 change feed).

        ``modified`` is returned by ERPNext as a site-local timestamp string; the
        feed uses the newest value as an opaque cursor, so the store timezone is
        irrelevant as long as the same value is sent back. A blank ``since``
        starts from the oldest row (initial seed).
        """
        filters: list[list[object]] = [["disabled", "=", 0]]
        if since:
            filters.append(["modified", ">", since])
        payload = self._get(
            "/api/resource/Item",
            {
                "filters": json.dumps(filters),
                "fields": json.dumps(
                    [
                        "name",
                        "item_code",
                        "item_name",
                        "item_group",
                        "stock_uom",
                        "is_stock_item",
                        "has_batch_no",
                        "has_serial_no",
                        "description",
                        "image",
                        "modified",
                    ]
                ),
                "limit_page_length": str(max(1, min(limit, 500))),
                "order_by": "modified asc, name asc",
            },
        )
        return cast(list[dict[str, object]], (payload or {}).get("data") or [])

    def get_items_page(self, limit: int = 200, offset: int = 0) -> list[dict[str, object]]:
        """Page active items by name for a full reconcile (TASK-PUB-02).

        Name ordering (not ``modified``) makes paging stable: a nightly full
        reconcile cannot skip rows that share a timestamp.
        """
        payload = self._get(
            "/api/resource/Item",
            {
                "filters": json.dumps([["disabled", "=", 0]]),
                "fields": json.dumps(
                    [
                        "name",
                        "item_code",
                        "item_name",
                        "item_group",
                        "stock_uom",
                        "is_stock_item",
                        "has_batch_no",
                        "has_serial_no",
                        "description",
                        "image",
                        "modified",
                    ]
                ),
                "limit_page_length": str(max(1, min(limit, 500))),
                "limit_start": str(max(0, offset)),
                "order_by": "name asc",
            },
        )
        return cast(list[dict[str, object]], (payload or {}).get("data") or [])

    def get_items(self, search: str | None = None, limit: int = 50) -> list[dict[str, object]]:
        """List active items for the Ops Items screen (TASK-E-13)."""
        params = {
            "filters": json.dumps([["disabled", "=", 0]]),
            "fields": json.dumps(
                [
                    "name",
                    "item_code",
                    "item_name",
                    "item_group",
                    "stock_uom",
                    "is_stock_item",
                    "has_batch_no",
                    "has_serial_no",
                    "description",
                    "image",
                    "standard_rate",
                ]
            ),
            "limit_page_length": str(limit),
            "order_by": "modified desc",
        }
        if search:
            params["or_filters"] = json.dumps(
                [
                    ["item_code", "like", f"%{search}%"],
                    ["item_name", "like", f"%{search}%"],
                    ["description", "like", f"%{search}%"],
                ]
            )
        payload = self._get("/api/resource/Item", params)
        return cast(list[dict[str, object]], (payload or {}).get("data") or [])

    def get_item_prices(
        self, item_codes: list[str], price_list: str = "Standard Selling"
    ) -> dict[str, dict[str, Decimal]]:
        """Return {item_code: {uom: price}} for the requested items."""
        if not item_codes:
            return {}
        payload = self._get(
            "/api/resource/Item Price",
            {
                "filters": json.dumps(
                    [["item_code", "in", item_codes], ["price_list", "=", price_list]]
                ),
                "fields": json.dumps(["item_code", "uom", "price_list_rate"]),
                "limit_page_length": "0",
            },
        )
        prices: dict[str, dict[str, Decimal]] = {}
        for row in (payload or {}).get("data") or []:
            item_code = str(row["item_code"])
            prices.setdefault(item_code, {})[str(row["uom"])] = Decimal(str(row["price_list_rate"]))
        return prices

    def get_bins(
        self, item_codes: list[str], warehouse: str | None = None
    ) -> dict[str, dict[str, Decimal]]:
        """Return {item_code: {actual_qty, reserved_qty}} summed over bins."""
        if not item_codes:
            return {}
        filters: list[list[object]] = [["item_code", "in", item_codes]]
        if warehouse:
            filters.append(["warehouse", "=", warehouse])
        payload = self._get(
            "/api/resource/Bin",
            {
                "filters": json.dumps(filters),
                "fields": json.dumps(["item_code", "actual_qty", "reserved_qty"]),
                "limit_page_length": "0",
            },
        )
        totals: dict[str, dict[str, Decimal]] = {}
        for row in (payload or {}).get("data") or []:
            item_code = str(row["item_code"])
            bucket = totals.setdefault(
                item_code, {"actual_qty": Decimal("0"), "reserved_qty": Decimal("0")}
            )
            bucket["actual_qty"] += Decimal(str(row.get("actual_qty") or 0))
            bucket["reserved_qty"] += Decimal(str(row.get("reserved_qty") or 0))
        return totals

    def _child_rows(self, names: list[str]) -> list[dict[str, object]]:
        """Read Item Barcode rows by name.

        Frappe ignores the ``fields`` selection when listing a child table and
        returns only the row name, so each row is fetched individually.
        """
        rows: list[dict[str, object]] = []
        for name in names:
            payload = self._get("/api/resource/Item Barcode/" + name)
            if payload and payload.get("data"):
                rows.append(cast(dict[str, object], payload["data"]))
        return rows

    def get_barcodes(self, item_code: str) -> list[dict[str, object]]:
        """Return the barcode rows of one Item."""
        payload = self._get(
            "/api/resource/Item Barcode",
            {
                "filters": json.dumps([["parent", "=", item_code]]),
                "fields": json.dumps(["name"]),
                "limit_page_length": "0",
            },
        )
        names = [str(row["name"]) for row in (payload or {}).get("data") or []]
        return self._child_rows(names)

    def get_internal_barcodes(self) -> list[str]:
        """Return all barcodes in the GS1 in-store range 20-29."""
        payload = self._get(
            "/api/resource/Item Barcode",
            {
                "filters": json.dumps([["barcode", "like", "2%"]]),
                "fields": json.dumps(["name"]),
                "limit_page_length": "0",
            },
        )
        names = [str(row["name"]) for row in (payload or {}).get("data") or []]
        return [str(row["barcode"]) for row in self._child_rows(names) if row.get("barcode")]

    def add_item_barcode(self, item_code: str, barcode: str, uom: str) -> None:
        """Add a barcode row to an Item, preserving the existing rows."""
        item = self.get_item(item_code)
        rows: list[dict[str, object]] = []
        for row in cast(list[dict[str, object]], item.get("barcodes") or []):
            rows.append({key: row[key] for key in ("name", "barcode", "uom") if key in row})
        if any(str(row.get("barcode")) == barcode for row in rows):
            raise ErpNextError(f"barcode already exists on {item_code}: {barcode}")
        rows.append({"barcode": barcode, "uom": uom})
        self._put(f"/api/resource/Item/{item_code}", {"barcodes": rows})

    def get_customer(self, name: str) -> dict[str, object] | None:
        payload = self._get(f"/api/resource/Customer/{name}")
        return None if payload is None else cast(dict[str, object], payload["data"])

    # --- Ops writes (E-12/E-13): typed wrappers over submit_document. ---

    def create_purchase_invoice(self, doc: dict[str, object]) -> dict[str, object]:
        """Create and submit a Purchase Invoice (Receive with Update Stock)."""
        return self.submit_document("Purchase Invoice", doc)

    def create_stock_entry(self, doc: dict[str, object]) -> dict[str, object]:
        """Create and submit a Stock Entry (Transfer)."""
        return self.submit_document("Stock Entry", doc)

    def create_stock_reconciliation(self, doc: dict[str, object]) -> dict[str, object]:
        """Create and submit a Stock Reconciliation (Count)."""
        return self.submit_document("Stock Reconciliation", doc)

    def create_payment_entry(self, doc: dict[str, object]) -> dict[str, object]:
        """Create and submit a Payment Entry (Collect / supplier pay)."""
        return self.submit_document("Payment Entry", doc)

    def create_journal_entry(self, doc: dict[str, object]) -> dict[str, object]:
        """Create and submit a Journal Entry (Expense)."""
        return self.submit_document("Journal Entry", doc)

    def get_party_outstanding_invoices(
        self, party_type: str, party: str
    ) -> list[dict[str, object]]:
        """Submitted invoices with outstanding balance, oldest first (Collect)."""
        doctype = "Sales Invoice" if party_type == "Customer" else "Purchase Invoice"
        party_field = "customer" if party_type == "Customer" else "supplier"
        filters = [
            [party_field, "=", party],
            ["docstatus", "=", 1],
            ["outstanding_amount", ">", 0],
        ]
        payload = self._get(
            f"/api/resource/{doctype}",
            {
                "filters": json.dumps(filters),
                "fields": json.dumps(["name", "posting_date", "outstanding_amount"]),
                "order_by": "posting_date asc",
                "limit_page_length": "0",
            },
        )
        return cast(list[dict[str, object]], (payload or {}).get("data") or [])

    def get_bin_valuation(self, item_code: str, warehouse: str) -> Decimal | None:
        """Current Bin valuation rate for one item/warehouse, if a Bin exists."""
        filters = [["item_code", "=", item_code], ["warehouse", "=", warehouse]]
        payload = self._get(
            "/api/resource/Bin",
            {
                "filters": json.dumps(filters),
                "fields": json.dumps(["valuation_rate"]),
                "limit_page_length": "1",
            },
        )
        rows = (payload or {}).get("data") or []
        if not rows:
            return None
        return Decimal(str(rows[0]["valuation_rate"]))

    def submit_document(self, doctype: str, doc: dict[str, object]) -> dict[str, object]:
        response = self._http.post(f"/api/resource/{doctype}", json=doc)
        if response.status_code >= 400:
            raise ErpNextError(
                f"create {doctype} failed: {response.status_code} {response.text[:200]}"
            )
        created = response.json()["data"]
        submit = self._http.post(
            "/api/method/frappe.client.submit", data={"doc": json.dumps(created)}
        )
        if submit.status_code >= 400:
            raise ErpNextError(f"submit {doctype} failed: {submit.status_code} {submit.text[:200]}")
        return cast(dict[str, object], submit.json()["message"])
