"""Data migration for the DEC-170 Arabic operational record names.

`config.yaml` can create and update records, but it cannot rename existing
documents: on an upgraded store, applying the Arabic names directly would
create a second Arabic Item Group / Warehouse / Payment Mode beside the old
English one. This script renames (or merges, when the Arabic target already
exists) every approved operational record through the ERPNext REST API, then
repairs Singles, Company warehouse defaults, legacy workspaces and dashboard
blocks left over from the Dukkan rebrand (DEC-169).

The approved map is the single source in ``rules_engine.record_names``; this
script keeps the same values local so it can run inside the ERPNext container
without installing the workspace packages (and its migration tests run with
only the standard library plus the repo's ``apply.py``).

Every step is idempotent: a second run finds no legacy names and plans no
changes. Run it before ``apply.py`` on an existing site; the wizard's
``apply_configuration`` also runs it before every first-run config apply, and
``prepare_first_run`` runs it on every stack start.

Usage (credentials from the environment, never hard-coded):
  ERPNEXT_URL=... ERPNEXT_API_KEY=... ERPNEXT_API_SECRET=... \\
    python3 infra/erpnext-config/migrate_record_names.py [--apply]

Without ``--apply`` it prints the plan only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from apply import ApiError, Client, _quoted, resolve_identity


class MigrationBlocked(RuntimeError):
    """The site cannot be migrated safely without an owner decision."""


@dataclass(frozen=True)
class Change:
    """One planned write. ``payload`` is sent as-is to the REST endpoint."""

    kind: str
    target: str
    action: str
    payload: dict[str, Any]

    def summary(self) -> str:
        return json.dumps(self.payload, ensure_ascii=False, sort_keys=True)


# Local copy of `rules_engine.record_names` (DEC-170). Keep them identical.
RECORD_RENAMES: Mapping[str, Mapping[str, str]] = {
    "Item Group": {"General": "عام"},
    "Supplier Group": {
        "Local": "محلي",
        "Import (China)": "استيراد (الصين)",
        "Shipping/Courier": "شحن وشحن سريع",
        "Packaging": "تغليف",
        "Services": "خدمات",
    },
    "Customer Group": {"Individual": "أفراد", "Commercial": "تجاري"},
    "Territory": {"Egypt": "مصر"},
    "Price List": {
        "Standard Buying": "شراء قياسي",
        "Standard Selling": "بيع قياسي",
        "Wholesale": "جملة",
    },
    "Warehouse": {
        "Stores": "المخزن",
        "Shop": "المحل",
        "Gallery": "صالة العرض",
        "Returns and Defects": "مرتجعات وتالف",
        "Goods In Transit": "بضاعة بالطريق",
        "Samples": "عينات",
    },
    "Mode of Payment": {
        "Cash": "نقدي",
        "Bank Transfer": "تحويل بنكي",
        "Card": "بطاقة",
        "Vodafone Cash": "فودافون كاش",
        "InstaPay": "إنستاباي",
        "ECash": "إي كاش",
        "WePay": "وي باي",
        "Cheque": "شيك",
        "Credit Card": "بطاقة ائتمان",
        "Bank Draft": "حوالة مصرفية",
        "Wire Transfer": "تحويل سلكي",
    },
}

LEGACY_WORKSPACES: Mapping[str, str] = {
    "Diva Store": "Dukkan",
    "Diva Reports": "Dukkan Reports",
    "Diva Guard": "Dukkan Guard",
    "Diva Analytics": "Dukkan Analytics",
}

LEGACY_CUSTOM_BLOCKS: Mapping[str, str] = {
    "DivaFlow Dashboard": "Dukkan Dashboard",
    "DivaFlow Analytics": "Dukkan Analytics",
}

LEGACY_REBRAND_RECORDS: Mapping[str, Mapping[str, str]] = {
    "Print Format": {"Diva Receipt 80mm": "Dukkan Receipt 80mm"},
    "POS Profile": {"Diva Counter": "Dukkan Counter"},
}

LEGACY_SINGLE_VALUES: tuple[tuple[str, str, str, str], ...] = (
    ("Stock Settings", "item_group", "General", "عام"),
    ("Selling Settings", "selling_price_list", "Standard Selling", "بيع قياسي"),
    ("Buying Settings", "buying_price_list", "Standard Buying", "شراء قياسي"),
)

COMPANY_WAREHOUSE_FIELDS = (
    "default_warehouse",
    "default_fg_warehouse",
    "default_wip_warehouse",
    "default_warehouse_for_sales_return",
    "default_scrap_warehouse",
    "sample_retention_warehouse",
)

# Legacy warehouse names that must be renamed through their docname.
LEGACY_WAREHOUSE_BASES: Mapping[str, str] = {
    legacy: arabic for legacy, arabic in RECORD_RENAMES["Warehouse"].items()
}


def plan_record_renames(
    existing: Mapping[str, Iterable[str]],
    renames: Mapping[str, Mapping[str, str]] = RECORD_RENAMES,
) -> list[Change]:
    """Rename each legacy record to its new name, merging if both exist."""
    changes: list[Change] = []
    for doctype, mapping in renames.items():
        if doctype == "Warehouse":
            continue
        names = {str(name) for name in existing.get(doctype, ())}
        for old, new in mapping.items():
            if old not in names or old == new:
                continue
            merge = new in names
            changes.append(
                Change(
                    "record_rename",
                    f"{doctype}: {old} -> {new}",
                    "merge" if merge else "rename",
                    {
                        "doctype": doctype,
                        "old_name": old,
                        "new_name": new,
                        "merge": 1 if merge else 0,
                    },
                )
            )
            names.discard(old)
            if not merge:
                names.add(new)
    return changes


def plan_warehouse_changes(
    warehouses: list[dict[str, Any]], company: str, abbr: str
) -> list[Change]:
    """Update Warehouse names and docnames for one company (DEC-170).

    ERPNext auto-names a Warehouse as ``{warehouse_name} - {Company.abbr}`` and
    does not enforce that equality on validate, so both fields are migrated:
    set ``warehouse_name`` to the Arabic base, then rename the docname through
    ``rename_doc`` (merging if the Arabic docname already exists) so every
    link and stock ledger row follows.
    """
    if not company or not abbr:
        return []
    company_rows = [row for row in warehouses if str(row.get("company") or "") == str(company)]
    all_names = {str(row.get("name")) for row in warehouses}
    changes: list[Change] = []
    for row in sorted(company_rows, key=lambda item: str(item.get("name"))):
        name = str(row.get("name") or "")
        if not name:
            continue
        current_name = str(row.get("warehouse_name") or "")
        docname_base = name.rsplit(" - ", 1)[0] if " - " in name else name
        target_base = LEGACY_WAREHOUSE_BASES.get(current_name) or LEGACY_WAREHOUSE_BASES.get(
            docname_base
        )
        if not target_base:
            continue
        if current_name != target_base:
            changes.append(
                Change(
                    "warehouse_name",
                    name,
                    "update",
                    {"doctype": "Warehouse", "name": name, "warehouse_name": target_base},
                )
            )
        target_docname = f"{target_base} - {abbr}"
        if name == target_docname:
            continue
        merge = target_docname in all_names
        changes.append(
            Change(
                "warehouse_rename",
                f"{name} -> {target_docname}",
                "merge" if merge else "rename",
                {
                    "doctype": "Warehouse",
                    "old_name": name,
                    "new_name": target_docname,
                    "merge": 1 if merge else 0,
                },
            )
        )
        all_names.discard(name)
        if not merge:
            all_names.add(target_docname)
    return changes


def _legacy_warehouse_docname(value: str, abbr: str) -> str:
    if not value or not abbr:
        return ""
    if value.endswith(f" - {abbr}"):
        base = value[: -(len(abbr) + 3)]
    elif " - " in value:
        base, suffix = value.rsplit(" - ", 1)
        if suffix != abbr:
            return ""
    else:
        base = value
    target = LEGACY_WAREHOUSE_BASES.get(base)
    return f"{target} - {abbr}" if target else ""


def plan_company_defaults(company: str, abbr: str, fields: Mapping[str, Any]) -> list[Change]:
    """Repoint Company warehouse defaults that still name legacy warehouses."""
    if not company or not abbr:
        return []
    desired: dict[str, Any] = {}
    for field in COMPANY_WAREHOUSE_FIELDS:
        current = str(fields.get(field) or "")
        if not current:
            continue
        target = _legacy_warehouse_docname(current, abbr)
        if target and target != current:
            desired[field] = target
    if not desired:
        return []
    return [Change("company", company, "update", desired)]


def plan_single_repairs(singles: Mapping[str, Mapping[str, Any]]) -> list[Change]:
    """Repair Singles that still hold a legacy English record name."""
    changes: list[Change] = []
    for doctype, field, old, new in LEGACY_SINGLE_VALUES:
        row = singles.get(doctype) or {}
        if str(row.get(field) or "") != old:
            continue
        changes.append(
            Change(
                "single",
                f"{doctype}.{field}",
                "update",
                {"doctype": doctype, "field": field, "value": new},
            )
        )
    return changes


def plan_desk_renames(
    doctype: str,
    names: Iterable[str],
    legacy: Mapping[str, str],
    *,
    kind_prefix: str,
) -> list[Change]:
    """Rename legacy workspaces/blocks; delete them when the new name exists."""
    present = {str(name) for name in names}
    changes: list[Change] = []
    for old, new in legacy.items():
        if old not in present:
            continue
        if new in present:
            changes.append(
                Change(
                    f"{kind_prefix}_delete",
                    f"{doctype}: {old}",
                    "delete",
                    {"doctype": doctype, "name": old},
                )
            )
        else:
            changes.append(
                Change(
                    "record_rename",
                    f"{doctype}: {old} -> {new}",
                    "rename",
                    {
                        "doctype": doctype,
                        "old_name": old,
                        "new_name": new,
                        "merge": 0,
                    },
                )
            )
        present.discard(old)
        present.add(new)
    return changes


def plan_workspace_and_block_renames(
    workspaces: Iterable[str], blocks: Iterable[str]
) -> list[Change]:
    """Legacy DEC-169 workspaces first, then their dashboard HTML blocks."""
    return plan_desk_renames(
        "Workspace", workspaces, LEGACY_WORKSPACES, kind_prefix="workspace"
    ) + plan_desk_renames(
        "Custom HTML Block", blocks, LEGACY_CUSTOM_BLOCKS, kind_prefix="custom_block"
    )


def _fetch_all(client: Client, doctype: str, fields: list[str]) -> list[dict[str, Any]]:
    path = "/api/resource/" + _quoted(doctype) + "?fields=" + _quoted(json.dumps(fields))
    path += "&limit_page_length=0"
    return list(client.get(path).get("data") or [])


def _fetch_document(client: Client, doctype: str, name: str, fields: list[str]) -> dict[str, Any]:
    path = (
        "/api/resource/"
        + _quoted(doctype)
        + "/"
        + _quoted(name)
        + "?fields="
        + _quoted(json.dumps(fields))
    )
    try:
        data = client.get(path).get("data") or {}
    except ApiError as exc:
        if exc.code == 404:
            return {}
        raise
    if isinstance(data, list):
        return dict(data[0]) if data else {}
    return dict(data)


def _fetch_single(client: Client, doctype: str, fields: list[str]) -> dict[str, Any]:
    return _fetch_document(client, doctype, doctype, fields)


def _fetch_names(client: Client, doctype: str) -> set[str]:
    rows = _fetch_all(client, doctype, ["name"])
    return {str(row["name"]) for row in rows if row.get("name") is not None}


def _fetch_warehouses(client: Client) -> list[dict[str, Any]]:
    return _fetch_all(
        client, "Warehouse", ["name", "warehouse_name", "company", "is_group", "disabled"]
    )


def resolve_optional_identity(
    client: Client, company: str | None, abbr: str | None
) -> tuple[str, str]:
    """Resolve the Company identity, or ``("", "")`` before the wizard exists."""
    if company or abbr:
        return resolve_identity(client, company, abbr)
    defaults = (
        client.get(
            "/api/resource/" + _quoted("Global Defaults") + "/" + _quoted("Global Defaults")
        ).get("data")
        or {}
    )
    if not defaults.get("default_company"):
        return "", ""
    return resolve_identity(client, None, None)


def collect_changes(client: Client, company: str, abbr: str) -> list[Change]:
    """Fetch the live state and return the complete DEC-170 plan."""
    existing: dict[str, set[str]] = {}
    for doctype in (*RECORD_RENAMES, *LEGACY_REBRAND_RECORDS):
        if doctype == "Warehouse":
            continue
        existing[doctype] = _fetch_names(client, doctype)
    warehouses = _fetch_warehouses(client)

    if not company or not abbr:
        legacy = [
            row
            for row in warehouses
            if str(row.get("warehouse_name") or "") in LEGACY_WAREHOUSE_BASES
            or (str(row.get("name") or "").rsplit(" - ", 1)[0] in LEGACY_WAREHOUSE_BASES)
        ]
        if legacy and not company:
            names = ", ".join(sorted(str(row.get("name")) for row in legacy))
            raise MigrationBlocked(
                "Legacy warehouses exist but the site has no Company abbreviation "
                f"to build their Arabic docnames: {names}. Set the default Company "
                "(or pass --company and --abbr) and re-run."
            )

    changes = plan_record_renames(existing)
    changes.extend(plan_record_renames(existing, LEGACY_REBRAND_RECORDS))
    if company and abbr:
        changes.extend(plan_warehouse_changes(warehouses, company, abbr))
        company_row = _fetch_document(client, "Company", company, list(COMPANY_WAREHOUSE_FIELDS))
        changes.extend(plan_company_defaults(company, abbr, company_row))

    singles: dict[str, dict[str, Any]] = {}
    for doctype, field, _old, _new in LEGACY_SINGLE_VALUES:
        if doctype not in singles:
            singles[doctype] = _fetch_single(client, doctype, [field])
    changes.extend(plan_single_repairs(singles))

    workspaces = _fetch_names(client, "Workspace")
    blocks = _fetch_names(client, "Custom HTML Block")
    changes.extend(plan_workspace_and_block_renames(workspaces, blocks))
    return changes


def apply_change(client: Client, change: Change) -> None:
    """Write one planned change through the ERPNext REST API."""
    if change.kind == "record_rename":
        client.post("/api/method/frappe.client.rename_doc", change.payload, retry=False)
        return
    if change.kind == "warehouse_rename":
        # Warehouse has `allow_rename=0` in the standard DocType metadata, so
        # `frappe.client.rename_doc` refuses with "{0} not allowed to be
        # renamed". The whitelisted core endpoint `frappe.rename_doc` exposes
        # the documented `force` flag for administrator migrations; it still
        # checks write permission and updates every Link field and tree link.
        payload = change.payload
        client.post(
            "/api/method/frappe.rename_doc",
            {
                "doctype": payload["doctype"],
                "old": payload["old_name"],
                "new": payload["new_name"],
                "merge": payload["merge"],
                "force": 1,
                "show_alert": 0,
            },
            retry=False,
        )
        return
    if change.kind == "warehouse_name":
        name = str(change.payload["name"])
        client.put(
            "/api/resource/" + _quoted("Warehouse") + "/" + _quoted(name),
            {"warehouse_name": change.payload["warehouse_name"]},
        )
        return
    if change.kind == "single":
        doctype = str(change.payload["doctype"])
        field = str(change.payload["field"])
        client.put(
            "/api/resource/" + _quoted(doctype) + "/" + _quoted(doctype),
            {field: change.payload["value"]},
        )
        return
    if change.kind == "company":
        client.put(
            "/api/resource/" + _quoted("Company") + "/" + _quoted(change.target),
            dict(change.payload),
        )
        return
    if change.kind in {"workspace_delete", "custom_block_delete"}:
        doctype = str(change.payload["doctype"])
        name = str(change.payload["name"])
        client.delete("/api/resource/" + _quoted(doctype) + "/" + _quoted(name))
        return
    raise ValueError(f"unknown change kind: {change.kind}")


TRANSIENT_API_MARKERS = ("QueryDeadlockError", "Deadlock", "Lock wait timeout")
RETRY_DELAYS = (1, 2, 4)


def _is_transient_api_error(exc: ApiError) -> bool:
    return exc.code in {502, 503, 504} or any(
        marker in str(exc) for marker in TRANSIENT_API_MARKERS
    )


def apply_plan(client: Client, company: str, abbr: str, changes: list[Change]) -> int:
    """Apply a plan, re-planning after bounded transient errors.

    A concurrent Frappe request can update the User session row and surface a
    ``QueryDeadlockError`` after the rename already committed. Re-fetching the
    plan tells us whether the change still needs to run before retrying; real
    errors and exhausted retries are raised explicitly.
    """
    for change in changes:
        for attempt in range(len(RETRY_DELAYS) + 1):
            try:
                apply_change(client, change)
                break
            except ApiError as exc:
                if not _is_transient_api_error(exc):
                    raise
                remaining = collect_changes(client, company, abbr)
                if change not in remaining:
                    break
                if attempt == len(RETRY_DELAYS):
                    raise
                print(
                    f"transient error in {change.kind} {change.target}; retrying",
                    file=sys.stderr,
                )
                time.sleep(RETRY_DELAYS[attempt])
    return len(changes)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    parser.add_argument("--company", help="Company name (default: the site's company)")
    parser.add_argument("--abbr", help="Company abbreviation (default: the site's abbreviation)")
    args = parser.parse_args()

    base = os.environ.get("ERPNEXT_URL", "").rstrip("/")
    if not base:
        sys.exit("Set ERPNEXT_URL")

    client = Client(base)
    key, secret = os.environ.get("ERPNEXT_API_KEY"), os.environ.get("ERPNEXT_API_SECRET")
    if key and secret:
        client.headers["Authorization"] = f"token {key}:{secret}"
    else:
        user, password = os.environ.get("ERPNEXT_USER"), os.environ.get("ERPNEXT_PASSWORD")
        if not (user and password):
            sys.exit("Set ERPNEXT_API_KEY/ERPNEXT_API_SECRET or ERPNEXT_USER/ERPNEXT_PASSWORD")
        try:
            client.post("/api/method/login", {"usr": user, "pwd": password})
        except ApiError as exc:
            sys.exit(f"login failed: {exc}")

    company, abbr = resolve_optional_identity(client, args.company, args.abbr)
    try:
        changes = collect_changes(client, company, abbr)
    except MigrationBlocked as exc:
        print(str(exc), file=sys.stderr)
        return 2
    for change in changes:
        print(f"{change.action:8} {change.kind:22} {change.target}  {change.summary()}")
    print(f"\n{len(changes)} change(s)")

    if args.apply and changes:
        apply_plan(client, company, abbr, changes)
        print("applied")
    elif not args.apply:
        print("dry run (use --apply to write)")
    else:
        print("nothing to do")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
