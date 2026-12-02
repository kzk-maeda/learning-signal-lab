"""Local history of run metadata and timing, with no input or answer data."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
from stat import S_ISREG
from sys import float_info
from threading import Lock
from time import sleep
from uuid import UUID

import duckdb


_TABLE = "run_history_v1"
_SCHEMA = (
    ("run_id", "UUID", True),
    ("started_at", "TIMESTAMP", True),
    ("command", "VARCHAR", True),
    ("case_id", "VARCHAR", False),
    ("route", "VARCHAR", True),
    ("backend", "VARCHAR", False),
    ("requested_model", "VARCHAR", False),
    ("reported_model", "VARCHAR", False),
    ("model_source", "VARCHAR", False),
    ("status", "VARCHAR", True),
    ("passed", "BOOLEAN", False),
    ("latency_ms", "DOUBLE", False),
    ("retries", "BIGINT", False),
    ("cost_usd", "DOUBLE", False),
)
_COLUMNS = tuple(name for name, _, _ in _SCHEMA)
_FIELD_LIST = ", ".join(_COLUMNS)
_DEFINITIONS = ", ".join(
    f"{name} {kind}{' NOT NULL' if required else ''}" for name, kind, required in _SCHEMA
)
_CONFIG = {
    "enable_external_access": "false",
    "autoload_known_extensions": "false",
    "autoinstall_known_extensions": "false",
}
_OPEN_LOCK = Lock()
_MAX_BIGINT = 2**63 - 1
_URI_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,511}")


def _tag(values, name, pattern):
    value = values[name]
    if value is not None and (type(value) is not str or not pattern.fullmatch(value)):
        raise ValueError(f"Invalid run history field {name}.")


def _metric(values, name):
    value = values[name]
    if type(value) not in (int, float) or not 0 <= value <= float_info.max:
        raise ValueError(f"Invalid run history field {name}.")
    return float(value)


def _record_values(record):
    # Only these named fields are collected, even if the caller includes raw data.
    values = {name: record.get(name) for name in _COLUMNS}
    try:
        values["run_id"] = UUID(values["run_id"])
    except (AttributeError, TypeError, ValueError):
        raise ValueError("Run history requires a valid UUID.") from None
    try:
        started_at = datetime.fromisoformat(values["started_at"])
        if started_at.utcoffset() != timedelta(0):
            raise ValueError
    except (OverflowError, TypeError, ValueError):
        raise ValueError("Run history requires a UTC ISO timestamp.") from None
    values["started_at"] = started_at.replace(tzinfo=None)

    for name, choices in (
        ("command", ("review", "evaluate")),
        ("route", ("stub", "ergo", "simple", "switchyard")),
        ("backend", (None, "stub", "bedrock", "switchyard")),
        ("status", ("running", "ok", "error")),
    ):
        if values[name] not in choices:
            raise ValueError(f"Invalid run history field {name}.")
    for name in ("case_id", "model_source"):
        _tag(values, name, _LABEL)
    for name in ("requested_model", "reported_model"):
        _tag(values, name, _MODEL)
    if values["passed"] is not None and type(values["passed"]) is not bool:
        raise ValueError("Invalid run history field passed.")
    retries = values["retries"]
    if retries is not None and (type(retries) is not int or not 0 <= retries <= _MAX_BIGINT):
        raise ValueError("Invalid run history field retries.")
    if values["latency_ms"] is not None or values["status"] != "running":
        values["latency_ms"] = _metric(values, "latency_ms")
    if values["cost_usd"] is not None:
        values["cost_usd"] = _metric(values, "cost_usd")
    return values


def _local_path(path: Path) -> Path:
    if (str(path) == ":memory:" or str(path).startswith(("//", "\\\\"))
            or (not path.drive and _URI_SCHEME.match(str(path)))):
        raise ValueError("Run history requires a local database file path.")
    # An absolute name also prevents DuckDB from interpreting a prefix as a remote backend.
    return path.absolute()


def _is_existing_database(path):
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        return False
    if not S_ISREG(mode):
        raise ValueError("Run history path must identify a regular file.")
    # DuckDB can treat non-database file extensions as external table sources.
    with path.open("rb") as stream:
        stream.seek(8)
        if stream.read(4) != b"DUCK":
            raise ValueError("Run history path must identify a local DuckDB database.")
    return True


def _connect(path, read_only):
    for attempt in range(21):
        try:
            return duckdb.connect(str(path), read_only=read_only, config=_CONFIG)
        except duckdb.IOException as error:
            if "Could not set lock on file" not in str(error):
                raise
            if attempt == 20:
                raise ValueError("Run history database is busy. Retry shortly.") from None
            sleep(0.05)


@contextmanager
def _history(path, *, read_only, create=False):
    path = _local_path(path)
    with _OPEN_LOCK:
        try:
            if not _is_existing_database(path) and not create:
                yield None
                return
            if create:
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with _connect(path, read_only) as connection:
                yield connection
        except duckdb.ConstraintException:
            raise ValueError("Run history already contains this run ID.") from None
        except (OSError, duckdb.Error):
            raise ValueError("Cannot access run history at the local database path.") from None


def _check_schema(connection, *, create=False):
    tables = connection.execute("""
        SELECT table_schema, table_name, table_type
        FROM information_schema.tables WHERE table_catalog = current_database()
    """).fetchall()
    if not tables and create:
        connection.execute(f"CREATE TABLE {_TABLE} ({_DEFINITIONS}, PRIMARY KEY (run_id))")
        return
    if tables == [("main", _TABLE, "BASE TABLE")]:
        columns = connection.execute(f"PRAGMA table_info('{_TABLE}')").fetchall()
        if (tuple(column[1:4] for column in columns) == _SCHEMA
                and [column[1] for column in columns if column[5]] == ["run_id"]):
            return
    raise ValueError("Database path contains an incompatible run history schema.")


def append_run(path: Path, record: dict) -> None:
    """Create a run with a unique ID, including a pending run with status running."""
    values = _record_values(record)
    placeholders = ", ".join("?" for _ in _COLUMNS)
    with _history(path, read_only=False, create=True) as connection:
        connection.begin()
        _check_schema(connection, create=True)
        connection.execute(
            f"INSERT INTO {_TABLE} ({_FIELD_LIST}) VALUES ({placeholders})", list(values.values())
        )
        connection.commit()


def finish_run(path: Path, record: dict) -> None:
    """Replace pending outcome metadata once, preserving the run's original identity."""
    values = _record_values(record)
    if values["status"] == "running":
        raise ValueError("Run history completion requires status ok or error.")
    identity = _COLUMNS[:5]
    updates = _COLUMNS[5:]
    changes = ", ".join(f"{name} = ?" for name in updates)
    matches = " AND ".join(f"{name} IS NOT DISTINCT FROM ?" for name in identity)
    with _history(path, read_only=False) as connection:
        if connection is None:
            raise ValueError("Run history has no matching running record.")
        connection.begin()
        _check_schema(connection)
        updated = connection.execute(
            f"UPDATE {_TABLE} SET {changes} WHERE status = 'running' AND {matches} RETURNING run_id",
            [values[name] for name in (*updates, *identity)],
        ).fetchone()
        if updated is None:
            raise ValueError("Run history has no matching running record.")
        connection.commit()


def recent_runs(path: Path, limit: int = 20) -> list[dict]:
    """Read the newest runs first without creating a database if one does not exist."""
    if type(limit) is not int or not 0 <= limit <= _MAX_BIGINT:
        raise ValueError("Run history limit must be a nonnegative integer.")
    with _history(path, read_only=True) as connection:
        if connection is None:
            return []
        _check_schema(connection)
        rows = connection.execute(f"""
            SELECT {_FIELD_LIST} FROM {_TABLE}
            ORDER BY started_at DESC, run_id DESC LIMIT ?
        """, [limit]).fetchall()
    records = [dict(zip(_COLUMNS, row, strict=True)) for row in rows]
    for record in records:
        record["run_id"] = str(record["run_id"])
        record["started_at"] = record["started_at"].replace(tzinfo=timezone.utc).isoformat()
    return records
