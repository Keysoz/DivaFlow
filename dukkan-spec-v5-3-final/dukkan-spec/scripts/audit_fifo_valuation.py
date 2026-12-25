#!/usr/bin/env python3
"""FIFO valuation audit (TASK-E-07, RULE-COST).

Rebuilds the FIFO queue for every item/warehouse from its Stock Ledger
Entries (oldest first) and compares it with (a) the queue stored on the
latest SLE (`stock_queue`) and (b) the Bin row ERPNext maintains.
Any mismatch between the three is reported and the script exits 1.

Pure queue logic lives in `rebuild_fifo` so it is unit-tested without a
site (`tests/config/test_fifo_audit.py`). Money is Decimal throughout.

Credentials from the environment, all data read-only:
  ERPNEXT_URL=... ERPNEXT_USER=... ERPNEXT_PASSWORD=... \
      python3 scripts/audit_fifo_valuation.py

Never run against production with write credentials; reads only.
"""

import json
import os
import sys
from decimal import Decimal
from typing import Any, cast

import httpx

BASE = os.environ.get("ERPNEXT_URL", "").rstrip("/")
USER = os.environ.get("ERPNEXT_USER", "")
PASSWORD = os.environ.get("ERPNEXT_PASSWORD", "")

CENT = Decimal("0.01")
Layer = tuple[Decimal, Decimal]  # (qty, rate)


def rebuild_fifo(entries: list[dict[str, Any]]) -> list[Layer]:
    """Replay SLE movements oldest-first into FIFO layers.

    Movement quantity is the delta of `qty_after_transaction` (Stock
    Reconciliation rows carry the change there even when `actual_qty`
    is 0). Inward movements add a layer; the rate is the incoming rate,
    falling back to stock_value_difference / qty for reconciliation
    rows whose incoming rate is 0. Outward movements consume the oldest
    layers first; stock driven below zero becomes a negative layer at
    the entry's valuation rate (ERPNext's convention), which later
    inward entries absorb before forming new layers. Adjacent layers
    with the same rate are merged, matching ERPNext's stored queue.
    """
    layers: list[Layer] = []
    previous_qty = Decimal(0)
    for entry in entries:
        qty_after = Decimal(str(entry.get("qty_after_transaction") or 0))
        qty = qty_after - previous_qty
        previous_qty = qty_after
        if qty > 0:
            remaining = qty
            # Absorb an existing negative layer before adding stock.
            if layers and layers[0][0] < 0:
                take = min(remaining, -layers[0][0])
                layers[0] = (layers[0][0] + take, layers[0][1])
                remaining -= take
                if layers[0][0] == 0:
                    layers.pop(0)
            if remaining > 0:
                rate = Decimal(str(entry.get("incoming_rate") or 0))
                if rate == 0:
                    value = Decimal(str(entry.get("stock_value_difference") or 0))
                    rate = value / qty if qty else Decimal(0)
                if layers and layers[-1][1] == rate:
                    layers[-1] = (layers[-1][0] + remaining, rate)
                else:
                    layers.append((remaining, rate))
        elif qty < 0:
            remaining = -qty
            # ERPNext semantics (stock_ledger.update_queue_values): a
            # purchase return consumes the layer whose rate matches the
            # outgoing rate; every other outward entry consumes oldest
            # first (FIFOValuation.remove_stock).
            prefer_rate = None
            if entry.get("is_return_purchase"):
                prefer_rate = Decimal(str(entry.get("outgoing_rate") or 0))
            while remaining > 0 and layers:
                index = 0
                if prefer_rate is not None:
                    for idx, (_q, r) in enumerate(layers):
                        if r == prefer_rate and _q > 0:
                            index = idx
                            break
                take = min(remaining, layers[index][0]) if layers[index][0] > 0 else Decimal(0)
                if take <= 0:
                    break
                layers[index] = (layers[index][0] - take, layers[index][1])
                remaining -= take
                if layers[index][0] == 0:
                    layers.pop(index)
            if remaining > 0:
                rate = Decimal(str(entry.get("valuation_rate") or 0))
                layers.append((-remaining, rate))
    return layers


def queue_value(layers: list[Layer]) -> Decimal:
    return sum((qty * rate for qty, rate in layers), Decimal(0)).quantize(CENT)


