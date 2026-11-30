import unittest
from datetime import date, datetime

from pyrosequel import Col, Database, Model, column, connect, foreign, primary_key


class User(Model, table="users"):
    id: Col[int] = primary_key()
    name: Col[str] = column(unique=True)
    score: Col[int] = column(default=0)
    admin: Col[bool] = column(default=False)
    bio: Col[str | None] = column(default=None)
    born: Col[date | None] = column(default=None)


class Post(Model, table="posts"):
    id: Col[int] = primary_key()
    author: Col[int] = foreign(User.id, on_delete="cascade", index=True)
    title: Col[str]
    published: Col[datetime | None] = column(default=None)
    rating: Col[float] = column(default=0.0)
    data: Col[bytes | None] = column(default=None)


def now() -> int:
    return 1000


class Session(Model):
    token: Col[str] = column(primary_key=True)
    user: Col[int] = foreign(User.id)
    last_seen: Col[int] = column(default_factory=now)


class DatabaseTest(unittest.IsolatedAsyncioTestCase):
    """A fresh in-memory database with the tables above."""

    db: Database

    async def asyncSetUp(self) -> None:
        self.db = await connect()
        await self.db.create_tables(User, Post, Session)

    async def asyncTearDown(self) -> None:
        await self.db.close()

    async def users(self, *names: str, score: int = 0) -> list[User]:
        return await self.db.add_all(User(name=name, score=score) for name in names)
