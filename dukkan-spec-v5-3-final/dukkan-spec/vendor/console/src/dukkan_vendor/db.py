"""SQLite access for the vendor console (VEN-01)."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from dukkan_vendor.models import Base


def _sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
    finally:
        cursor.close()


class Database:
    """One SQLite file per console instance.

    ``create_all`` creates a fresh schema. A tiny additive migration keeps an
    existing ledger usable when a column is introduced (for example the
    ``lifetime`` flag for perpetual keys).
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.engine: Engine = create_engine(
            f"sqlite+pysqlite:///{self.path.as_posix()}",
            future=True,
        )
        event.listen(self.engine, "connect", _sqlite_pragmas)
        Base.metadata.create_all(self.engine)
        self._migrate()
        self._restrict_permissions()
        self._session_factory = sessionmaker(bind=self.engine, expire_on_commit=False, future=True)

    def _migrate(self) -> None:
        """Add columns introduced after the first ledger was created."""
        with self.engine.begin() as connection:
            columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(licenses)")}
            if "lifetime" not in columns:
                connection.exec_driver_sql(
                    "ALTER TABLE licenses ADD COLUMN lifetime BOOLEAN NOT NULL DEFAULT 0"
                )

    def _restrict_permissions(self) -> None:
        """Keep the ledger and its WAL files private to the vendor account."""
        for suffix in ("", "-wal", "-shm"):
            with contextlib.suppress(OSError):
                os.chmod(self.path.with_name(self.path.name + suffix), 0o600)

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def dispose(self) -> None:
        self.engine.dispose()
