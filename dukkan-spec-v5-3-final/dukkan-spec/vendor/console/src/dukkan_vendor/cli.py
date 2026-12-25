"""Command line entry point for the local vendor console (VEN-01).

dukkan-vendor init     # one-time: choose the console password
dukkan-vendor serve    # http://127.0.0.1:8090
dukkan-vendor backup   # copy the SQLite ledger
dukkan-vendor public-key
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from dukkan_vendor import config
from dukkan_vendor.config import ConfigError
from licensing_signer import SignerError, public_key_hex_from_file


def _prompt_password() -> str:
    first = getpass.getpass("Console password: ")
    if len(first) < 8:
        raise SystemExit("Use at least 8 characters.")
    second = getpass.getpass("Repeat password: ")
    if first != second:
        raise SystemExit("The passwords do not match.")
    return first


def command_init(args: argparse.Namespace) -> int:
    home = Path(args.home).expanduser() if args.home else config.default_home()
    settings = config.new_settings(
        home=home,
        private_key_path=Path(args.private_key).expanduser() if args.private_key else None,
        export_dir=Path(args.export_dir).expanduser() if args.export_dir else None,
    )
    if settings.config_path.exists() and not args.force:
        raise SystemExit(
            f"{settings.config_path} already exists; use --force to replace the password and paths."
        )
    settings = settings.with_password(_prompt_password())
    config.write_config(settings)
    config.ensure_private_dir(settings.export_dir)
    print(f"Console home : {settings.home}")
    print(f"Ledger       : {settings.db_path}")
    print(f"Private key  : {settings.private_key_path}")
    print(f"Export folder: {settings.export_dir}")
    print("Start it with: dukkan-vendor serve")
    return 0


def command_serve(args: argparse.Namespace) -> int:
    from dukkan_vendor.web import run

    try:
        settings = config.load_settings(Path(args.home) if args.home else None)
    except ConfigError as exc:
        raise SystemExit(str(exc)) from exc
    print(
        f"Dukkan vendor console: http://{args.host or settings.host}:{args.port or settings.port}"
    )
    try:
        run(settings, host=args.host, port=args.port)
    except OSError as exc:
        raise SystemExit(f"Cannot start the console: {exc}") from exc
    return 0


def command_backup(args: argparse.Namespace) -> int:
    try:
        settings = config.load_settings(Path(args.home) if args.home else None)
    except ConfigError as exc:
        raise SystemExit(str(exc)) from exc
    if not settings.db_path.is_file():
        raise SystemExit(f"No ledger at {settings.db_path}.")
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = settings.backup_dir / f"ledger-{stamp}.db"
    with sqlite3.connect(settings.db_path) as origin, sqlite3.connect(target) as copy:
        origin.backup(copy)
    print(target)
    return 0


def command_public_key(args: argparse.Namespace) -> int:
    path = Path(args.private_key).expanduser() if args.private_key else None
    if path is None:
        try:
            path = config.load_settings(Path(args.home) if args.home else None).private_key_path
        except ConfigError as exc:
            raise SystemExit(str(exc)) from exc
    try:
        print(public_key_hex_from_file(path))
    except SignerError as exc:
        raise SystemExit(str(exc)) from exc
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dukkan-vendor",
        description="Local Dukkan vendor console (never shipped to customers).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="create the console configuration and password")
    init.add_argument("--home", default=None, help="configuration folder")
    init.add_argument("--private-key", default=None, help="Ed25519 private key outside the repo")
    init.add_argument("--export-dir", default=None, help="folder for exported .key files")
    init.add_argument("--force", action="store_true", help="replace an existing configuration")
    init.set_defaults(func=command_init)

    serve = sub.add_parser("serve", help="run the console on localhost")
    serve.add_argument("--home", default=None)
    serve.add_argument("--host", default=None)
    serve.add_argument("--port", type=int, default=None)
    serve.set_defaults(func=command_serve)

    backup = sub.add_parser("backup", help="copy the SQLite ledger")
    backup.add_argument("--home", default=None)
    backup.set_defaults(func=command_backup)

    public = sub.add_parser("public-key", help="print the public key for the store build")
    public.add_argument("--home", default=None)
    public.add_argument("--private-key", default=None)
    public.set_defaults(func=command_public_key)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(AttributeError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
