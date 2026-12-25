"""Idempotent ERPNext configuration (TASK-E-03, E-04, E-05, E-02, E-16).

Applies a declarative config (property setters, single-doctype settings,
records and workspace visibility) through the ERPNext REST API, with a dry-run
diff by default. Re-running must change nothing (idempotent). Configuration is
stored as data; no core code is touched.

Usage (credentials from the environment, never hard-coded):
  ERPNEXT_URL=... ERPNEXT_API_KEY=... ERPNEXT_API_SECRET=... \
    python3 infra/erpnext-config/apply.py --config infra/erpnext-config/config.yaml [--apply]
  ERPNEXT_URL=... ERPNEXT_USER=... ERPNEXT_PASSWORD=... (session login fallback)
"""

import argparse
import hashlib
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class Action:
    kind: str
    target: str
    action: str
    current: Any = None
    desired: Any = None


def _normalize(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)) and float(value).is_integer():
        return str(int(value))
    return str(value)


def _split_existing_property_setter(current: Any) -> tuple[Any, Any]:
    """Accept either a raw value (tests) or a (value, property_type) pair."""
    if isinstance(current, tuple) and len(current) == 2:
        return current[0], current[1]
    return current, None


def plan_property_setters(
    entries: list[dict[str, Any]], existing: dict[tuple[str, str, str], Any]
) -> list[Action]:
    actions: list[Action] = []
    for entry in entries:
        key = (entry["doctype"], entry["fieldname"], entry["property"])
        target = ".".join(key)
        desired = _normalize(entry["value"])
        if key not in existing:
            actions.append(Action("property_setter", target, "create", None, desired))
            continue
        current_value, current_type = _split_existing_property_setter(existing[key])
        desired_type = entry.get("property_type")
        # A wrong property_type (for example "Check" on a Link default)
        # casts the stored value in Meta and silently breaks the setting.
        type_mismatch = (
            desired_type is not None
            and current_type is not None
            and str(current_type) != str(desired_type)
        )
        if _normalize(current_value) != desired or type_mismatch:
            actions.append(Action("property_setter", target, "update", current_value, desired))
        else:
            actions.append(Action("property_setter", target, "noop", current_value, desired))
    return actions


def plan_removed_property_setters(
    entries: list[dict[str, Any]], existing: dict[tuple[str, str, str], Any]
) -> list[Action]:
    """Delete Property Setter rows listed under removed_property_setters.

    Removing an entry from ``property_setters`` alone leaves the live row in
    place, so a revert lists the keys here instead; the planner reports
    ``delete`` only while the row still exists and ``noop`` afterwards.
    """
    actions: list[Action] = []
    for entry in entries:
        key = (entry["doctype"], entry["fieldname"], entry["property"])
        target = ".".join(key)
        if key not in existing:
            actions.append(Action("property_setter", target, "noop", None, None))
            continue
        current_value, _current_type = _split_existing_property_setter(existing[key])
        actions.append(Action("property_setter", target, "delete", current_value, None))
    return actions


def plan_workspaces(entries: list[dict[str, Any]], existing: dict[str, str]) -> list[Action]:
    actions: list[Action] = []
    for entry in entries:
        name = entry["name"]
        desired = _normalize(entry.get("hidden", True))
        if name not in existing:
            actions.append(Action("workspace", name, "missing", None, desired))
        elif _normalize(existing[name]) != desired:
            actions.append(Action("workspace", name, "update", existing[name], desired))
        else:
            actions.append(Action("workspace", name, "noop", existing[name], desired))
    return actions


def plan_singles(
    entries: list[dict[str, Any]], existing: dict[tuple[str, str], str]
) -> list[Action]:
    actions: list[Action] = []
    for entry in entries:
        key = (entry["doctype"], entry["field"])
        target = f"{key[0]}.{key[1]}"
        desired = _normalize(entry["value"])
        if key not in existing:
            actions.append(Action("single", target, "create", None, desired))
        elif _normalize(existing[key]) != desired:
            actions.append(Action("single", target, "update", existing[key], desired))
        else:
            actions.append(Action("single", target, "noop", existing[key], desired))
    return actions


PERMISSION_FLAGS = (
    "read",
    "write",
    "create",
    "select",
    "delete",
    "submit",
    "cancel",
    "amend",
    "print",
    "email",
    "report",
    "import",
    "export",
    "share",
)

# Rows owned by the POS Next app; never overwrite them, even if a future
# vendor release also ships a standard DocPerm row for the same role.
VENDOR_ONLY_ROLES = frozenset({"POSNext Cashier", "Nexus POS Manager"})


def _perm_key(row: dict[str, Any]) -> tuple[str, str, int]:
    return (str(row["parent"]), str(row["role"]), int(row.get("permlevel") or 0))


