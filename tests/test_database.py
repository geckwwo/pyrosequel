import asyncio
import contextlib
import sqlite3
import tempfile
import unittest
from collections.abc import AsyncGenerator
from pathlib import Path
from unittest import mock

from pyrosequel import Database, IntegrityError, connect

from .support import DatabaseTest, Post, User


class Rollback(Exception):
    pass


class PersistenceTest(unittest.IsolatedAsyncioTestCase):
    async def test_writes_are_saved(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "app.db"
            async with connect(path) as db:
                await db.create_tables(User)
                gecko = await db.add(User(name="gecko"))
                await db.update(User).set(User.score, 3)
            gecko.score = 3
            async with connect(path) as db:
                self.assertEqual(await db.select(User), [gecko])

    async def test_lifecycle(self) -> None:
        db = Database()
        with self.assertRaisesRegex(RuntimeError, "isn't open"):
            await db.fetch("SELECT 1")
        self.assertIs(await db, db)
        self.assertIs(await db.open(), db)  # already open
        self.assertEqual(await db.fetch("SELECT ?", [True]), [(1,)])
        await db.close()
        await db.close()
        with self.assertRaisesRegex(RuntimeError, "isn't open"):
            await db.fetch("SELECT 1")
        async with db:  # reopens
            self.assertEqual(await db.fetch("SELECT 2"), [(2,)])

    async def test_old_sqlite(self) -> None:
        async with connect() as db:
            with (
                mock.patch.object(sqlite3, "sqlite_version_info", (3, 31, 1)),
                self.assertRaisesRegex(RuntimeError, "strict=False"),
            ):
                await db.create_tables(User)

    async def test_create_and_drop(self) -> None:
        async with connect() as db:
            await db.create_tables(User, Post)
            await db.create_tables(User, Post)
            with self.assertRaises(sqlite3.OperationalError):
                await db.create_tables(User, exist_ok=False)
            await db.drop_tables(Post, User)
            await db.drop_tables(Post, User)
            self.assertEqual(await db.fetch("SELECT name FROM sqlite_master"), [])


class TransactionTest(DatabaseTest):
    async def names(self) -> list[str]:
        return await self.db.select(User.name).order_by(User.id)

    async def test_commit_and_rollback(self) -> None:
        async with self.db.transaction():
            await self.users("a", "b")
        with self.assertRaises(Rollback):
            async with self.db.transaction():
                await self.users("c")
                raise Rollback
        self.assertEqual(await self.names(), ["a", "b"])

    async def test_nested_transactions(self) -> None:
        async with self.db.transaction():
            await self.users("a")
            with self.assertRaises(Rollback):
                async with self.db.transaction():
                    await self.users("b")
                    raise Rollback
            async with self.db.transaction():
                await self.users("c")
        self.assertEqual(await self.names(), ["a", "c"])

    async def test_add_all_is_one_transaction(self) -> None:
        with self.assertRaises(IntegrityError):
            await self.users("a", "b", "a")
        self.assertEqual(await self.names(), [])

    async def test_other_tasks_wait(self) -> None:
        events: list[str] = []
        started = asyncio.Event()

        async def other() -> None:
            await started.wait()
            await self.users("other")
            events.append("other added")

        task = asyncio.create_task(other())
        with self.assertRaises(Rollback):
            async with self.db.transaction():
                await self.users("mine")
                started.set()
                await asyncio.sleep(0.05)
                events.append("rolling back")
                raise Rollback
        await task
        self.assertEqual(events, ["rolling back", "other added"])
        self.assertEqual(await self.names(), ["other"])

    async def test_a_task_that_outlives_its_transaction_waits_like_any_other(self) -> None:
        go = asyncio.Event()

        async def leftover() -> None:
            await go.wait()
            await self.users("leftover")

        async with self.db.transaction():
            task = asyncio.create_task(leftover())  # copies the transaction's context
        with self.assertRaises(Rollback):
            async with self.db.transaction():
                go.set()
                await asyncio.sleep(0.05)
                raise Rollback  # would roll back the leftover's row if it had slipped in
        await task
        self.assertEqual(await self.names(), ["leftover"])

    async def test_cancelled_transactions_roll_back(self) -> None:
        inside = asyncio.Event()

        async def work() -> None:
            async with self.db.transaction():
                await self.users("a")
                inside.set()
                await asyncio.sleep(10)

        task = asyncio.create_task(work())
        await inside.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(await self.names(), [])

    async def test_close_waits_and_refuses_inside(self) -> None:
        async with self.db.transaction():
            with self.assertRaisesRegex(RuntimeError, "inside one of its transactions"):
                await self.db.close()
        self.assertEqual(await self.names(), [])


SLOW = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 3000000) SELECT count(*) FROM n"
"""Keeps the worker thread busy for a while."""


