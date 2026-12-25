"""Unit tests for the ERPNext configuration planner (TASK-E-03)."""

from pathlib import Path

from apply import (
    Action,
    ApiError,
    apply_actions,
    fetch_existing_print_formats,
    fetch_existing_records,
    fetch_role_users,
    order_custom_field_actions,
    plan_custom_fields,
    plan_permission_mirrors,
    plan_print_formats,
    plan_property_setters,
    plan_record_sweeps,
    plan_records,
    plan_removed_property_setters,
    plan_singles,
    plan_user_roles,
    plan_workspaces,
)


def test_property_setter_create() -> None:
    actions = plan_property_setters(
        [{"doctype": "Sales Invoice", "fieldname": "tax_id", "property": "hidden", "value": 1}],
        {},
    )
    assert len(actions) == 1
    assert actions[0].action == "create"
    assert actions[0].desired == "1"


def test_property_setter_noop() -> None:
    actions = plan_property_setters(
        [{"doctype": "Sales Invoice", "fieldname": "tax_id", "property": "hidden", "value": 1}],
        {("Sales Invoice", "tax_id", "hidden"): "1"},
    )
    assert actions[0].action == "noop"


def test_property_setter_update() -> None:
    actions = plan_property_setters(
        [{"doctype": "Sales Invoice", "fieldname": "tax_id", "property": "hidden", "value": 1}],
        {("Sales Invoice", "tax_id", "hidden"): "0"},
    )
    assert actions[0].action == "update"
    assert actions[0].current == "0"


def test_property_setter_update_on_property_type_mismatch() -> None:
    entries = [
        {
            "doctype": "Payment Entry",
            "fieldname": "mode_of_payment",
            "property": "default",
            "property_type": "Data",
            "value": "نقدي",
        }
    ]
    mismatched = plan_property_setters(
        entries,
        {("Payment Entry", "mode_of_payment", "default"): ("نقدي", "Check")},
    )
    assert mismatched[0].action == "update"
    matched = plan_property_setters(
        entries,
        {("Payment Entry", "mode_of_payment", "default"): ("نقدي", "Data")},
    )
    assert matched[0].action == "noop"
    missing_type = plan_property_setters(
        entries,
        {("Payment Entry", "mode_of_payment", "default"): ("نقدي", None)},
    )
    assert missing_type[0].action == "noop"


def test_plan_removed_property_setter_delete_and_noop() -> None:
    entries = [{"doctype": "Sales Invoice", "fieldname": "totals_section", "property": "hidden"}]
    present = plan_removed_property_setters(
        entries, {("Sales Invoice", "totals_section", "hidden"): ("1", "Check")}
    )
    assert present[0].action == "delete"
    assert present[0].current == "1"
    assert present[0].desired is None
    missing = plan_removed_property_setters(entries, {})
    assert missing[0].action == "noop"


def test_workspace_missing_is_reported_not_applied() -> None:
    actions = plan_workspaces([{"name": "HR", "hidden": True}], {})
    assert actions[0].action == "missing"


def test_workspace_noop_and_update() -> None:
    actions = plan_workspaces(
        [{"name": "HR", "hidden": True}, {"name": "Manufacturing", "hidden": True}],
        {"HR": "1", "Manufacturing": "0"},
    )
    assert [a.action for a in actions] == ["noop", "update"]


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.retry_flags: list[bool] = []

    def post(self, path: str, payload: dict, *, retry: bool = True) -> dict:
        self.calls.append(("POST", path, payload))
        self.retry_flags.append(retry)
        return {}

    def put(self, path: str, payload: dict) -> dict:
        self.calls.append(("PUT", path, payload))
        return {}

    def delete(self, path: str) -> dict:
        self.calls.append(("DELETE", path, {}))
        return {}

    def get(self, path: str) -> dict:
        return {"data": [{"name": "PS-1"}]}


def test_property_setter_create_payload() -> None:
    client = FakeClient()
    apply_actions(
        client,
        [Action("property_setter", "Sales Invoice.tax_id.hidden", "create", None, "1")],
        {},
        {},
        {},
    )
    method, _path, payload = client.calls[0]
    assert method == "POST"
    assert payload["doctype_or_field"] == "DocField"
    assert payload["property_type"] == "Check"
    assert payload["value"] == "1"
    # A create whose response is lost must not be retried automatically: the
    # retry could create a duplicate row. The operator re-runs the planner.
    assert client.retry_flags == [False]