def plan_permission_mirrors(
    standard: dict[tuple[str, str, int], dict[str, Any]],
    custom: dict[tuple[str, str, int], dict[str, Any]],
) -> list[Action]:
    """Re-create standard DocPerm rows that Custom DocPerm rows have shadowed.

    Installing POS Next writes Custom DocPerm rows. Frappe then ignores the
    standard DocPerm table for those doctypes, so every role without a custom
    row loses access (TASK-E-16 / DEC-72). Mirroring the standard rows restores
    ERPNext's documented role baseline; vendor-only roles (POSNext Cashier,
    Nexus POS Manager) have no standard row and are left untouched.
    """
    actions: list[Action] = []
    for key, row in standard.items():
        if key[1] in VENDOR_ONLY_ROLES:
            continue
        target = "::".join([key[0], key[1], str(key[2])])
        wanted = {flag: int(row.get(flag) or 0) for flag in PERMISSION_FLAGS}
        if key not in custom:
            actions.append(Action("docperm", target, "create", None, wanted))
            continue
        current = {flag: int(custom[key].get(flag) or 0) for flag in PERMISSION_FLAGS}
        if current != wanted:
            actions.append(
                Action(
                    "docperm",
                    target,
                    "update",
                    {"name": custom[key].get("name"), **current},
                    wanted,
                )
            )
        else:
            actions.append(Action("docperm", target, "noop", current, wanted))
    return actions


CUSTOM_FIELD_FIELDS = (
    "label",
    "fieldtype",
    "default",
    "insert_after",
    "allow_in_quick_entry",
    "no_copy",
    "description",
    "options",
    "reqd",
    "read_only",
    "hidden",
    "unique",
    "search_index",
    "in_global_search",
    "in_list_view",
    "in_standard_filter",
)


def plan_custom_fields(
    entries: list[dict[str, Any]], existing: dict[tuple[str, str], dict[str, Any]]
) -> list[Action]:
    actions: list[Action] = []
    for entry in entries:
        key = (str(entry["dt"]), str(entry["fieldname"]))
        target = f"{key[0]}::{key[1]}"
        desired = {name: entry[name] for name in CUSTOM_FIELD_FIELDS if name in entry}
        if key not in existing:
            actions.append(Action("custom_field", target, "create", None, desired))
            continue
        current = existing[key]
        if any(
            _normalize(current.get(name)) != _normalize(value) for name, value in desired.items()
        ):
            actions.append(
                Action(
                    "custom_field",
                    target,
                    "update",
                    {"name": current.get("name"), **_summary(desired)},
                    desired,
                )
            )
        else:
            actions.append(Action("custom_field", target, "noop", _summary(desired), desired))
    return actions


def order_custom_field_actions(
    actions: list[Action], setter_entries: list[dict[str, Any]]
) -> list[Action]:
    """Create fields named by DocType ``search_fields``/``title_field`` setters first.

    Creating a Custom Field validates the whole DocType (Frappe's
    ``validate_fields_for_doctype``), including the ``search_fields`` and
    ``title_field`` property setters. The planner now applies custom fields
    before property setters, so a fresh site never carries a setter naming a
    missing field. A site already configured by the older order may,
    however, hold such a setter (the Windows first-run failure): creating
    the referenced field first passes, because its row is in the database
    by validation time, and the remaining fields then validate too.
    """
    priority: dict[tuple[str, str], int] = {}
    for entry in setter_entries:
        if entry.get("fieldname") or entry.get("property") not in {"search_fields", "title_field"}:
            continue
        for token in str(entry.get("value") or "").split(","):
            fieldname = token.strip().strip("\"'[]")
            if fieldname and (entry["doctype"], fieldname) not in priority:
                priority[(entry["doctype"], fieldname)] = len(priority)

    def rank(item: tuple[int, Action]) -> tuple[int, int]:
        index, action = item
        dt, _, fieldname = action.target.partition("::")
        position = priority.get((dt, fieldname))
        return (0, position) if position is not None else (1, index)

    return [action for _, action in sorted(enumerate(actions), key=rank)]


def _record_key(entry: dict[str, Any]) -> str:
    doctype = str(entry["doctype"])
    return doctype + "::" + json.dumps(entry["match"], sort_keys=True)


def _role_children_rows(
    spec: dict[str, Any], role_users: dict[str, list[str]]
) -> list[dict[str, Any]]:
    """Resolve a children_from_roles spec into child table rows.

    Users are site-specific and never listed in git, so rows are built from
    enabled users holding the configured roles plus any explicit docnames.
    The result is sorted so repeated runs are stable.
    """
    users = {str(user) for user in spec.get("include_users") or []}
    for role in spec.get("roles") or []:
        users.update(str(user) for user in role_users.get(str(role), []))
    extra = {key: value for key, value in (spec.get("set") or {}).items() if key != "user"}
    return [{"user": user, **extra} for user in sorted(users)]


def _desired_children(
    entry: dict[str, Any], role_users: dict[str, list[str]]
) -> dict[str, list[dict[str, Any]]]:
    children = {
        str(key): [dict(row) for row in rows] for key, rows in (entry.get("children") or {}).items()
    }
    for key, spec in (entry.get("children_from_roles") or {}).items():
        if key in children:
            raise ValueError(f"Record {entry.get('match')} defines child table {key} twice")
        children[str(key)] = _role_children_rows(spec, role_users)
    return children


PRINT_FORMAT_FIELDS = (
    "doc_type",
    "print_format_type",
    "standard",
    "custom_format",
    "default_print_language",
    "disabled",
    "pdf_generator",
)


