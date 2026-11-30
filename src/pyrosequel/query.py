"""Queries. Each method returns a new query, so a query can be kept and built on, and clauses can be added
in any order: they're written in the order SQL needs."""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, Self

from ._sql import Builder, Node, SQLValue, quote
from .errors import MultipleFound, NotFound
from .expr import Expr, Ordering
from .model import Col, Model

if TYPE_CHECKING:
    from .database import Database

type JoinKind = Literal["JOIN", "LEFT JOIN"]


def _where(b: Builder, conditions: tuple[Expr[bool], ...]) -> str:
    return " WHERE " + " AND ".join(condition.compile(b) for condition in conditions) if conditions else ""


@dataclass(frozen=True, eq=False)
class Select[R](Node):
    """`SELECT`. Make one with `db.select(Model)` for objects, or `db.select(Model.column, ...)` for values.

    Await it, or call `all()`, for a list of rows; `first()`, `one()`, `count()` and `exists()` run it
    differently. `sql()` shows the statement without running it.
    """

    _db: Database
    _columns: tuple[Expr[Any], ...]
    _decode: Callable[[Sequence[Any]], R]
    _source: type[Model] | None
    _joins: tuple[tuple[JoinKind, type[Model], Expr[bool]], ...] = ()
    _conditions: tuple[Expr[bool], ...] = ()
    _groups: tuple[Expr[Any], ...] = ()
    _group_conditions: tuple[Expr[bool], ...] = ()
    _orderings: tuple[Ordering, ...] = ()
    _limit: int | None = None
    _offset: int | None = None
    _distinct: bool = False

    # Building

    def where(self, *conditions: Expr[bool]) -> Self:
        """Rows that meet every condition. Calling it again adds more conditions."""
        return replace(self, _conditions=self._conditions + conditions)

    def join(self, model: type[Model], on: Expr[bool]) -> Self:
        """`JOIN`: rows of `model` that match `on`, such as `Post.author == User.id`."""
        return replace(self, _joins=(*self._joins, ("JOIN", model, on)))

    def left_join(self, model: type[Model], on: Expr[bool]) -> Self:
        """`LEFT JOIN`: like `join()`, but rows without a match stay, with NULL for `model`'s columns."""
        return replace(self, _joins=(*self._joins, ("LEFT JOIN", model, on)))

    def order_by(self, *keys: Expr[Any] | Ordering) -> Self:
        """Sort by `keys`, ascending unless a key is `column.desc()`. Calling it again adds more keys."""
        orderings = tuple(key if isinstance(key, Ordering) else key.asc() for key in keys)
        return replace(self, _orderings=self._orderings + orderings)

    def group_by(self, *exprs: Expr[Any]) -> Self:
        return replace(self, _groups=self._groups + exprs)

    def having(self, *conditions: Expr[bool]) -> Self:
        """Conditions on groups, such as `fn.count() > 3`."""
        return replace(self, _group_conditions=self._group_conditions + conditions)

    def limit(self, count: int) -> Self:
        if count < 0:
            raise ValueError("limit() takes 0 or more")
        return replace(self, _limit=count)

    def offset(self, count: int) -> Self:
        if count < 0:
            raise ValueError("offset() takes 0 or more")
        return replace(self, _offset=count)

    def page(self, number: int, size: int) -> Self:
        """Page `number` of the results, counting from 1, with `size` rows a page."""
        if number < 1 or size < 1:
            raise ValueError("pages count from 1, and hold at least 1 row")
        return replace(self, _limit=size, _offset=(number - 1) * size)

    def distinct(self) -> Self:
        return replace(self, _distinct=True)

    # Running

    async def all(self) -> list[R]:
        sql, params = self.sql()
        return [self._decode(row) for row in await self._db.fetch(sql, params)]

    def __await__(self) -> Generator[Any, None, list[R]]:
        return self.all().__await__()

    async def first(self) -> R | None:
        """The first row, or None."""
        rows = await self._limited(1).all()
        return rows[0] if rows else None

    async def one(self) -> R:
        """The only row. Raises `NotFound` when there's none and `MultipleFound` when there's more than one."""
        rows = await self._limited(2).all()
        if not rows:
            raise NotFound(f"no {self._what()} matches")
        if len(rows) > 1:
            raise MultipleFound(f"more than one {self._what()} matches")
        return rows[0]

    async def count(self) -> int:
        """How many rows the query gives."""
        b = Builder()
        rows = await self._db.fetch(f"SELECT count(*) FROM ({self.compile(b)})", b.params)
        return rows[0][0]

    async def exists(self) -> bool:
        """Whether the query gives any rows."""
        b = Builder()
        rows = await self._db.fetch(f"SELECT EXISTS ({self.compile(b)})", b.params)
        return bool(rows[0][0])

    # SQL

    def sql(self) -> tuple[str, list[SQLValue]]:
        """The statement and its parameters."""
        b = Builder()
        return self.compile(b), b.params

    def compile(self, b: Builder) -> str:
        source = self._from()
        distinct = "DISTINCT " if self._distinct else ""
        columns = ", ".join(col.compile(b) for col in self._columns)
        sql = f"SELECT {distinct}{columns} FROM {quote(source.__table__)}"
        for kind, model, on in self._joins:
            sql += f" {kind} {quote(model.__table__)} ON {on.compile(b)}"
        sql += _where(b, self._conditions)
        if self._groups:
            sql += " GROUP BY " + ", ".join(expr.compile(b) for expr in self._groups)
        if self._group_conditions:
            sql += " HAVING " + " AND ".join(condition.compile(b) for condition in self._group_conditions)
        if self._orderings:
            sql += " ORDER BY " + ", ".join(ordering.compile(b) for ordering in self._orderings)
        if self._limit is not None or self._offset is not None:
            sql += f" LIMIT {b.param(-1 if self._limit is None else self._limit)}"
            if self._offset is not None:
                sql += f" OFFSET {b.param(self._offset)}"
        return sql

    def _from(self) -> type[Model]:
        """The table to select from: the first one the columns read, or else the conditions."""
        if self._source is not None:
            return self._source
        for expr in (*self._conditions, *self._groups, *self._group_conditions):
            if (source := expr.source()) is not None:
                return source
        raise ValueError(
            "the query has nothing to select from: select a model or one of its columns, "
            "or count with db.select(Model).count()"
        )

    def _limited(self, count: int) -> Self:
        return replace(self, _limit=count if self._limit is None else min(self._limit, count))

    def _what(self) -> str:
        return f"{self._from().__name__} row"