def test_property_setter_update_payload() -> None:
    client = FakeClient()
    apply_actions(
        client,
        [Action("property_setter", "Sales Invoice.tax_id.hidden", "update", "0", "1")],
        {},
        {},
        {},
    )
    method, _path, payload = client.calls[-1]
    assert method == "PUT"
    assert payload == {"value": "1"}


def test_property_setter_update_payload_sends_property_type() -> None:
    client = FakeClient()
    apply_actions(
        client,
        [
            Action(
                "property_setter",
                "Payment Entry.mode_of_payment.default",
                "update",
                "نقدي",
                "نقدي",
            )
        ],
        {
            "Payment Entry.mode_of_payment.default": {
                "doctype": "Payment Entry",
                "fieldname": "mode_of_payment",
                "property": "default",
                "property_type": "Data",
                "value": "نقدي",
            }
        },
        {},
        {},
    )
    method, _path, payload = client.calls[-1]
    assert method == "PUT"
    assert payload == {"value": "نقدي", "property_type": "Data"}


def test_property_setter_delete_payload() -> None:
    client = FakeClient()
    apply_actions(
        client,
        [Action("property_setter", "Sales Invoice.totals_section.hidden", "delete", "1", None)],
        {
            "Sales Invoice.totals_section.hidden": {
                "doctype": "Sales Invoice",
                "fieldname": "totals_section",
                "property": "hidden",
                "value": 1,
            }
        },
        {},
        {},
    )
    method, path, _payload = client.calls[-1]
    assert method == "DELETE"
    assert path == "/api/resource/Property%20Setter/PS-1"


def test_plan_singles() -> None:
    entries = [{"doctype": "Stock Settings", "field": "allow_negative_stock", "value": 0}]
    assert plan_singles(entries, {})[0].action == "create"
    assert (
        plan_singles(entries, {("Stock Settings", "allow_negative_stock"): "0"})[0].action == "noop"
    )
    assert (
        plan_singles(entries, {("Stock Settings", "allow_negative_stock"): "1"})[0].action
        == "update"
    )


def test_plan_records() -> None:
    entries = [
        {"doctype": "UOM", "match": {"uom_name": "Dozen"}, "set": {"must_be_whole_number": 1}}
    ]
    assert plan_records(entries, {})[0].action == "create"
    key = "UOM::" + '{"uom_name": "Dozen"}'
    assert (
        plan_records(entries, {key: {"name": "Dozen", "must_be_whole_number": 1}})[0].action
        == "noop"
    )
    assert (
        plan_records(entries, {key: {"name": "Dozen", "must_be_whole_number": 0}})[0].action
        == "update"
    )


def test_plan_records_children_compare_as_an_order_independent_multiset() -> None:
    entries = [
        {
            "doctype": "Mode of Payment",
            "match": {"mode_of_payment": "Cash"},
            "set": {"enabled": 1},
            "children": {
                "accounts": [
                    {"company": "Dukkan Cairo", "default_account": "نقدي - DSC"},
                    {"company": "Dukkan Cairo", "default_account": "Bank Misr - DSC"},
                ]
            },
        }
    ]
    key = "Mode of Payment::" + '{"mode_of_payment": "Cash"}'
    existing = {
        key: {
            "name": "Cash",
            "enabled": 1,
            "accounts": [
                {
                    "name": "row-2",
                    "company": "Dukkan Cairo",
                    "default_account": "Bank Misr - DSC",
                },
                {
                    "name": "row-1",
                    "company": "Dukkan Cairo",
                    "default_account": "نقدي - DSC",
                },
            ],
        }
    }
    # Server row order differs, but the configured row multiset matches.
    assert plan_records(entries, existing)[0].action == "noop"
    existing[key]["accounts"][1]["default_account"] = "Bank Misr - DSC"
    assert plan_records(entries, existing)[0].action == "update"


