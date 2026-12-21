"""Telegram command policy (TASK-PUB-03)."""

from rules_engine.telegram import (
    COMMAND_ROLES,
    can_run,
    can_run_callback,
    parse_command,
    required_roles,
)


def test_parse_command_strips_the_bot_suffix_and_keeps_args() -> None:
    parsed = parse_command("/orders@dukkan_bot status=new min=500")
    assert parsed is not None
    assert parsed.name == "/orders"
    assert parsed.args == ("status=new", "min=500")


def test_parse_command_is_case_insensitive() -> None:
    parsed = parse_command("/HELP")
    assert parsed is not None
    assert parsed.name == "/help"


def test_plain_text_is_not_a_command() -> None:
    assert parse_command("hello there") is None
    assert parse_command("  ") is None
    assert parse_command("/") is None


def test_every_command_has_a_role_set() -> None:
    for name, roles in COMMAND_ROLES.items():
        assert name.startswith("/")
        assert roles, name
        assert roles <= {"owner", "admin", "staff"}


def test_link_needs_a_manager_role() -> None:
    assert can_run("owner", "/link") is True
    assert can_run("admin", "/link") is True
    assert can_run("staff", "/link") is False


def test_help_is_open_to_every_linked_role() -> None:
    for role in ("owner", "admin", "staff"):
        assert can_run(role, "/help") is True


def test_unknown_command_and_missing_role_are_refused() -> None:
    assert required_roles("/orders") is None
    assert can_run("owner", "/orders") is False
    assert can_run(None, "/help") is False


def test_callback_actions_are_role_checked() -> None:
    assert can_run_callback("owner", "link:check") is True
    assert can_run_callback("staff", "link:check") is False
    assert can_run_callback("owner", "link:delete") is False
    assert can_run_callback(None, "link:check") is False


def test_stock_needs_a_manager_role() -> None:
    assert can_run("owner", "/stock") is True
    assert can_run("admin", "/stock") is True
    assert can_run("staff", "/stock") is False
