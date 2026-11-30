"""The database: a connection that runs statements on its own thread, one at a time."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import AsyncGenerator, Callable, Coroutine, Generator, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from functools import partial
from os import PathLike
from types import TracebackType
from typing import Any, Self, cast, overload

from ._sql import SQLValue, Value, adapt, quote
from .errors import NotFound
from .expr import Expr
from .model import Col, Model, create_table_sql, from_row, key_of
from .query import Delete, Select, Update

logger = logging.getLogger("pyrosequel")

STRICT_VERSION = (3, 37, 0)
"""The first SQLite with STRICT tables."""


def connect(path: str | PathLike[str] = ":memory:", *, timeout: float = 5.0) -> Database:
    """A database at `path`. Use it with `async with`, or `await` it and close it yourself:

        async with pyrosequel.connect("app.db") as db:
            ...

    `timeout` is how many seconds to wait for another connection's write lock on the file.
    """
    return Database(path, timeout=timeout)


class _Level:
    """The database outside any transaction (the root), or one open transaction inside its parent.

    Its lock is held for each statement that runs at this level, and for the whole of each transaction
    opened inside it, so statements and transactions at one level take turns, whichever task they're in.
    """

    __slots__ = ("depth", "lock", "open", "parent")

    def __init__(self, parent: _Level | None) -> None:
        self.parent = parent
        self.depth: int = 0 if parent is None else parent.depth + 1
        self.lock = asyncio.Lock()
        self.open = True

    @property
    def savepoint(self) -> str:
        return f"pyrosequel_{self.depth}"


class Database:
    """An SQLite database. Statements run on a thread of their own, one at a time, so they don't block the
    event loop. Each statement commits as it runs, unless it's inside `async with db.transaction()`."""

    def __init__(self, path: str | PathLike[str] = ":memory:", *, timeout: float = 5.0) -> None:
        self.path = path
        self.timeout = timeout
        self._connection: sqlite3.Connection | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._root: _Level | None = None
        self._opening: asyncio.Future[None] | None = None
        self._context = ContextVar[_Level | None](f"pyrosequel transaction on {id(self):x}", default=None)
        """The innermost transaction this code runs in, if any."""

    def __repr__(self) -> str:
        return f"Database({self.path!r})"

    # Opening and closing

    async def open(self) -> Self:
        if self._connection is None:
            if self._opening is None:
                self._opening = asyncio.ensure_future(self._open())
            opening = self._opening
            try:
                await asyncio.shield(opening)
            finally:
                if opening.done() and self._opening is opening:
                    self._opening = None
        return self

    async def _open(self) -> None:
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pyrosequel")
        try:
            connection = await asyncio.get_running_loop().run_in_executor(executor, self._connect)
        except BaseException:
            executor.shutdown(wait=False)
            raise
        self._connection, self._executor, self._root = connection, executor, _Level(None)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=self.timeout, autocommit=True)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    async def close(self) -> None:
        """Wait for running statements and transactions, then close."""
        root = self._root
        if root is None or not root.open:
            return
        if self._level().depth:
            raise RuntimeError("can't close the database inside one of its transactions")
        async with root.lock:
            if not root.open:
                return
            root.open = False
            connection, executor = self._connection, self._executor
            self._connection = self._executor = None
            if connection is not None and executor is not None:
                await asyncio.get_running_loop().run_in_executor(executor, connection.close)
                await asyncio.to_thread(executor.shutdown)  # the worker thread is gone when close() returns

    def __await__(self) -> Generator[Any, None, Self]:
        return self.open().__await__()

    async def __aenter__(self) -> Self:
        return await self.open()

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.close()

    # Statements

    def _level(self) -> _Level:
        """The innermost open transaction this code runs in, or the root. A transaction that has ended
        leaves its value behind in tasks started inside it; those tasks go back to the level around it."""
        level = self._context.get()
        while level is not None and not level.open:
            level = level.parent
        if level is None:
            level = self._root
        if level is None or not level.open:
            raise RuntimeError("the database isn't open: use `async with connect(...) as db`, or `await db.open()`")
        return level

    async def _run[R](self, work: Callable[[sqlite3.Connection], R]) -> R:
        connection, executor = self._connection, self._executor
        if connection is None or executor is None:
            raise RuntimeError("the database isn't open: use `async with connect(...) as db`, or `await db.open()`")
        return await asyncio.get_running_loop().run_in_executor(executor, work, connection)

    async def _statement[R](self, work: Callable[[sqlite3.Connection], R]) -> R:
        """Run `work` at this code's level, after the statements and transactions already waiting there."""
        while True:
            level = self._level()
            async with level.lock:
                if level.open:  # else it ended while we waited: look again
                    return await self._run(partial(_in_transaction, work) if level.depth else work)

    async def execute(self, sql: str, params: Sequence[Value] = ()) -> int:
        """Run one statement, and return how many rows it changed."""
        values = _values(sql, params)
        return await self._statement(lambda c: c.execute(sql, values).rowcount)

    async def fetch(self, sql: str, params: Sequence[Value] = ()) -> list[tuple[Any, ...]]:
        """Run one query, and return its rows as tuples, as SQLite gives them."""
        values = _values(sql, params)
        return await self._statement(lambda c: c.execute(sql, values).fetchall())

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[None, None]:
        """`async with db.transaction():` commits the statements inside when the block ends, or rolls them back
        if it raises. Statements from other tasks wait until it's done.

        Transactions nest: an inner one that raises rolls back only its own statements. Tasks started inside
        a transaction run their statements in it, one at a time, and it waits for their own nested
        transactions before it ends. It starts with `BEGIN IMMEDIATE`, so another connection to the same file
        waits for it instead of failing halfway through."""
        while True:
            parent = self._level()
            await parent.lock.acquire()
            if parent.open:
                break
            parent.lock.release()
        level = _Level(parent)
        try:
            await _finish(self._run(partial(_begin, level.savepoint if parent.depth else None)))
        except BaseException:
            try:
                await _finish(self._run(partial(_end, level.savepoint if parent.depth else None, failed=True)))
            finally:
                level.open = False
                parent.lock.release()
            raise
        token = self._context.set(level)
        failed = True
        try:
            yield
            failed = False
        finally:
            with suppress(ValueError):  # an async generator closed by the event loop, in another context
                self._context.reset(token)
            try:
                await _finish(self._end(level, failed))
            finally:
                parent.lock.release()

    async def _end(self, level: _Level, failed: bool) -> None:
        async with level.lock:  # wait for statements and transactions of tasks started inside
            level.open = False
            await self._run(partial(_end, level.savepoint if level.depth > 1 else None, failed=failed))

    # Tables

    async def create_tables(self, *models: type[Model], exist_ok: bool = True) -> None:
        """`CREATE TABLE` for each model, and its indexes. Tables that exist are left alone unless `exist_ok`
        is False; they aren't changed to match the model."""
        if sqlite3.sqlite_version_info < STRICT_VERSION and any(model.__strict__ for model in models):
            raise RuntimeError(
                f"SQLite {sqlite3.sqlite_version} doesn't have STRICT tables, which need 3.37: "
                "pass strict=False to the models, as in `class User(Model, strict=False)`"
            )
        async with self.transaction():
            for model in models:
                for sql in create_table_sql(model, exist_ok):
                    await self.execute(sql)

    async def drop_tables(self, *models: type[Model], missing_ok: bool = True) -> None:
        async with self.transaction():
            for model in models:
                await self.execute(f"DROP TABLE {'IF EXISTS ' if missing_ok else ''}{quote(model.__table__)}")

    # Queries

    @overload
    def select[M: Model](self, model: type[M], /) -> Select[M]: ...
    @overload
    def select[A](self, a: Expr[A], /) -> Select[A]: ...
    @overload
    def select[A, B](self, a: Expr[A], b: Expr[B], /) -> Select[tuple[A, B]]: ...
    @overload
    def select[A, B, C](self, a: Expr[A], b: Expr[B], c: Expr[C], /) -> Select[tuple[A, B, C]]: ...
    @overload
    def select[A, B, C, D](self, a: Expr[A], b: Expr[B], c: Expr[C], d: Expr[D], /) -> Select[tuple[A, B, C, D]]: ...
    @overload
    def select[A, B, C, D, E](
        self, a: Expr[A], b: Expr[B], c: Expr[C], d: Expr[D], e: Expr[E], /
    ) -> Select[tuple[A, B, C, D, E]]: ...
    @overload
    def select(self, *columns: Expr[Any]) -> Select[Any]: ...
    def select(self, *what: type[Model] | Expr[Any]) -> Select[Any]:
        """Objects of a model (`db.select(User)`), or values: `db.select(User.name)` gives strings, and
        `db.select(User.name, User.score)` gives tuples."""
        if not what:
            raise TypeError("select() needs a model or at least one column")
        first = what[0]
        if isinstance(first, type):
            if len(what) > 1 or not issubclass(cast(type, first), Model):
                raise TypeError("select() takes a model, or columns and other expressions, but not both")
            return Select(self, first.__columns__, partial(from_row, first), first)
        columns: list[Expr[Any]] = []
        for column in what:
            if not isinstance(column, Expr):
                raise TypeError(f"select() takes a model, or columns and other expressions, not {column!r}")
            columns.append(column)
        decoders = [column.decoder for column in columns]
        if len(decoders) == 1:
            decode = decoders[0]

            def one_value(row: Sequence[Any]) -> Any:
                return decode(row[0])

            decoded: Callable[[Sequence[Any]], Any] = one_value
        else:

            def several_values(row: Sequence[Any]) -> tuple[Any, ...]:
                return tuple(decode(value) for decode, value in zip(decoders, row, strict=True))

            decoded = several_values
        source = next((source for column in columns if (source := column.source()) is not None), None)
        return Select(self, tuple(columns), decoded, source)

    def update(self, model: type[Model]) -> Update:
        """`UPDATE`: `await db.update(User).set(User.score, 0).where(User.id == 3)`."""
        return Update(self, model)

    def delete(self, model: type[Model]) -> Delete:
        """`DELETE`: `await db.delete(Session).where(Session.expires < now)`."""
        return Delete(self, model)

    # Objects

    async def add[M: Model](self, obj: M) -> M:
        """Insert the object as a row. A `primary_key()` column is set on it from the new row."""
        model = type(obj)
        columns = [col for col in model.__columns__ if col.name in obj.__dict__]
        names = [col.name for col in columns]
        values = [_checked(col, obj) for col in columns]
        table = quote(model.__table__)
        if names:
            placeholders = ", ".join("?" for _ in names)
            sql = f"INSERT INTO {table} ({', '.join(map(quote, names))}) VALUES ({placeholders})"
        else:
            sql = f"INSERT INTO {table} DEFAULT VALUES"
        logger.debug("%s %r", sql, values)
        rowid = await self._statement(lambda c: c.execute(sql, values).lastrowid)
        key = model.__primary_key__
        if key is not None and key.spec.auto and key.name not in obj.__dict__:
            obj.__dict__[key.name] = rowid
        return obj

    async def add_all[M: Model](self, objects: Iterable[M]) -> list[M]:
        """Insert each object, in one transaction."""
        async with self.transaction():
            return [await self.add(obj) for obj in objects]

    async def get[M: Model](self, model: type[M], key: Value) -> M | None:
        """The object whose primary key is `key`, or None."""
        column = model.__primary_key__
        if column is None:
            raise TypeError(f"{model.__name__} has no primary key")
        return await self.select(model).where(column == key).first()

    async def save(self, obj: Model) -> None:
        """Write the object's values to its row, found by its primary key. Raises `NotFound` if there's no row."""
        model = type(obj)
        key, value = key_of(obj)
        columns = [col for col in model.__columns__ if col is not key]
        if not columns:
            return
        assignments = ", ".join(f"{quote(col.name)} = ?" for col in columns)
        sql = f"UPDATE {quote(model.__table__)} SET {assignments} WHERE {quote(key.name)} = ?"
        if not await self.execute(sql, [*(_checked(col, obj) for col in columns), value]):
            raise NotFound(f"there's no {model.__name__} with {key.name} = {value!r}")

    async def remove(self, obj: Model) -> None:
        """Delete the object's row, found by its primary key. Raises `NotFound` if there's no row."""
        model = type(obj)
        key, value = key_of(obj)
        if not await self.execute(f"DELETE FROM {quote(model.__table__)} WHERE {quote(key.name)} = ?", [value]):
            raise NotFound(f"there's no {model.__name__} with {key.name} = {value!r}")