def test_plan_records_children_compare_only_configured_keys() -> None:
    entries = [
        {
            "doctype": "Mode of Payment",
            "match": {"mode_of_payment": "Cash"},
            "set": {"enabled": 1},
            "children": {
                "accounts": [{"company": "Dukkan Cairo", "default_account": "نقدي - DSC"}]
            },
        }
    ]
    key = "Mode of Payment::" + '{"mode_of_payment": "Cash"}'
    existing = {
        key: {
            "name": "Cash",
            "enabled": 1,
            "accounts": [
                {
                    "name": "row-1",
                    "company": "Dukkan Cairo",
                    "default_account": "نقدي - DSC",
                    "parent": "Cash",
                }
            ],
        }
    }
    assert plan_records(entries, existing)[0].action == "noop"
    existing[key]["accounts"][0]["default_account"] = "Other - DSC"
    assert plan_records(entries, existing)[0].action == "update"


def test_plan_records_role_children_expand_users_and_are_idempotent() -> None:
    entries = [
        {
            "doctype": "POS Profile",
            "match": {"name": "Dukkan Counter"},
            "set": {"disabled": 0},
            "children": {"payments": [{"mode_of_payment": "Cash", "default": 1}]},
            "children_from_roles": {
                "applicable_for_users": {
                    "roles": ["POSNext Cashier", "Nexus POS Manager"],
                    "include_users": ["Administrator"],
                    "set": {"default": 1},
                }
            },
        }
    ]
    role_users = {
        "POSNext Cashier": ["cashier@dukkan.local", "owner@example.com"],
        "Nexus POS Manager": ["owner@example.com"],
    }
    key = "POS Profile::" + '{"name": "Dukkan Counter"}'
    created = plan_records(entries, {}, role_users)[0]
    assert created.action == "create"
    assert created.desired["applicable_for_users"] == [
        {"user": "Administrator", "default": "1"},
        {"user": "cashier@dukkan.local", "default": "1"},
        {"user": "owner@example.com", "default": "1"},
    ]
    existing = {
        key: {
            "name": "Dukkan Counter",
            "disabled": 0,
            "payments": [{"mode_of_payment": "Cash", "default": 1, "name": "row-1"}],
            "applicable_for_users": [
                {"user": "owner@example.com", "default": 1, "name": "row-3"},
                {"user": "Administrator", "default": 1, "name": "row-1"},
                {"user": "cashier@dukkan.local", "default": 1, "name": "row-2"},
            ],
        }
    }
    assert plan_records(entries, existing, role_users)[0].action == "noop"
    existing[key]["applicable_for_users"] = existing[key]["applicable_for_users"][:2]
    assert plan_records(entries, existing, role_users)[0].action == "update"


def test_role_children_payload_resolves_users_on_write() -> None:
    entry = {
        "doctype": "POS Profile",
        "match": {"name": "Dukkan Counter"},
        "set": {"disabled": 0},
        "children_from_roles": {
            "applicable_for_users": {
                "roles": ["POSNext Cashier"],
                "include_users": ["Administrator"],
                "set": {"default": 1},
            }
        },
    }
    key = "POS Profile::" + '{"name": "Dukkan Counter"}'
    client = FakeClient()
    apply_actions(
        client,
        [Action("record:POS Profile", key, "update", {"name": "Dukkan Counter"}, {})],
        {},
        {},
        {key: entry},
        {"POSNext Cashier": ["cashier@dukkan.local"]},
    )
    method, path, payload = client.calls[-1]
    assert method == "PUT"
    assert path.endswith("/POS%20Profile/Dukkan%20Counter")
    assert payload["applicable_for_users"] == [
        {"user": "Administrator", "default": 1},
        {"user": "cashier@dukkan.local", "default": 1},
    ]


def test_fetch_role_users_ignores_non_user_has_role_rows_and_disabled_users() -> None:
    class RoleClient:
        def get(self, path: str) -> dict:
            if "Has%20Role" in path:
                return {
                    "data": [
                        {"parent": "cashier@dukkan.local", "role": "POSNext Cashier"},
                        {"parent": "owner@example.com", "role": "Nexus POS Manager"},
                        {"parent": "disabled@example.com", "role": "POSNext Cashier"},
                        {"parent": "dukkan-ops", "role": "POSNext Cashier"},
                    ]
                }
            return {
                "data": [
                    {"name": "Administrator"},
                    {"name": "cashier@dukkan.local"},
                    {"name": "owner@example.com"},
                ]
            }

    records = [
        {
            "doctype": "POS Profile",
            "match": {"name": "Dukkan Counter"},
            "children_from_roles": {
                "applicable_for_users": {"roles": ["POSNext Cashier", "Nexus POS Manager"]}
            },
        }
    ]
    assert fetch_role_users(RoleClient(), records) == {
        "Nexus POS Manager": ["owner@example.com"],
        "POSNext Cashier": ["cashier@dukkan.local"],
    }


