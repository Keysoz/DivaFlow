#!/usr/bin/env python3
"""Receivable reconciliation audit (TASK-E-09).

For every customer, compares submitted Sales Invoice outstanding
(returns included, their outstanding is negative) with the General
Ledger balance on the company's default receivable account. Any party
whose two views disagree is reported and the script exits 1.

Assumption (DEC-75): the dev/store dataset is single-currency EGP, so
invoice outstanding (transaction currency) compares directly with the
base-currency GL. Non-EGP invoices are reported separately instead of
being silently compared.

Credentials from the environment, all data read-only:
  ERPNEXT_URL=... ERPNEXT_USER=... ERPNEXT_PASSWORD=... \
      python3 scripts/audit_receivable_reconciliation.py
"""

import json
import os
import sys
from collections import defaultdict
from decimal import Decimal
from typing import Any, cast

import httpx

BASE = os.environ.get("ERPNEXT_URL", "").rstrip("/")
USER = os.environ.get("ERPNEXT_USER", "")
PASSWORD = os.environ.get("ERPNEXT_PASSWORD", "")

CENT = Decimal("0.01")


def summarize(
    invoices: list[dict[str, Any]],
    gl_rows: list[dict[str, Any]],
    advances: list[dict[str, Any]],
    company_currency: str,
) -> dict[str, Any]:
    """Pure aggregation: invoice outstanding vs GL balance per party.

    Expected GL balance = invoice outstanding - unallocated Receive
    advances + unallocated Pay refunds (an unallocated advance is a
    credit on the receivable account with no invoice behind it yet).
    """
    si_by_party: dict[str, Decimal] = defaultdict(Decimal)
    foreign: list[str] = []
    for inv in invoices:
        if inv.get("currency") != company_currency:
            foreign.append(str(inv.get("name")))
            continue
        si_by_party[str(inv["customer"])] += Decimal(str(inv.get("outstanding_amount") or 0))
    gl_by_party: dict[str, Decimal] = defaultdict(Decimal)
    for row in gl_rows:
        party = row.get("party")
        if party:
            gl_by_party[str(party)] += Decimal(str(row.get("debit") or 0)) - Decimal(
                str(row.get("credit") or 0)
            )
    adv_by_party: dict[str, Decimal] = defaultdict(Decimal)
    for adv in advances:
        amount = Decimal(str(adv.get("unallocated_amount") or 0))
        if adv.get("payment_type") == "Receive":
            adv_by_party[str(adv["party"])] -= amount
        elif adv.get("payment_type") == "Pay":
            adv_by_party[str(adv["party"])] += amount
    parties = sorted(set(si_by_party) | set(gl_by_party))
    mismatches = []
    for party in parties:
        si = si_by_party.get(party, Decimal(0)).quantize(CENT)
        gl = gl_by_party.get(party, Decimal(0)).quantize(CENT)
        expected = (si + adv_by_party.get(party, Decimal(0))).quantize(CENT)
        if expected != gl:
            mismatches.append(
                {
                    "party": party,
                    "invoice_outstanding": str(si),
                    "unallocated_advance": str(adv_by_party.get(party, Decimal(0)).quantize(CENT)),
                    "expected_gl": str(expected),
                    "gl_balance": str(gl),
                }
            )
    return {
        "parties_checked": len(parties),
        "invoice_total": str(sum(si_by_party.values(), Decimal(0)).quantize(CENT)),
        "gl_total": str(sum(gl_by_party.values(), Decimal(0)).quantize(CENT)),
        "foreign_currency_invoices": foreign,
        "mismatches": mismatches,
    }


def audit(client: httpx.Client, company: str) -> dict[str, Any]:
    def get(doctype: str, filters: list[Any], fields: list[str]) -> list[dict[str, Any]]:
        response = client.get(
            f"/api/resource/{doctype}",
            params={
                "filters": json.dumps(filters),
                "fields": json.dumps(fields),
                "limit_page_length": "0",
            },
        )
        response.raise_for_status()
        return cast(list[dict[str, Any]], response.json()["data"])

    company_row = get(
        "Company",
        [["Company", "name", "=", company]],
        ["default_receivable_account", "default_currency"],
    )[0]
    account = company_row["default_receivable_account"]
    currency = company_row.get("default_currency") or "EGP"
    invoices = get(
        "Sales Invoice",
        [
            ["Sales Invoice", "company", "=", company],
            ["Sales Invoice", "docstatus", "=", 1],
        ],
        ["name", "customer", "currency", "outstanding_amount"],
    )
    gl_rows = get(
        "GL Entry",
        [
            ["GL Entry", "company", "=", company],
            ["GL Entry", "account", "=", account],
            ["GL Entry", "party_type", "=", "Customer"],
            ["GL Entry", "is_cancelled", "=", 0],
        ],
        ["party", "debit", "credit"],
    )
    advances = get(
        "Payment Entry",
        [
            ["Payment Entry", "company", "=", company],
            ["Payment Entry", "party_type", "=", "Customer"],
            ["Payment Entry", "docstatus", "=", 1],
            ["Payment Entry", "unallocated_amount", ">", 0],
        ],
        ["party", "payment_type", "unallocated_amount"],
    )
    report = summarize(invoices, gl_rows, advances, currency)
    report["company"] = company
    report["receivable_account"] = account
    return report


def main() -> int:
    if not (BASE and USER and PASSWORD):
        sys.exit("Set ERPNEXT_URL, ERPNEXT_USER and ERPNEXT_PASSWORD")
    company = os.environ.get("DIVA_COMPANY", "Diva Store Cairo")
    with httpx.Client(base_url=BASE, timeout=120) as client:
        client.post("/api/method/login", data={"usr": USER, "pwd": PASSWORD}).raise_for_status()
        report = audit(client, company)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if report["mismatches"]:
        print(f"RECEIVABLE AUDIT FAILED: {len(report['mismatches'])} party(ies) disagree")
        return 1
    print(
        f"RECEIVABLE AUDIT OK: {report['parties_checked']} part(ies), "
        f"invoices {report['invoice_total']}, GL {report['gl_total']} "
        "(net of unallocated advances)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
