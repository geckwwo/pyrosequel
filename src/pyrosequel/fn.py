"""SQL functions: `fn.count()`, `fn.max(User.score)`, `fn.lower(User.name)`.

Aggregates (`count`, `sum`, `avg`, `min`, `max`) work over all the rows a query selects, or over each
group with `group_by()`. They're named after the SQL functions, so `sum`, `min` and `max` shadow the
builtins if imported by name: use them as `fn.sum`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast, overload

from ._sql import Value
from .expr import Expr, Func, Raw, wrap

__all__ = ["avg", "coalesce", "count", "length", "lower", "max", "min", "raw", "sum", "upper"]


def count(expr: Expr[Any] | None = None, /, *, distinct: bool = False) -> Expr[int]:
    """`count(*)`, or the number of rows where `expr` isn't NULL; with `distinct=True`, of different values."""
    if expr is None:
        if distinct:
            raise TypeError("count(distinct=True) needs an expression")
        return Func("count", ())
    return Func("count", (expr,), distinct=distinct)


def sum[N: (int, float)](expr: Expr[N | None], /) -> Expr[N | None]:
    """The total, or None when there are no rows."""
    return Func("sum", (expr,))


def avg(expr: Expr[float | None], /) -> Expr[float | None]:
    """The mean, or None when there are no rows."""
    return Func("avg", (expr,))


def min[T](expr: Expr[T], /) -> Expr[T | None]:
    """The smallest value, or None when there are no rows."""
    return Func("min", (expr,), expr.decoder)


def max[T](expr: Expr[T], /) -> Expr[T | None]:
    """The largest value, or None when there are no rows."""
    return Func("max", (expr,), expr.decoder)


@overload
def lower(expr: Expr[str], /) -> Expr[str]: ...
@overload
def lower(expr: Expr[str | None], /) -> Expr[str | None]: ...
def lower(expr: Expr[str | None], /) -> Expr[str | None]:
    """Lowercase. SQLite only changes ASCII letters."""
    return Func("lower", (expr,))


@overload
def upper(expr: Expr[str], /) -> Expr[str]: ...
@overload
def upper(expr: Expr[str | None], /) -> Expr[str | None]: ...
def upper(expr: Expr[str | None], /) -> Expr[str | None]:
    """Uppercase. SQLite only changes ASCII letters."""
    return Func("upper", (expr,))


@overload
def length(expr: Expr[str] | Expr[bytes], /) -> Expr[int]: ...
@overload
def length(expr: Expr[str | None] | Expr[bytes | None], /) -> Expr[int | None]: ...
def length(expr: Expr[str | None] | Expr[bytes | None], /) -> Expr[int | None]:
    """Characters in text, or bytes in a blob."""
    return Func("length", (expr,))


def coalesce[T](expr: Expr[T | None], fallback: T | Expr[T], /) -> Expr[T]:
    """`expr`, or `fallback` where it's NULL: `fn.coalesce(fn.max(User.score), 0)`."""
    return Func("coalesce", (expr, wrap(fallback)), cast(Callable[[Any], T], expr.decoder))


def raw(sql: str, *params: Value) -> Expr[Any]:
    """SQL that pyrosequel doesn't cover, with `?` for each of `params`: `fn.raw("julianday(?)", "now")`.
    It's put in parentheses wherever it's used."""
    return Raw(sql, params)
