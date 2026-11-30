"""Checked by pyright, never run: what the types promise.

Each `# pyright: ignore[...]` marks a mistake that has to stay a type error. The project sets
`reportUnnecessaryTypeIgnoreComment`, so if one of them stops being an error, pyright fails.
"""

from datetime import date, datetime
from typing import assert_type

from pyrosequel import Col, Database, Expr, Select, Update, all_of, fn

from .support import Post, User


async def models() -> None:
    user = User(name="gecko")
    assert_type(user.name, str)
    assert_type(user.bio, str | None)
    assert_type(user.born, date | None)
    assert_type(User.name, Col[str])
    user.bio = None
    user.score = "high"  # pyright: ignore[reportAttributeAccessIssue]
    User(name=1)  # pyright: ignore[reportArgumentType]
    User(name="x", id=1)  # pyright: ignore[reportCallIssue]
    User()  # pyright: ignore[reportCallIssue]
    Post(author=1, title="t", published=date(2024, 1, 1))  # pyright: ignore[reportArgumentType]


def expressions() -> None:
    assert_type(User.score + 1, Expr[int])
    assert_type(2 * (User.score - 1), Expr[int])
    assert_type(Post.rating / 2, Expr[float])
    assert_type(User.name == "gecko", Expr[bool])
    assert_type((User.score > 1) & User.admin, Expr[bool])
    assert_type(~User.admin | User.bio.is_null(), Expr[bool])
    assert_type(User.bio.startswith("a"), Expr[bool])
    assert_type(all_of(User.admin, User.score < 3), Expr[bool])
    assert_type(fn.coalesce(fn.max(User.score), 0), Expr[int])
    assert_type(fn.upper(User.bio), Expr[str | None])
    # Nullable and non-null, and ints and floats, mix as they do in SQL.
    assert_type(User.bio == User.name, Expr[bool])
    assert_type(User.name == User.bio, Expr[bool])
    assert_type(User.score * 1.5, Expr[float])
    assert_type(Post.rating + User.score, Expr[float])
    assert_type(1.5 * User.score, Expr[float])
    assert_type(fn.max(User.score) + 1, Expr[int | None])
    assert_type(-fn.max(Post.rating), Expr[float | None])
    assert_type(fn.sum(User.score), Expr[int | None])
    assert_type(fn.avg(User.score), Expr[float | None])
    _ = User.score < "x"  # pyright: ignore[reportOperatorIssue, reportUnknownVariableType]
    User.name + 1  # pyright: ignore[reportOperatorIssue, reportUnusedExpression]
    (User.score > 1) & User.score  # pyright: ignore[reportOperatorIssue, reportUnusedExpression]
    User.score.startswith("1")  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
    User.name.in_([1, 2])  # pyright: ignore[reportArgumentType]
    User.score.between(1, "9")  # pyright: ignore[reportArgumentType]


async def queries(db: Database) -> None:
    assert_type(db.select(User), Select[User])
    assert_type(await db.select(User), list[User])
    assert_type(await db.select(User).first(), User | None)
    assert_type(await db.select(User.name).one(), str)
    assert_type(await db.select(User.name, Post.published).all(), list[tuple[str, datetime | None]])
    assert_type(await db.select(fn.count()).where(User.admin).one(), int)
    assert_type(await db.select(User.bio, fn.upper(User.name)).all(), list[tuple[str | None, str]])
    db.select(Post).join(User, Post.author == User.id).where(User.id.in_(db.select(Post.author)))
    db.update(User).set(User.bio, User.name).set(User.bio, fn.lower(User.name)).set(User.bio, None)
    assert_type(await db.select(fn.max(User.score)).one(), int | None)
    assert_type(await db.select(User).count(), int)
    assert_type(await db.get(User, 1), User | None)
    assert_type(await db.add(User(name="a")), User)
    assert_type(db.update(User).set(User.score, User.score + 1), Update)
    assert_type(await db.delete(User).where(User.id == 1), int)
    db.select(User).where(User.score)  # pyright: ignore[reportArgumentType]
    db.select(User).where(User.name == 5)  # pyright: ignore[reportArgumentType]
    db.update(User).set(User.score, "x")  # pyright: ignore[reportArgumentType]
    db.update(User).set(User.name, User.bio)  # pyright: ignore[reportArgumentType]
    db.select(User).order_by("name")  # pyright: ignore[reportArgumentType]