def _html_digest(html: str) -> str:
    return hashlib.sha256(html.strip().encode("utf-8")).hexdigest()


def plan_print_formats(
    entries: list[dict[str, Any]], existing: dict[str, dict[str, Any]]
) -> list[Action]:
    actions: list[Action] = []
    for entry in entries:
        name = str(entry["name"])
        desired = {
            "doc_type": entry["doc_type"],
            "print_format_type": "Jinja",
            "standard": "No",
            "custom_format": 1,
            "default_print_language": "ar",
            # DEC-135: Dukkan formats render server-side PDFs with Chromium
            # (wkhtmltopdf's old Qt WebKit breaks the flex layouts and
            # ignores the bundled woff2 Cairo fonts).
            "pdf_generator": entry.get("pdf_generator", "chrome"),
            "disabled": 0,
            "html": entry["html"],
            "_html_sha": _html_digest(entry["html"]),
        }
        if name not in existing:
            actions.append(Action("print_format", name, "create", None, desired))
            continue
        current = existing[name]
        changed = (
            any(
                _normalize(current.get(field_name)) != _normalize(desired[field_name])
                for field_name in PRINT_FORMAT_FIELDS
            )
            or _html_digest(current.get("html") or "") != desired["_html_sha"]
        )
        shown = {"name": current.get("name"), **_summary(desired)}
        if changed:
            actions.append(Action("print_format", name, "update", shown, desired))
        else:
            actions.append(Action("print_format", name, "noop", shown, desired))
    return actions


def _summary(values: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if key not in {"_html_sha", "html"}}


def _rows_equal(current: Any, desired: list[dict[str, Any]]) -> bool:
    """Compare child-table rows as an order-independent multiset.

    Server-added fields (name, idx, parent, ...) are ignored so a second run is
    a no-op even though Frappe returns extra columns for every child row. Row
    order is not significant, so a server-side reorder does not cause a
    perpetual update.
    """
    current_rows = current or []
    if not isinstance(current_rows, list) or len(current_rows) != len(desired):
        return False
    if any(not isinstance(row, dict) for row in current_rows):
        return False
    keys = sorted({key for row in desired for key in row})

    def signature(row: dict[str, Any]) -> str:
        return json.dumps(
            {key: _normalize(row.get(key)) for key in keys},
            sort_keys=True,
            ensure_ascii=False,
        )

    return sorted(signature(row) for row in current_rows) == sorted(
        signature(row) for row in desired
    )


def plan_records(
    entries: list[dict[str, Any]],
    existing: dict[str, dict[str, Any]],
    role_users: dict[str, list[str]] | None = None,
) -> list[Action]:
    role_users = role_users or {}
    actions: list[Action] = []
    for entry in entries:
        key = _record_key(entry)
        kind = "record:" + entry["doctype"]
        if entry.get("delete"):
            if key in existing:
                actions.append(Action(kind, key, "delete", existing[key], None))
            else:
                actions.append(
                    Action(
                        kind,
                        key,
                        "noop",
                        None,
                        {"_note": "missing; delete -> already absent"},
                    )
                )
            continue
        flat = entry.get("set") or {}
        children = _desired_children(entry, role_users)
        desired: dict[str, Any] = {k: _normalize(v) for k, v in flat.items()}
        for child_key, rows in children.items():
            desired[child_key] = [
                {row_key: _normalize(row_value) for row_key, row_value in row.items()}
                for row in rows
            ]
        if key not in existing:
            if not entry.get("create", True):
                # create: false — the pipeline only updates records that already
                # exist (e.g. a named staff user); a missing record is left alone.
                actions.append(
                    Action(
                        kind,
                        key,
                        "noop",
                        None,
                        {"_note": "missing; create: false -> skipped"},
                    )
                )
                continue
            actions.append(Action(kind, key, "create", None, desired))
            continue
        current = existing[key]
        changed = any(_normalize(current.get(k)) != _normalize(v) for k, v in flat.items()) or any(
            not _rows_equal(current.get(child_key), rows) for child_key, rows in children.items()
        )
        if changed:
            actions.append(Action(kind, key, "update", current, desired))
        else:
            actions.append(Action(kind, key, "noop", current, desired))
    return actions


def plan_record_sweeps(
    entries: list[dict[str, Any]], existing: dict[str, list[dict[str, Any]]]
) -> list[Action]:
    """Bulk-disable records that carry a plain on/off field (e.g. UOM.enabled).

    `keep` lists the record names that stay untouched; every other row gets
    `set` applied. Missing records and kept rows produce no action so the
    sweep stays idempotent across fresh installs and existing sites.
    """
    actions: list[Action] = []
    for entry in entries:
        doctype = str(entry["doctype"])
        keep = {str(name) for name in entry.get("keep") or []}
        match = entry.get("match") or {}
        values = entry.get("set") or {}
        for row in existing.get(doctype, []):
            name = str(row.get("name"))
            if name in keep:
                continue
            if any(_normalize(row.get(key)) != _normalize(value) for key, value in match.items()):
                continue
            current = {key: row.get(key) for key in values}
            if any(
                _normalize(current.get(key)) != _normalize(value) for key, value in values.items()
            ):
                action = "update"
            else:
                action = "noop"
            actions.append(
                Action(
                    "record_sweep",
                    f"{doctype}::{name}",
                    action,
                    current,
                    dict(values),
                )
            )
    return actions


