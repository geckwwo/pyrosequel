"""Building SQL text: quoting names, binding values, and the base class for anything that renders as SQL."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime

type SQLValue = int | float | str | bytes | None
"""What SQLite stores."""

type Value = int | float | str | bytes | bool | date | datetime | None
"""What pyrosequel stores: SQLite's own types, plus bools (as 0 and 1) and dates and datetimes (as ISO 8601 text)."""


def quote(name: str) -> str:
    """A table or column name in double quotes, so that keywords and odd characters are safe."""
    return '"' + name.replace('"', '""') + '"'


def adapt(value: object) -> SQLValue:
    """A Python value as SQLite stores it."""
    if value is None or isinstance(value, str | bytes | float):
        return value
    if isinstance(value, int):
        return int(value)  # bools and int enums too
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(UTC).isoformat()  # one offset, so that the text sorts in time order
    if isinstance(value, date):  # naive datetimes too
        return value.isoformat()
    raise TypeError(
        f"pyrosequel can't store a {type(value).__name__}: use int, float, str, bytes, bool, date or datetime"
    )


def literal(value: object) -> str:
    """A value written into the SQL text. Only for `DEFAULT` clauses, where SQLite doesn't take parameters."""
    value = adapt(value)
    if value is None:
        return "NULL"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    if isinstance(value, bytes):
        return f"X'{value.hex()}'"
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"SQLite can't take {value} as a default")
    return repr(value)


class Builder:
    """Collects one statement's parameters while its text is built."""

    __slots__ = ("params",)

    def __init__(self) -> None:
        self.params: list[SQLValue] = []

    def param(self, value: object) -> str:
        self.params.append(adapt(value))
        return "?"


class Node:
    """Anything that renders as SQL."""

    __slots__ = ()

    def compile(self, b: Builder) -> str:
        """This node's SQL. Values become `?` placeholders, and are added to `b` in the order they appear."""
        raise NotImplementedError
