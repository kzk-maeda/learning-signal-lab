"""Load a local Skill Builder CSV and return only problem-level aggregates."""

import csv
from pathlib import Path

import duckdb


_COLUMNS = (
    "user_id",
    "order_id",
    "problem_id",
    "original",
    "answer_type",
    "skill_id",
    "correct",
    "first_action",
    "hint_count",
)
_BATCH_SIZE = 4096
_MAX_ID = 2**63 - 1
_ANSWER_TYPES = frozenset({"algebra", "choose_1", "fill_in_1", "choose_n", "open_response"})
_SQL_PATH = Path(__file__).with_name("sql") / "review.sql"

_CREATE_SOURCE = """
CREATE TEMP TABLE source_rows (
    user_id BIGINT,
    order_id BIGINT,
    problem_id BIGINT,
    original TINYINT,
    answer_type VARCHAR,
    skills BIGINT[],
    correct TINYINT,
    first_action TINYINT,
    hint_count BIGINT
)
"""
_INSERT_BATCH = """
INSERT INTO source_rows
WITH decoded AS (
    SELECT string_split(row_text, chr(9)) AS fields
    FROM unnest(string_split(?, chr(10))) AS input_rows(row_text)
)
SELECT
    fields[1]::BIGINT,
    fields[2]::BIGINT,
    fields[3]::BIGINT,
    fields[4]::TINYINT,
    fields[5],
    fields[6]::BIGINT[],
    fields[7]::TINYINT,
    nullif(fields[8], '')::TINYINT,
    fields[9]::BIGINT
FROM decoded
"""
_CREATE_EVENTS = """
CREATE TEMP TABLE events AS
SELECT
    user_id,
    order_id,
    first(problem_id) AS problem_id,
    first(original) AS original,
    first(answer_type) AS answer_type,
    first(correct) AS correct,
    first(first_action) AS first_action,
    first(hint_count) AS hint_count,
    list_distinct(flatten(list(skills))) AS skills,
    count(DISTINCT row(problem_id, original, answer_type, correct, first_action, hint_count))
        AS payload_count
FROM source_rows
GROUP BY user_id, order_id
"""


def _unsigned(value: str, maximum: int = _MAX_ID) -> int:
    if len(value) > 19 or not value.isascii() or not value.isdecimal():
        raise ValueError
    number = int(value)
    if number > maximum:
        raise ValueError
    return number


def _parse_row(
    user_id: str,
    order_id: str,
    problem_id: str,
    original: str,
    answer_type: str,
    skill_id: str,
    correct: str,
    first_action: str,
    hint_count: str,
) -> tuple[int, int, int, int, str, list[int], int, int | None, int]:
    answer_type = answer_type.lower()
    if answer_type not in _ANSWER_TYPES:
        raise ValueError
    skills = (
        []
        if skill_id.upper() in {"", "NA"}
        else [_unsigned(skill) for skill in skill_id.split("_")]
    )
    return (
        _unsigned(user_id),
        _unsigned(order_id),
        _unsigned(problem_id),
        _unsigned(original, 1),
        answer_type,
        skills,
        _unsigned(correct, 1),
        _unsigned(first_action, 2) if first_action else None,
        _unsigned(hint_count),
    )


def _load_csv(connection: duckdb.DuckDBPyConnection, path: Path) -> None:
    connection.execute(_CREATE_SOURCE)
    # Latin-1 decoding preserves ASCII columns even when unused text is not UTF-8.
    with path.open(encoding="latin-1", newline="") as stream:
        if stream.read(3) != "\xef\xbb\xbf":
            stream.seek(0)
        reader = csv.reader(stream, strict=True)
        try:
            header = next(reader, [])
            if any(header.count(name) != 1 for name in _COLUMNS):
                raise ValueError("CSV header must contain each required column once.")
            indexes = [header.index(name) for name in _COLUMNS]

            batch = []
            for row in reader:
                if not row:
                    continue
                try:
                    if len(row) != len(header):
                        raise ValueError
                    values = _parse_row(*(row[index].strip() for index in indexes))
                except ValueError:
                    raise ValueError(f"Malformed CSV row near line {reader.line_num}.") from None
                # Validated values cannot contain tab or newline delimiters.
                batch.append("\t".join("" if value is None else str(value) for value in values))
                if len(batch) == _BATCH_SIZE:
                    connection.execute(_INSERT_BATCH, ["\n".join(batch)])
                    batch.clear()
            if batch:
                connection.execute(_INSERT_BATCH, ["\n".join(batch)])
        except csv.Error:
            raise ValueError(f"Malformed CSV near line {reader.line_num}.") from None

    connection.execute(_CREATE_EVENTS)
    connection.execute("DROP TABLE source_rows")
    if connection.execute("SELECT 1 FROM events WHERE payload_count > 1 LIMIT 1").fetchone():
        raise ValueError("Conflicting records for the same learner and order.")


def analyze(path: Path, min_learners: int = 5, limit: int = 10) -> list[dict[str, int]]:
    """Select ranked problem aggregates for validated local CSV input."""
    if type(min_learners) is not int or not 5 <= min_learners <= 1_000_000:
        raise ValueError("min_learners must be an integer from 5 to 1000000.")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 to 100.")

    config = {"threads": "4", "temp_directory": ""}
    with duckdb.connect(":memory:", config=config) as connection:
        connection.execute("SET enable_external_access = false")
        _load_csv(connection, path)
        cursor = connection.execute(_SQL_PATH.read_text(encoding="utf-8"), [min_learners, limit])
        columns = [entry[0] for entry in cursor.description]
        return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