class ApiError(RuntimeError):
    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


TRANSIENT_STATUS_CODES = {502, 503, 504}
RETRY_DELAYS = (2, 4, 8, 16, 30)


@dataclass
class Client:
    base: str
    headers: dict[str, str] = field(default_factory=dict)
    opener: urllib.request.OpenerDirector = field(init=False)

    def __post_init__(self) -> None:
        cooker = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cooker))

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        retry: bool = True,
    ) -> Any:
        data = None
        headers = dict(self.headers)
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        # A config run makes ~1,200 requests; a backend restart or a worker
        # recycle mid-run surfaces as nginx 502/503/504 (or a refused
        # connection) and must not abort the whole plan. Retry those
        # transient failures with backoff; real 4xx/5xx errors still fail fast.
        # Non-idempotent writes can opt out (`retry=False`) so a lost response
        # never duplicates a created document.
        attempts = len(RETRY_DELAYS) + 1 if retry else 1
        for attempt in range(attempts):
            request = urllib.request.Request(
                self.base + path, data=data, headers=headers, method=method
            )
            try:
                with self.opener.open(request, timeout=120) as response:
                    return json.loads(response.read() or b"{}")
            except urllib.error.HTTPError as exc:
                if exc.code not in TRANSIENT_STATUS_CODES or attempt == attempts - 1:
                    message = f"{method} {path} failed: {exc.code} {exc.read()[:200]!r}"
                    raise ApiError(message, exc.code) from exc
            except urllib.error.URLError as exc:
                if attempt == attempts - 1:
                    raise ApiError(f"{method} {path} failed: {exc.reason}", 0) from exc
            if attempt < attempts - 1:
                time.sleep(RETRY_DELAYS[attempt])

    def get(self, path: str) -> Any:
        return self._request("GET", path)

    def put(self, path: str, payload: dict[str, Any]) -> Any:
        return self._request("PUT", path, payload)

    def post(self, path: str, payload: dict[str, Any], *, retry: bool = True) -> Any:
        return self._request("POST", path, payload, retry=retry)

    def delete(self, path: str) -> Any:
        return self._request("DELETE", path)


def _quoted(value: str) -> str:
    return urllib.parse.quote(value)


def _query(filters: list[list[Any]], fields: list[str]) -> str:
    return "?filters=" + _quoted(json.dumps(filters)) + "&fields=" + _quoted(json.dumps(fields))


def fetch_existing_property_setters(
    client: Client, entries: list[dict[str, Any]]
) -> dict[tuple[str, str, str], tuple[str, str]]:
    existing: dict[tuple[str, str, str], tuple[str, str]] = {}
    for entry in entries:
        if not entry.get("fieldname"):
            # DocType-level setter (e.g. Item.search_fields): rows carry a
            # null field_name, so match on doctype_or_field instead.
            filters = [
                ["doc_type", "=", entry["doctype"]],
                ["property", "=", entry["property"]],
                ["doctype_or_field", "=", "DocType"],
            ]
        else:
            filters = [
                ["doc_type", "=", entry["doctype"]],
                ["field_name", "=", entry["fieldname"]],
                ["property", "=", entry["property"]],
            ]
        rows = client.get(
            "/api/resource/"
            + _quoted("Property Setter")
            + _query(filters, ["name", "value", "property_type"])
        )["data"]
        if rows:
            existing[(entry["doctype"], entry["fieldname"], entry["property"])] = (
                rows[0].get("value") or "",
                rows[0].get("property_type") or "",
            )
    return existing


def fetch_existing_workspaces(client: Client, names: list[str]) -> dict[str, str]:
    existing: dict[str, str] = {}
    for name in names:
        try:
            data = client.get("/api/resource/Workspace/" + _quoted(name))["data"]
        except ApiError as exc:
            if exc.code != 404:
                raise
            continue
        existing[name] = _normalize(data.get("is_hidden", 0))
    return existing


def fetch_existing_singles(
    client: Client, entries: list[dict[str, Any]]
) -> dict[tuple[str, str], str]:
    existing: dict[tuple[str, str], str] = {}
    for entry in entries:
        doctype = entry["doctype"]
        data = client.get("/api/resource/" + _quoted(doctype) + "/" + _quoted(doctype))["data"]
        existing[(doctype, entry["field"])] = data.get(entry["field"])
    return existing


def fetch_existing_custom_fields(
    client: Client, entries: list[dict[str, Any]]
) -> dict[tuple[str, str], dict[str, Any]]:
    existing: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in entries:
        filters = [["dt", "=", entry["dt"]], ["fieldname", "=", entry["fieldname"]]]
        rows = client.get(
            "/api/resource/"
            + _quoted("Custom Field")
            + _query(filters, ["name", *CUSTOM_FIELD_FIELDS])
            + "&limit_page_length=0"
        )["data"]
        if rows:
            existing[(str(entry["dt"]), str(entry["fieldname"]))] = rows[0]
    return existing