def test_plan_records_delete_and_missing_delete_noop() -> None:
    entries = [
        {"doctype": "Item Group", "match": {"item_group_name": "Accessories"}, "delete": True}
    ]
    key = "Item Group::" + '{"item_group_name": "Accessories"}'
    action = plan_records(entries, {key: {"name": "Accessories"}})[0]
    assert action.action == "delete"
    assert action.current == {"name": "Accessories"}
    assert plan_records(entries, {})[0].action == "noop"


def test_record_children_create_update_and_delete_payloads() -> None:
    class RecordingClient(FakeClient):
        def delete(self, path: str) -> dict:
            self.calls.append(("DELETE", path, {}))
            return {}

    entry = {
        "doctype": "Mode of Payment",
        "match": {"mode_of_payment": "Cash"},
        "set": {"enabled": 1, "type": "Cash"},
        "children": {"accounts": [{"company": "Dukkan Cairo", "default_account": "نقدي - DSC"}]},
    }
    key = "Mode of Payment::" + '{"mode_of_payment": "Cash"}'
    client = RecordingClient()
    apply_actions(
        client,
        [Action("record:Mode of Payment", key, "create", None, {})],
        {},
        {},
        {key: entry},
    )
    method, path, payload = client.calls[-1]
    assert method == "POST"
    assert path.endswith("/Mode%20of%20Payment")
    assert payload["accounts"] == [{"company": "Dukkan Cairo", "default_account": "نقدي - DSC"}]
    client = RecordingClient()
    apply_actions(
        client,
        [Action("record:Mode of Payment", key, "update", {"name": "Cash"}, {})],
        {},
        {},
        {key: entry},
    )
    method, path, payload = client.calls[-1]
    assert method == "PUT"
    assert path.endswith("/Mode%20of%20Payment/Cash")
    assert payload["accounts"][0]["default_account"] == "نقدي - DSC"
    delete_entry = {
        "doctype": "Item Group",
        "match": {"item_group_name": "Accessories"},
        "delete": True,
    }
    delete_key = "Item Group::" + '{"item_group_name": "Accessories"}'
    client = RecordingClient()
    apply_actions(
        client,
        [Action("record:Item Group", delete_key, "delete", {"name": "Accessories"}, None)],
        {},
        {},
        {delete_key: delete_entry},
    )
    method, path, _payload = client.calls[-1]
    assert method == "DELETE"
    assert path.endswith("/Item%20Group/Accessories")


def test_plan_record_sweeps_disables_only_non_kept_rows() -> None:
    entries = [{"doctype": "UOM", "keep": ["Dozen", "Nos"], "set": {"enabled": 0}}]
    existing = {
        "UOM": [
            {"name": "Dozen", "enabled": 1},
            {"name": "Nos", "enabled": 1},
            {"name": "Kg", "enabled": 1},
            {"name": "Box", "enabled": 0},
        ]
    }
    actions = plan_record_sweeps(entries, existing)
    assert [(a.target, a.action) for a in actions] == [
        ("UOM::Kg", "update"),
        ("UOM::Box", "noop"),
    ]


def test_plan_records_create_false_skips_a_missing_record() -> None:
    """DEC-104: the pipeline updates an existing staff user, never creates one."""
    entries = [
        {
            "doctype": "User",
            "match": {"username": "ahmed_ramadan"},
            "create": False,
            "set": {"default_workspace": "Dukkan"},
        }
    ]
    action = plan_records(entries, {})[0]
    assert action.action == "noop"
    assert action.desired == {"_note": "missing; create: false -> skipped"}


def test_plan_user_roles_is_additive() -> None:
    """DEC-104: missing roles are added; held roles are never removed."""
    entries = [{"user": "ahmed_ramadan", "roles": ["Sales User", "Purchase User"]}]
    existing = {
        "ahmed_ramadan": {
            "__docname__": "aadd12533@gmail.com",
            "roles": [{"role": "Sales User"}, {"role": "Sales Manager"}],
        }
    }
    action = plan_user_roles(entries, existing)[0]
    assert action.action == "update"
    assert action.target == "aadd12533@gmail.com"
    assert action.desired["roles"] == ["Purchase User", "Sales User"]
    held = {
        "ahmed_ramadan": {
            "__docname__": "aadd12533@gmail.com",
            "roles": [{"role": "Purchase User"}, {"role": "Sales User"}],
        }
    }
    assert plan_user_roles(entries, held)[0].action == "noop"
    assert plan_user_roles(entries, {"ahmed_ramadan": None})[0].action == "noop"