class HardCasesTest(DatabaseTest):
    """Cases from review: cancellation at each step, tasks inside transactions, and SQLite's own rollbacks."""

    async def names(self) -> list[str]:
        return await self.db.select(User.name).order_by(User.id)

    async def test_cancelled_while_beginning(self) -> None:
        async def work() -> None:
            async with self.db.transaction():
                await self.users("inside")

        task = asyncio.create_task(work())
        await asyncio.sleep(0)  # the task is now waiting for BEGIN
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await self.users("after")
        async with self.db.transaction():  # fails if BEGIN was left open
            await self.users("later")
        self.assertEqual(await self.names(), ["after", "later"])

    async def test_cancelled_while_committing(self) -> None:
        leaving = asyncio.Event()

        async def work() -> None:
            async with self.db.transaction():
                await self.users("kept")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.db.fetch(SLOW), 0.01)  # keeps running on the worker
                leaving.set()

        task = asyncio.create_task(work())
        await leaving.wait()
        for _ in range(5):
            await asyncio.sleep(0)  # until COMMIT is queued behind the slow statement
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        async with self.db.transaction():  # fails if the COMMIT never ran
            await self.users("later")
        self.assertEqual(await self.names(), ["kept", "later"])

    async def test_abandoned_async_generator(self) -> None:
        await self.users("a", "b")

        async def rows() -> AsyncGenerator[str]:
            async with self.db.transaction():
                for name in await self.names():
                    yield name

        async for _ in rows():
            break  # the event loop closes the generator later, in another context
        for _ in range(5):
            await asyncio.sleep(0)
        await asyncio.wait_for(self.users("c"), 1)  # waits forever if the lock was kept
        async with asyncio.timeout(1), self.db.transaction():
            await self.users("d")
        self.assertEqual(await self.names(), ["a", "b", "c", "d"])

    async def test_sibling_tasks_take_turns_with_nested_transactions(self) -> None:
        async def failing() -> None:
            async with self.db.transaction():
                await self.users("a1")
                await asyncio.sleep(0.01)
                await self.users("a2")
                raise Rollback

        async def working() -> None:
            async with self.db.transaction():
                await self.users("b1")
                await asyncio.sleep(0.01)
                await self.users("b2")

        async with self.db.transaction():
            results = await asyncio.gather(failing(), working(), return_exceptions=True)
        self.assertIsInstance(results[0], Rollback)
        self.assertEqual(await self.names(), ["b1", "b2"])

    async def test_a_transaction_waits_for_its_childrens_transactions(self) -> None:
        started, finish = asyncio.Event(), asyncio.Event()

        async def child() -> None:
            async with self.db.transaction():
                await self.users("c1")
                started.set()
                await finish.wait()
                await self.users("c2")
                raise Rollback

        async with self.db.transaction():
            await self.users("parent")
            task = asyncio.create_task(child())
            await started.wait()
            asyncio.get_running_loop().call_later(0.02, finish.set)
        with self.assertRaises(Rollback):
            await task
        self.assertEqual(await self.names(), ["parent"])

    async def test_sqlite_rolling_back_by_itself(self) -> None:
        with self.assertRaisesRegex(sqlite3.OperationalError, "rolled the transaction back"):
            async with self.db.transaction():
                await self.users("a")
                with self.assertRaises(IntegrityError):
                    await self.db.execute('INSERT OR ROLLBACK INTO "users" ("name") VALUES (?)', ["a"])
                await self.users("b")
        self.assertEqual(await self.names(), [])

    async def test_concurrent_opens_share_one_connection(self) -> None:
        db = Database()
        with mock.patch.object(sqlite3, "connect", wraps=sqlite3.connect) as connect_calls:
            await asyncio.gather(db.open(), db.open(), db.open())
        self.assertEqual(connect_calls.call_count, 1)
        await db.close()


class FileLockTest(unittest.IsolatedAsyncioTestCase):
    async def test_two_connections_wait_for_each_other(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "app.db"
            async with connect(path) as first, connect(path) as second:
                await first.create_tables(User)
                await first.add(User(name="counter"))

                async def bump(db: Database) -> None:
                    async with db.transaction():
                        score = await db.select(User.score).one()
                        await asyncio.sleep(0.05)
                        await db.update(User).set(User.score, score + 1)

                await asyncio.gather(bump(first), bump(second))
                self.assertEqual(await first.select(User.score).one(), 2)