@dataclass(frozen=True, eq=False)
class Update(Node):
    """`UPDATE`: `await db.update(User).set(User.score, User.score + 1).where(User.id == 3)`.
    Awaiting it, or `run()`, gives the number of rows changed."""

    _db: Database
    _model: type[Model]
    _values: tuple[tuple[Col[Any], Expr[Any]], ...] = ()
    _conditions: tuple[Expr[bool], ...] = ()

    def set[T](self, column: Col[T], value: T | Expr[T]) -> Self:
        if column.model is not self._model:
            raise ValueError(f"{column!r} isn't a column of {self._model.__name__}")
        values = tuple((col, old) for col, old in self._values if col is not column)
        return replace(self, _values=(*values, (column, column.assigned(value))))

    def where(self, *conditions: Expr[bool]) -> Self:
        return replace(self, _conditions=self._conditions + conditions)

    async def run(self) -> int:
        sql, params = self.sql()
        return await self._db.execute(sql, params)

    def __await__(self) -> Generator[Any, None, int]:
        return self.run().__await__()

    def sql(self) -> tuple[str, list[SQLValue]]:
        b = Builder()
        return self.compile(b), b.params

    def compile(self, b: Builder) -> str:
        if not self._values:
            raise ValueError("nothing to update: call .set(column, value) first")
        values = ", ".join(f"{quote(col.name)} = {value.compile(b)}" for col, value in self._values)
        return f"UPDATE {quote(self._model.__table__)} SET {values}{_where(b, self._conditions)}"


@dataclass(frozen=True, eq=False)
class Delete(Node):
    """`DELETE`: `await db.delete(Session).where(Session.expires < now)`. Without `where()`, every row goes.
    Awaiting it, or `run()`, gives the number of rows deleted."""

    _db: Database
    _model: type[Model]
    _conditions: tuple[Expr[bool], ...] = ()

    def where(self, *conditions: Expr[bool]) -> Self:
        return replace(self, _conditions=self._conditions + conditions)

    async def run(self) -> int:
        sql, params = self.sql()
        return await self._db.execute(sql, params)

    def __await__(self) -> Generator[Any, None, int]:
        return self.run().__await__()

    def sql(self) -> tuple[str, list[SQLValue]]:
        b = Builder()
        return self.compile(b), b.params

    def compile(self, b: Builder) -> str:
        return f"DELETE FROM {quote(self._model.__table__)}{_where(b, self._conditions)}"