def test_user_roles_payload_only_appends_missing_roles() -> None:
    client = FakeClient()
    apply_actions(
        client,
        [
            Action(
                "user_roles",
                "aadd12533@gmail.com",
                "update",
                {"roles": [{"role": "Sales Manager"}]},
                {"roles": ["Purchase User", "Sales User"]},
            )
        ],
        {},
        {},
        {},
    )
    method, path, payload = client.calls[-1]
    assert method == "PUT"
    assert path.endswith("User/aadd12533%40gmail.com")
    assert payload["roles"] == [
        {"role": "Sales Manager"},
        {"role": "Purchase User"},
        {"role": "Sales User"},
    ]


def test_permission_mirror_creates_missing_standard_rows() -> None:
    standard = {
        ("Sales Invoice", "Accounts User", 0): {
            "parent": "Sales Invoice",
            "role": "Accounts User",
            "permlevel": 0,
            "read": 1,
            "create": 1,
            "submit": 1,
        }
    }
    actions = plan_permission_mirrors(standard, {})
    assert len(actions) == 1
    assert actions[0].action == "create"
    assert actions[0].target == "Sales Invoice::Accounts User::0"
    assert actions[0].desired["read"] == 1
    assert actions[0].desired["create"] == 1
    assert actions[0].desired["delete"] == 0


def test_permission_mirror_repairs_narrowed_vendor_rows() -> None:
    standard = {
        ("Address", "All", 0): {
            "parent": "Address",
            "role": "All",
            "permlevel": 0,
            "read": 1,
            "write": 1,
            "create": 1,
        }
    }
    custom = {("Address", "All", 0): {"name": "abc", "read": 1, "write": 0, "create": 0}}
    actions = plan_permission_mirrors(standard, custom)
    assert actions[0].action == "update"
    assert actions[0].current["name"] == "abc"
    assert actions[0].desired["write"] == 1


def test_permission_mirror_is_idempotent() -> None:
    standard = {
        ("Sales Invoice", "Accounts User", 0): {
            "parent": "Sales Invoice",
            "role": "Accounts User",
            "permlevel": 0,
            "read": 1,
        }
    }
    custom = {
        ("Sales Invoice", "Accounts User", 0): {
            "name": "abc",
            "read": 1,
            "write": 0,
            "create": 0,
            "select": 0,
            "delete": 0,
            "submit": 0,
            "cancel": 0,
            "amend": 0,
            "print": 0,
            "email": 0,
            "report": 0,
            "import": 0,
            "export": 0,
            "share": 0,
        }
    }
    actions = plan_permission_mirrors(standard, custom)
    assert actions[0].action == "noop"


def test_docperm_create_payload() -> None:
    client = FakeClient()
    apply_actions(
        client,
        [
            Action(
                "docperm",
                "Sales Invoice::Accounts User::0",
                "create",
                None,
                {"read": 1, "create": 1, "submit": 1},
            )
        ],
        {},
        {},
        {},
    )
    method, path, payload = client.calls[0]
    assert method == "POST"
    assert path.endswith("/Custom%20DocPerm")
    assert payload["parent"] == "Sales Invoice"
    assert payload["parenttype"] == "DocType"
    assert payload["role"] == "Accounts User"
    assert payload["permlevel"] == 0
    assert payload["read"] == 1
    assert payload["create"] == 1


def test_docperm_update_payload_uses_row_name() -> None:
    client = FakeClient()
    apply_actions(
        client,
        [
            Action(
                "docperm",
                "Address::All::0",
                "update",
                {"name": "abc123", "read": 1},
                {"read": 1, "write": 1},
            )
        ],
        {},
        {},
        {},
    )
    method, path, payload = client.calls[0]
    assert method == "PUT"
    assert path.endswith("/Custom%20DocPerm/abc123")
    assert payload["write"] == 1
    assert "parent" not in payload


