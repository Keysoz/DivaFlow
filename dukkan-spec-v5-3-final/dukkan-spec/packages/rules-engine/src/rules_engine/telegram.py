"""Telegram admin bot command policy (TASK-PUB-03).

Access control is a business rule, so it lives here in pure Python and the
cloud only looks the answer up. A Telegram account is never trusted on its own:
the owner links it to a cloud user first, and the linked user's role decides
which commands run.

Commands arrive as ``/orders@dukkan_bot status=new`` (the ``@botname`` suffix is
added by Telegram in groups), so the parser strips it before the lookup.
"""

from __future__ import annotations

from dataclasses import dataclass

ALL_ROLES = frozenset({"owner", "admin", "staff"})
MANAGER_ROLES = frozenset({"owner", "admin"})

# Commands the skeleton actually implements. Order, proof and shipping commands
# arrive with the tasks that create their data (PUB-05 onwards), so they are not
# listed yet and an unknown command is refused rather than answered vaguely.
COMMAND_ROLES: dict[str, frozenset[str]] = {
    "/start": ALL_ROLES,
    "/help": ALL_ROLES,
    "/whoami": ALL_ROLES,
    "/link": MANAGER_ROLES,
    "/stock": MANAGER_ROLES,
}

# Inline buttons carry an action in ``callback_data``.
CALLBACK_ROLES: dict[str, frozenset[str]] = {
    "link:check": MANAGER_ROLES,
}

COMMANDS = tuple(sorted(COMMAND_ROLES))


@dataclass(frozen=True)
class ParsedCommand:
    """The command and its arguments after Telegram's normalisation."""

    name: str
    args: tuple[str, ...]


def parse_command(text: str) -> ParsedCommand | None:
    """Split a message into a command and its arguments.

    Returns ``None`` for anything that is not a command (plain chat), so the
    caller can ignore it instead of guessing intent.
    """
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    parts = stripped.split()
    head = parts[0][1:].split("@", 1)[0].strip().lower()
    if not head:
        return None
    return ParsedCommand(name=f"/{head}", args=tuple(parts[1:]))


def required_roles(command: str) -> frozenset[str] | None:
    """Roles allowed to run ``command``, or ``None`` when it does not exist."""
    return COMMAND_ROLES.get(command)


def can_run(role: str | None, command: str) -> bool:
    """Whether ``role`` may run ``command``; an unknown command is never allowed."""
    roles = required_roles(command)
    if roles is None or role is None:
        return False
    return role in roles


def can_run_callback(role: str | None, action: str) -> bool:
    """Whether ``role`` may press a button carrying ``action``."""
    roles = CALLBACK_ROLES.get(action)
    if roles is None or role is None:
        return False
    return role in roles