def fetch_existing_records(
    client: Client, entries: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    existing: dict[str, dict[str, Any]] = {}
    for entry in entries:
        doctype = entry["doctype"]
        match = entry.get("match") or {}
        filters = [[k, "=", v] for k, v in match.items()]
        fields: list[str] = []
        for name in (
            "name",
            *match.keys(),
            *(entry.get("set") or {}).keys(),
            *(entry.get("children") or {}).keys(),
            *(entry.get("children_from_roles") or {}).keys(),
        ):
            if name not in fields:
                fields.append(name)
        rows = client.get("/api/resource/" + _quoted(doctype) + _query(filters, fields))["data"]
        if rows:
            record = rows[0]
            if entry.get("children") or entry.get("children_from_roles"):
                # The list endpoint omits child tables; fetch the document so
                # a second run compares the real rows instead of None.
                record = client.get(
                    "/api/resource/" + _quoted(doctype) + "/" + _quoted(str(record["name"]))
                )["data"]
            existing[_record_key(entry)] = record
    return existing


def fetch_role_users(client: Client, records: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Enabled User docnames that hold each role used by children_from_roles.

    `Has Role` also has rows whose parent is a Page/Report/Workspace; only
    parents that are enabled users count. Disabled and Website users are
    excluded so the POS Profile never lists someone who cannot log in.
    """
    specs = [
        spec for entry in records for spec in (entry.get("children_from_roles") or {}).values()
    ]
    roles = sorted({str(role) for spec in specs for role in (spec.get("roles") or [])})
    if not roles:
        return {}
    rows = client.get(
        "/api/resource/"
        + _quoted("Has Role")
        + _query([["role", "in", roles]], ["parent", "role"])
        + "&limit_page_length=0"
    )["data"]
    users = client.get(
        "/api/resource/"
        + _quoted("User")
        + _query([["enabled", "=", 1], ["user_type", "=", "System User"]], ["name"])
        + "&limit_page_length=0"
    )["data"]
    enabled = {str(row["name"]) for row in users}
    by_role: dict[str, set[str]] = {role: set() for role in roles}
    for row in rows:
        parent = str(row.get("parent"))
        role = str(row.get("role"))
        if parent in enabled and role in by_role:
            by_role[role].add(parent)
    return {role: sorted(members) for role, members in by_role.items()}


def fetch_existing_sweeps(
    client: Client, entries: list[dict[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    existing: dict[str, list[dict[str, Any]]] = {}
    by_doctype: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_doctype.setdefault(str(entry["doctype"]), []).append(entry)
    for doctype, related in by_doctype.items():
        fields: list[str] = ["name"]
        for entry in related:
            for name in entry.get("match") or {}:
                if name not in fields:
                    fields.append(name)
            for name in entry.get("set") or {}:
                if name not in fields:
                    fields.append(name)
        existing[doctype] = client.get(
            "/api/resource/"
            + _quoted(doctype)
            + "?fields="
            + _quoted(json.dumps(fields))
            + "&limit_page_length=0"
        )["data"]
    return existing


def fetch_user_roles(client: Client, entries: list[dict[str, Any]]) -> dict[str, Any]:
    """The "roles" child rows of each named user, or None when the user is absent.

    The config names staff by USERNAME: the shop staff log in by username on
    every site while the docname may be an email there. Resolve by username
    first and fall back to the docname; the resolved docname travels back with
    the roles because the update must target it."""

    out: dict[str, Any] = {}
    for entry in entries:
        user = str(entry["user"])
        out[user] = _user_document(client, user)
    return out


def _user_document(client: Client, user: str) -> dict[str, Any] | None:
    """A User document resolved by username or docname, with its roles."""
    filters = [["username", "=", user]]
    rows = client.get("/api/resource/User" + _query(filters, ["name"]))["data"]
    docname = str(rows[0]["name"]) if rows else user
    try:
        doc = client.get("/api/resource/User/" + _quoted(docname))["data"]
    except ApiError as exc:
        if exc.code != 404:
            raise
        return None
    return {"__docname__": str(doc["name"]), "roles": list(doc.get("roles") or [])}


def plan_user_roles(entries: list[dict[str, Any]], existing: dict[str, Any]) -> list[Action]:
    """Additive role seeding (DEC-104): add missing roles, never remove any."""
    actions: list[Action] = []
    for entry in entries:
        user = str(entry["user"])
        wanted = sorted({_normalize(role) for role in entry["roles"]})
        row = existing.get(user)
        if row is None:
            actions.append(
                Action("user_roles", user, "noop", None, {"_note": "user missing -> skipped"})
            )
            continue
        docname = str(row["__docname__"])
        current_rows = list(row["roles"])
        current = {str(line["role"]) for line in current_rows}
        missing = [role for role in wanted if role not in current]
        summary = {"name": docname, "roles": wanted}
        actions.append(
            Action(
                "user_roles",
                docname,
                "update" if missing else "noop",
                {"roles": current_rows},
                summary,
            )
        )
    return actions


def fetch_standard_permissions(
    client: Client, doctypes: list[str]
) -> dict[tuple[str, str, int], dict[str, Any]]:
    if not doctypes:
        return {}
    fields = ["parent", "role", "permlevel", *PERMISSION_FLAGS]
    filters = [["parent", "in", doctypes]]
    rows = client.get(
        "/api/resource/" + _quoted("DocPerm") + _query(filters, fields) + "&limit_page_length=0"
    )["data"]
    return {_perm_key(row): row for row in rows}


def fetch_custom_permissions(
    client: Client, doctypes: list[str]
) -> dict[tuple[str, str, int], dict[str, Any]]:
    if not doctypes:
        return {}
    filters = [["parent", "in", doctypes]]
    rows = client.get(
        "/api/resource/"
        + _quoted("Custom DocPerm")
        + _query(filters, ["name", "parent", "role", "permlevel", *PERMISSION_FLAGS])
        + "&limit_page_length=0"
    )["data"]
    return {_perm_key(row): row for row in rows}


def fetch_existing_print_formats(client: Client, names: list[str]) -> dict[str, dict[str, Any]]:
    existing: dict[str, dict[str, Any]] = {}
    for name in names:
        try:
            existing[name] = client.get(
                "/api/resource/" + _quoted("Print Format") + "/" + _quoted(name)
            )["data"]
        except ApiError as exc:
            if exc.code != 404:
                raise
    return existing


def apply_actions(
    client: Client,
    actions: list[Action],
    entries_by_target: dict[str, dict[str, Any]],
    singles_by_target: dict[str, dict[str, Any]],
    records_by_key: dict[str, dict[str, Any]],
    role_users: dict[str, list[str]] | None = None,
) -> None:
    role_users = role_users or {}
    for action in actions:
        if action.action in {"noop", "missing"}:
            continue
        if action.kind == "property_setter":
            doctype, fieldname, prop = action.target.split(".")
            entry = entries_by_target.get(action.target, {})
            payload = {
                "doctype": "Property Setter",
                "doctype_or_field": entry.get("doctype_or_field")
                or ("DocType" if not fieldname else "DocField"),
                "doc_type": doctype,
                "field_name": fieldname or None,
                "property": prop,
                "value": action.desired,
                "property_type": entry.get("property_type", "Check"),
            }
            if action.action == "delete":
                if fieldname:
                    filters = [
                        ["doc_type", "=", doctype],
                        ["field_name", "=", fieldname],
                        ["property", "=", prop],
                    ]
                else:
                    filters = [
                        ["doc_type", "=", doctype],
                        ["property", "=", prop],
                        ["doctype_or_field", "=", "DocType"],
                    ]
                rows = client.get(
                    "/api/resource/" + _quoted("Property Setter") + _query(filters, ["name"])
                )["data"]
                client.delete(
                    "/api/resource/" + _quoted("Property Setter") + "/" + _quoted(rows[0]["name"])
                )
            elif action.action == "create":
                client.post("/api/resource/" + _quoted("Property Setter"), payload, retry=False)
            else:
                if fieldname:
                    filters = [
                        ["doc_type", "=", doctype],
                        ["field_name", "=", fieldname],
                        ["property", "=", prop],
                    ]
                else:
                    filters = [
                        ["doc_type", "=", doctype],
                        ["property", "=", prop],
                        ["doctype_or_field", "=", "DocType"],
                    ]
                rows = client.get(
                    "/api/resource/" + _quoted("Property Setter") + _query(filters, ["name"])
                )["data"]
                payload = {"value": action.desired}
                if entry.get("property_type"):
                    payload["property_type"] = entry["property_type"]
                client.put(
                    "/api/resource/" + _quoted("Property Setter") + "/" + _quoted(rows[0]["name"]),
                    payload,
                )
        elif action.kind == "workspace":
            client.put(
                "/api/resource/Workspace/" + _quoted(action.target),
                {"is_hidden": 1 if action.desired == "1" else 0},
            )
        elif action.kind == "single":
            doctype, fieldname = action.target.split(".")
            client.put(
                "/api/resource/" + _quoted(doctype) + "/" + _quoted(doctype),
                {fieldname: _typed(singles_by_target.get(action.target, {}).get("value"))},
            )
        elif action.kind == "custom_field":
            dt, fieldname = action.target.split("::")
            payload = {"dt": dt, "fieldname": fieldname, **action.desired}
            if action.action == "update":
                name = action.current.get("name")
                client.put(
                    "/api/resource/" + _quoted("Custom Field") + "/" + _quoted(name),
                    action.desired,
                )
            else:
                client.post("/api/resource/" + _quoted("Custom Field"), payload, retry=False)
        elif action.kind == "docperm":
            doctype, role, permlevel = action.target.split("::")
            payload = {
                "parent": doctype,
                "parenttype": "DocType",
                "parentfield": "permissions",
                "role": role,
                "permlevel": int(permlevel),
                **action.desired,
            }
            if action.action == "update":
                name = action.current.get("name")
                client.put(
                    "/api/resource/" + _quoted("Custom DocPerm") + "/" + _quoted(name),
                    action.desired,
                )
            else:
                client.post("/api/resource/" + _quoted("Custom DocPerm"), payload, retry=False)
        elif action.kind == "print_format":
            payload = {
                "name": action.target,
                **{field_name: action.desired[field_name] for field_name in PRINT_FORMAT_FIELDS},
                "html": action.desired["html"],
            }
            if action.action == "update":
                payload.pop("name")
                client.put(
                    "/api/resource/" + _quoted("Print Format") + "/" + _quoted(action.target),
                    payload,
                )
            else:
                client.post("/api/resource/" + _quoted("Print Format"), payload, retry=False)
        elif action.kind.startswith("record:"):
            doctype = action.kind.split(":", 1)[1]
            record_entry = records_by_key.get(action.target)
            if record_entry is None:
                continue
            if action.action == "delete":
                name = action.current.get("name")
                client.delete("/api/resource/" + _quoted(doctype) + "/" + _quoted(name))
                continue
            record_payload: dict[str, Any] = dict(record_entry.get("set") or {})
            for child_key, rows in _desired_children(record_entry, role_users).items():
                record_payload[child_key] = [dict(row) for row in rows]
            if action.action == "create":
                client.post(
                    "/api/resource/" + _quoted(doctype),
                    {**(record_entry.get("match") or {}), **record_payload},
                    retry=False,
                )
            else:
                name = action.current.get("name")
                client.put(
                    "/api/resource/" + _quoted(doctype) + "/" + _quoted(name),
                    record_payload,
                )
        elif action.kind == "record_sweep":
            doctype, name = action.target.split("::", 1)
            client.put(
                "/api/resource/" + _quoted(doctype) + "/" + _quoted(name),
                dict(action.desired or {}),
            )
        elif action.kind == "user_roles":
            rows = list(action.current.get("roles") or [])
            wanted = set(action.desired.get("roles") or [])
            held = {str(line["role"]) for line in rows}
            missing = sorted(role for role in wanted if role not in held)
            client.put(
                "/api/resource/User/" + _quoted(action.target),
                {"roles": [*rows, *[{"role": role} for role in missing]]},
            )


def _typed(value: Any) -> Any:
    if isinstance(value, bool):
        return 1 if value else 0
    return value


def _short(value: Any, limit: int = 160) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


IDENTITY_PLACEHOLDERS = ("{company}", "{abbr}", "{company_phone}")


def _substitute(value: Any, company: str, abbr: str, company_phone: str = "") -> Any:
    """Return a copy of the config with the identity placeholders replaced (PROD-22).

    `{company_phone}` is the Company `phone_no`: the default counter customer
    carries the shop's number, and that differs per site just like the name.
    """
    if isinstance(value, dict):
        return {key: _substitute(item, company, abbr, company_phone) for key, item in value.items()}
    if isinstance(value, list):
        return [_substitute(item, company, abbr, company_phone) for item in value]
    if isinstance(value, str):
        return (
            value.replace("{company}", company)
            .replace("{abbr}", abbr)
            .replace("{company_phone}", company_phone)
        )
    return value


def _unresolved_placeholders(value: Any) -> list[str]:
    """Names of the identity placeholders still present in a config value."""
    if isinstance(value, dict):
        found = [item for child in value.values() for item in _unresolved_placeholders(child)]
    elif isinstance(value, list):
        found = [item for child in value for item in _unresolved_placeholders(child)]
    elif isinstance(value, str):
        found = [name for name in IDENTITY_PLACEHOLDERS if name in value]
    else:
        found = []
    return sorted(set(found))


def resolve_identity(client: Client, company: str | None, abbr: str | None) -> tuple[str, str]:
    """Take the given company identity, or read the one the site already has.

    Falling back to the site keeps `make config` and `docs/05a` working without
    arguments, while a fresh installer passes the values chosen in the wizard.
    """
    if bool(company) != bool(abbr):
        sys.exit("Pass --company and --abbr together, or neither of them.")
    if company and abbr:
        return company, abbr
    defaults_path = "/api/resource/" + _quoted("Global Defaults") + "/" + _quoted("Global Defaults")
    defaults = client.get(defaults_path).get("data") or {}
    name = defaults.get("default_company")
    if not name:
        sys.exit("The site has no default company yet; pass --company and --abbr.")
    company_path = "/api/resource/" + _quoted("Company") + "/" + _quoted(str(name))
    record = client.get(company_path).get("data") or {}
    abbreviation = record.get("abbr")
    if not abbreviation:
        sys.exit(f"Company {name} has no abbreviation; pass --company and --abbr.")
    return str(name), str(abbreviation)


def resolve_company_phone(client: Client, company: str) -> str:
    """The Company's phone number, or an empty string when it has none.

    Used by `{company_phone}`: the shop's number is site data, so it is read
    from the Company instead of being committed to `config.yaml`.
    """
    path = "/api/resource/" + _quoted("Company") + "/" + _quoted(company)
    record = client.get(path).get("data") or {}
    return str(record.get("phone_no") or "")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    parser.add_argument("--company", help="Value for {company} (default: the site's company)")
    parser.add_argument("--abbr", help="Value for {abbr} (default: the site's abbreviation)")
    parser.add_argument(
        "--strict", action="store_true", help="fail if an identity placeholder is unresolved"
    )
    args = parser.parse_args()

    base = os.environ.get("ERPNEXT_URL", "").rstrip("/")
    if not base:
        sys.exit("Set ERPNEXT_URL")

    with open(args.config, encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}

    client = Client(base)
    key, secret = os.environ.get("ERPNEXT_API_KEY"), os.environ.get("ERPNEXT_API_SECRET")
    if key and secret:
        client.headers["Authorization"] = f"token {key}:{secret}"
    else:
        user, password = os.environ.get("ERPNEXT_USER"), os.environ.get("ERPNEXT_PASSWORD")
        if not (user and password):
            sys.exit("Set ERPNEXT_API_KEY/ERPNEXT_API_SECRET or ERPNEXT_USER/ERPNEXT_PASSWORD")
        client.post("/api/method/login", {"usr": user, "pwd": password})

    company, abbr = resolve_identity(client, args.company, args.abbr)
    config = _substitute(config, company, abbr, resolve_company_phone(client, company))
    if args.strict:
        missing = _unresolved_placeholders(config)
        if missing:
            sys.exit(f"Unresolved placeholders in {args.config}: {', '.join(missing)}")

    entries = config.get("property_setters", [])
    removed_setters = config.get("removed_property_setters", [])
    workspaces = config.get("workspaces", [])
    singles = config.get("singles", [])
    records = config.get("records", [])
    record_sweeps = config.get("record_sweeps", [])
    permission_mirrors = config.get("permission_mirrors", [])
    custom_fields = config.get("custom_fields", [])
    user_roles = config.get("user_roles", [])
    base_dir = Path(args.config).resolve().parent
    print_formats: list[dict[str, Any]] = []
    for entry in config.get("print_formats", []):
        template = (base_dir / entry["template"]).resolve()
        if not template.is_file():
            sys.exit(f"Print format template not found: {template}")
        print_formats.append(
            {
                "name": entry["name"],
                "doc_type": entry["doc_type"],
                "html": template.read_text(encoding="utf-8"),
            }
        )

    if args.strict:
        # Templates are read from disk, outside the substitution pass above.
        missing = _unresolved_placeholders([entry["html"] for entry in print_formats])
        if missing:
            sys.exit(f"Unresolved placeholders in the print formats: {', '.join(missing)}")

    existing_ps = fetch_existing_property_setters(client, entries)
    existing_removed_ps = fetch_existing_property_setters(client, removed_setters)
    existing_ws = fetch_existing_workspaces(client, [w["name"] for w in workspaces])
    existing_singles = fetch_existing_singles(client, singles)
    existing_records = fetch_existing_records(client, records)
    role_users = fetch_role_users(client, records)
    existing_sweeps = fetch_existing_sweeps(client, record_sweeps)
    standard_perms = fetch_standard_permissions(client, permission_mirrors)
    custom_perms = fetch_custom_permissions(client, permission_mirrors)
    existing_print_formats = fetch_existing_print_formats(
        client, [entry["name"] for entry in print_formats]
    )
    existing_custom_fields = fetch_existing_custom_fields(client, custom_fields)
    existing_user_roles = fetch_user_roles(client, user_roles)
    # Custom fields first: property setters (Item.search_fields,
    # Item.field_order) name fields that may not exist on a fresh site yet,
    # and creating a Custom Field validates those setters against the
    # current meta — setter-first ordering fails the first-run apply with
    # "Search field ... is not valid" (417).
    custom_field_actions = order_custom_field_actions(
        plan_custom_fields(custom_fields, existing_custom_fields), entries
    )
    actions = (
        custom_field_actions
        + plan_property_setters(entries, existing_ps)
        + plan_removed_property_setters(removed_setters, existing_removed_ps)
        + plan_workspaces(workspaces, existing_ws)
        # Print formats before records: a POS Profile record points at Dukkan
        # Receipt 80mm, which must exist on a fresh install.
        + plan_print_formats(print_formats, existing_print_formats)
        # Records and sweeps before singles: singles can point at records
        # created here (for example Stock Settings.item_group expects General).
        + plan_records(records, existing_records, role_users)
        + plan_record_sweeps(record_sweeps, existing_sweeps)
        + plan_singles(singles, existing_singles)
        + plan_permission_mirrors(standard_perms, custom_perms)
        + plan_user_roles(user_roles, existing_user_roles)
    )

    for action in actions:
        print(
            f"{action.action:8} {action.kind:15} {action.target}  "
            f"current={_short(action.current)} desired={_short(action.desired)}"
        )
    changed = [a for a in actions if a.action in {"create", "update", "delete"}]
    print(f"\n{len(changed)} change(s), {len(actions) - len(changed)} no-op/missing")

    if args.apply and changed:
        entries_by_target = {f"{e['doctype']}.{e['fieldname']}.{e['property']}": e for e in entries}
        singles_by_target = {f"{e['doctype']}.{e['field']}": e for e in singles}
        records_by_key = {_record_key(e): e for e in records}
        apply_actions(
            client,
            changed,
            entries_by_target,
            singles_by_target,
            records_by_key,
            role_users,
        )
        print("applied")
    elif not args.apply:
        print("dry run (use --apply to write)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