def test_plan_print_formats_create_and_noop() -> None:
    entry = {
        "name": "Dukkan Receipt",
        "doc_type": "Sales Invoice",
        "html": "<p>hi</p>",
        "pdf_generator": "chrome",
    }
    assert plan_print_formats([entry], {})[0].action == "create"
    existing = {
        "Dukkan Receipt": {
            "name": "Dukkan Receipt",
            "doc_type": "Sales Invoice",
            "print_format_type": "Jinja",
            "standard": "No",
            "custom_format": 1,
            "default_print_language": "ar",
            "pdf_generator": "chrome",
            "disabled": 0,
            "html": "<p>hi</p>",
        }
    }
    assert plan_print_formats([entry], existing)[0].action == "noop"
    existing["Dukkan Receipt"]["html"] = "<p>old</p>"
    assert plan_print_formats([entry], existing)[0].action == "update"


def test_print_format_create_payload() -> None:
    client = FakeClient()
    desired = {
        "doc_type": "Sales Invoice",
        "print_format_type": "Jinja",
        "standard": "No",
        "custom_format": 1,
        "default_print_language": "ar",
        "pdf_generator": "chrome",
        "disabled": 0,
        "html": "<p>hi</p>",
    }
    apply_actions(
        client, [Action("print_format", "Dukkan Receipt", "create", None, desired)], {}, {}, {}
    )
    method, path, payload = client.calls[0]
    assert method == "POST"
    assert path.endswith("/Print%20Format")
    assert payload["name"] == "Dukkan Receipt"
    assert payload["doc_type"] == "Sales Invoice"
    assert payload["pdf_generator"] == "chrome"
    assert payload["html"] == "<p>hi</p>"


def test_print_format_update_payload_quotes_spaced_name() -> None:
    client = FakeClient()
    desired = {
        "doc_type": "Sales Invoice",
        "print_format_type": "Jinja",
        "standard": "No",
        "custom_format": 1,
        "default_print_language": "ar",
        "pdf_generator": "chrome",
        "disabled": 0,
        "html": "<p>new</p>",
    }
    apply_actions(
        client,
        [
            Action(
                "print_format",
                "Dukkan Sales Invoice A4",
                "update",
                {"name": "Dukkan Sales Invoice A4"},
                desired,
            )
        ],
        {},
        {},
        {},
    )
    method, path, payload = client.calls[0]
    assert method == "PUT"
    assert path.endswith("/Print%20Format/Dukkan%20Sales%20Invoice%20A4")
    assert "name" not in payload
    assert payload["html"] == "<p>new</p>"


class FailingClient(FakeClient):
    def __init__(self, code: int) -> None:
        super().__init__()
        self.code = code

    def get(self, path: str) -> dict:
        raise ApiError("boom", self.code)


def test_fetch_print_formats_ignores_404_only() -> None:
    assert fetch_existing_print_formats(FailingClient(404), ["X"]) == {}
    try:
        fetch_existing_print_formats(FailingClient(500), ["X"])
    except ApiError as exc:
        assert exc.code == 500
    else:  # pragma: no cover - explicit failure path
        raise AssertionError("500 must propagate")


def test_plan_custom_fields_create_update_noop() -> None:
    entry = {
        "dt": "Item",
        "fieldname": "custom_barcode",
        "label": "Barcode",
        "fieldtype": "Data",
        "allow_in_quick_entry": 1,
    }
    assert plan_custom_fields([entry], {})[0].action == "create"
    existing = {
        ("Item", "custom_barcode"): {
            "name": "Item-custom_barcode",
            "label": "Barcode",
            "fieldtype": "Data",
            "allow_in_quick_entry": 1,
        }
    }
    assert plan_custom_fields([entry], existing)[0].action == "noop"
    existing[("Item", "custom_barcode")]["label"] = "Old"
    assert plan_custom_fields([entry], existing)[0].action == "update"