def _checked(col: Col[Any], obj: Model) -> SQLValue:
    value = obj.__dict__[col.name]
    col.check(value)
    return adapt(value)


def _values(sql: str, params: Sequence[Value]) -> list[SQLValue]:
    values = [adapt(param) for param in params]
    logger.debug("%s %r", sql, values)
    return values


async def _finish[R](step: Coroutine[Any, Any, R]) -> R:
    """Run a step that begins or ends a transaction to the end, even if the task is cancelled meanwhile, so
    that SQLite and the bookkeeping agree; a cancellation is raised once the step is done."""
    task = asyncio.ensure_future(step)
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                raise
            cancelled = True
        else:
            break
    if cancelled:
        raise asyncio.CancelledError
    return result


def _in_transaction[R](work: Callable[[sqlite3.Connection], R], connection: sqlite3.Connection) -> R:
    if not connection.in_transaction:
        raise sqlite3.OperationalError(
            "SQLite rolled the transaction back after an error inside it, so its statements are gone: "
            "start a new transaction"
        )
    return work(connection)


def _begin(savepoint: str | None, connection: sqlite3.Connection) -> None:
    if savepoint is None:
        connection.execute("BEGIN IMMEDIATE")
    else:
        _in_transaction(lambda c: c.execute(f"SAVEPOINT {savepoint}"), connection)


def _end(savepoint: str | None, connection: sqlite3.Connection, *, failed: bool) -> None:
    """Commit or roll back a transaction, or release or roll back to a savepoint."""
    if not connection.in_transaction:  # it never began, or SQLite rolled it back after an error
        if failed:
            return
        _in_transaction(lambda c: None, connection)
    if savepoint is not None:
        if failed:
            connection.execute(f"ROLLBACK TO {savepoint}")
        connection.execute(f"RELEASE {savepoint}")
    elif failed:
        connection.execute("ROLLBACK")
    else:
        try:
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