def parse_queue(raw: Any) -> list[Layer]:
    if not raw:
        return []
    rows = json.loads(raw) if isinstance(raw, str) else raw
    return [(Decimal(str(q)), Decimal(str(r))) for q, r in rows]


def audit(client: httpx.Client) -> dict[str, Any]:
    def get(doctype: str, filters: list[Any], fields: list[str]) -> list[dict[str, Any]]:
        response = client.get(
            f"/api/resource/{doctype}",
            params={
                "filters": json.dumps(filters),
                "fields": json.dumps(fields),
                "limit_page_length": "0",
                "order_by": "creation asc",
            },
        )
        response.raise_for_status()
        return cast(list[dict[str, Any]], response.json()["data"])

    bins = get(
        "Bin",
        [],
        ["item_code", "warehouse", "actual_qty", "stock_value", "valuation_rate"],
    )
    mismatches: list[dict[str, Any]] = []
    checked = 0
    for bin_row in bins:
        item, warehouse = bin_row["item_code"], bin_row["warehouse"]
        entries = get(
            "Stock Ledger Entry",
            [
                ["Stock Ledger Entry", "item_code", "=", item],
                ["Stock Ledger Entry", "warehouse", "=", warehouse],
            ],
            [
                "actual_qty",
                "incoming_rate",
                "outgoing_rate",
                "valuation_rate",
                "qty_after_transaction",
                "stock_value_difference",
                "stock_queue",
                "voucher_type",
                "voucher_no",
            ],
        )
        if not entries:
            if (
                Decimal(str(bin_row["actual_qty"])) != 0
                or Decimal(str(bin_row["stock_value"])) != 0
            ):
                mismatches.append({"item": item, "warehouse": warehouse, "kind": "bin_without_sle"})
            continue
        # Annotate purchase returns (ERPNext consumes their matching-rate
        # layer instead of the oldest — see rebuild_fifo).
        return_cache: dict[tuple[str, str], bool] = {}
        for entry in entries:
            entry["is_return_purchase"] = False
            vtype, vno = entry.get("voucher_type"), entry.get("voucher_no")
            if vtype in ("Purchase Invoice", "Purchase Receipt") and vno:
                key = (vtype, vno)
                if key not in return_cache:
                    resp = client.get(
                        f"/api/resource/{vtype}/{vno}",
                        params={"fields": json.dumps(["is_return"])},
                    )
                    return_cache[key] = bool(
                        resp.is_success and resp.json().get("data", {}).get("is_return")
                    )
                entry["is_return_purchase"] = return_cache[key]
        checked += 1
        expected_layers = rebuild_fifo(entries)
        stored_layers = parse_queue(entries[-1].get("stock_queue"))
        bin_qty = Decimal(str(bin_row["actual_qty"]))
        bin_value = Decimal(str(bin_row["stock_value"])).quantize(CENT)
        problems = []
        if expected_layers != stored_layers:
            problems.append("fifo_queue_mismatch")
        if sum(q for q, _ in expected_layers) != bin_qty:
            problems.append("qty_mismatch")
        if queue_value(expected_layers) != bin_value:
            problems.append("value_mismatch")
        if Decimal(str(entries[-1]["qty_after_transaction"])) != bin_qty:
            problems.append("qty_after_transaction_mismatch")
        if problems:
            mismatches.append(
                {
                    "item": item,
                    "warehouse": warehouse,
                    "problems": problems,
                    "bin_qty": str(bin_qty),
                    "bin_value": str(bin_value),
                    "rebuilt_value": str(queue_value(expected_layers)),
                    "rebuilt_layers": [[str(q), str(r)] for q, r in expected_layers],
                    "stored_layers": [[str(q), str(r)] for q, r in stored_layers],
                }
            )
    return {"bins_checked": checked, "mismatches": mismatches}


def main() -> int:
    if not (BASE and USER and PASSWORD):
        sys.exit("Set ERPNEXT_URL, ERPNEXT_USER and ERPNEXT_PASSWORD")
    with httpx.Client(base_url=BASE, timeout=120) as client:
        client.post("/api/method/login", data={"usr": USER, "pwd": PASSWORD}).raise_for_status()
        report = audit(client)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if report["mismatches"]:
        print(f"FIFO AUDIT FAILED: {len(report['mismatches'])} bin(s) disagree")
        return 1
    print(
        f"FIFO AUDIT OK: {report['bins_checked']} stocked bin(s) rebuild exactly "
        "from their Stock Ledger Entries"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