def test_custom_field_named_by_search_fields_is_created_first() -> None:
    """Fresh-site regression (Windows setup, HTTP 417): the DocType
    ``search_fields`` setter names ``custom_catalog_code``, so that field
    must be created before the other Item custom fields — creating any
    other Item field first validates ``search_fields`` against meta that
    lacks the catalog field and Frappe throws "Search field
    custom_catalog_code is not valid"."""
    entries = [
        {"dt": "Item", "fieldname": "custom_barcode", "label": "Barcode", "fieldtype": "Data"},
        {
            "dt": "Item",
            "fieldname": "custom_buying_price",
            "label": "Buying Price",
            "fieldtype": "Currency",
        },
        {
            "dt": "Item",
            "fieldname": "custom_catalog_code",
            "label": "Item Code",
            "fieldtype": "Data",
        },
    ]
    setters = [
        {
            "doctype": "Item",
            "fieldname": "",
            "property": "search_fields",
            "value": "item_name,description,item_group,customer_code,custom_catalog_code",
        }
    ]
    ordered = order_custom_field_actions(plan_custom_fields(entries, {}), setters)
    assert [a.target for a in ordered] == [
        "Item::custom_catalog_code",
        "Item::custom_barcode",
        "Item::custom_buying_price",
    ]


def test_main_plans_custom_fields_before_property_setters() -> None:
    """The assembled action list must create custom fields before the
    property setters that reference them (see the search_fields test)."""
    source = (
        Path(__file__).resolve().parents[2] / "infra" / "erpnext-config" / "apply.py"
    ).read_text(encoding="utf-8")
    actions_block = source[source.index("custom_field_actions = order_custom_field_actions") :]
    assert actions_block.index("custom_field_actions") < actions_block.index(
        "plan_property_setters(entries, existing_ps)"
    )


def test_order_custom_field_actions_keeps_other_fields_stable() -> None:
    entries = [
        {"dt": "Item", "fieldname": "custom_barcode", "label": "Barcode", "fieldtype": "Data"},
        {"dt": "Customer", "fieldname": "custom_note", "label": "Note", "fieldtype": "Data"},
    ]
    ordered = order_custom_field_actions(plan_custom_fields(entries, {}), [])
    assert [a.target for a in ordered] == ["Item::custom_barcode", "Customer::custom_note"]


def test_custom_field_create_payload() -> None:
    client = FakeClient()
    desired = {
        "label": "Barcode",
        "fieldtype": "Data",
        "allow_in_quick_entry": 1,
    }
    apply_actions(
        client,
        [Action("custom_field", "Item::custom_barcode", "create", None, desired)],
        {},
        {},
        {},
    )
    method, path, payload = client.calls[0]
    assert method == "POST"
    assert path.endswith("/Custom%20Field")
    assert payload["dt"] == "Item"
    assert payload["fieldname"] == "custom_barcode"
    assert payload["allow_in_quick_entry"] == 1


def test_custom_field_update_payload() -> None:
    client = FakeClient()
    apply_actions(
        client,
        [
            Action(
                "custom_field",
                "Item::custom_barcode",
                "update",
                {"name": "Item-custom_barcode"},
                {"label": "Barcode", "allow_in_quick_entry": 1},
            )
        ],
        {},
        {},
        {},
    )
    method, path, payload = client.calls[0]
    assert method == "PUT"
    assert path.endswith("/Custom%20Field/Item-custom_barcode")
    assert payload == {"label": "Barcode", "allow_in_quick_entry": 1}


def test_record_with_children_is_fetched_as_a_full_document() -> None:
    class ListThenDocClient:
        def __init__(self) -> None:
            self.paths: list[str] = []

        def get(self, path: str) -> dict:
            self.paths.append(path)
            if path.startswith("/api/resource/Mode%20of%20Payment?"):
                return {"data": [{"name": "Cash"}]}
            return {
                "data": {
                    "name": "Cash",
                    "accounts": [{"company": "Dukkan", "default_account": "Cash"}],
                }
            }

    client = ListThenDocClient()
    existing = fetch_existing_records(
        client,
        [
            {
                "doctype": "Mode of Payment",
                "match": {"mode_of_payment": "Cash"},
                "set": {"enabled": 1},
                "children": {"accounts": [{"company": "Dukkan", "default_account": "Cash"}]},
            }
        ],
    )
    assert client.paths[-1] == "/api/resource/Mode%20of%20Payment/Cash"
    assert next(iter(existing.values()))["accounts"][0]["default_account"] == "Cash"


def test_float_and_integer_values_compare_equal() -> None:
    from apply import _normalize

    assert _normalize(1.0) == _normalize(1) == "1"
    assert _normalize(0.0) == _normalize(0) == "0"
    assert _normalize(1.5) == "1.5"
