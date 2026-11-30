# PyroSequel

Typed async models and queries for SQLite. A model is a class with a `Col[type]` per column, a query is a chain of method calls you `await`, and a type checker knows what every row holds. No dependencies: it runs the standard `sqlite3` module on a thread of its own.

```sh
pip install pyrosequel
```

Needs Python 3.12 or newer.

## Example

```py
import asyncio
from datetime import datetime

from pyrosequel import Col, Model, column, connect, foreign, primary_key


class User(Model):
    id: Col[int] = primary_key()
    name: Col[str] = column(unique=True)
    score: Col[int] = column(default=0)


class Post(Model):
    id: Col[int] = primary_key()
    author: Col[int] = foreign(User.id, on_delete="cascade")
    title: Col[str]
    published: Col[datetime | None] = column(default=None)


async def main() -> None:
    async with connect("blog.db") as db:
        await db.create_tables(User, Post)

        gecko = await db.add(User(name="gecko"))  # gecko.id is set
        await db.add(Post(author=gecko.id, title="Hello", published=datetime.now()))

        top = await db.select(User).where(User.score >= 0).order_by(User.score.desc()).limit(10)
        titles = await db.select(Post.title, User.name).join(User, Post.author == User.id)
        print(top, titles)  # list[User], list[tuple[str, str]]


asyncio.run(main())
```

## Models

Each column is an annotation, `Col[type]`, with one of `int`, `float`, `str`, `bytes`, `bool`, `date` or `datetime`. Add `| None` for a column that can be NULL. Bools are stored as 0 and 1, and dates and datetimes as ISO 8601 text; they come back as the type you declared. Datetimes with a time zone are stored in UTC, so that they sort in time order; don't mix them with naive ones in one column. Comparisons compare the text, so rows written outside pyrosequel need the same format: SQLite's own `datetime('now')` puts a space where Python puts a `T`.

| Declaration | Column |
| --- | --- |
| `id: Col[int] = primary_key()` | a key SQLite numbers; `db.add()` sets it on the object |
| `name: Col[str]` | required: `User(name=...)` |
| `bio: Col[str \| None] = column(default=None)` | optional |
| `token: Col[str] = column(primary_key=True)` | a key you set yourself |
| `author: Col[int] = foreign(User.id, on_delete="cascade")` | a foreign key; SQLite enforces it |

`column()` also takes `unique=True`, `index=True` and `default_factory=`. The table is named after the class; `class User(Model, table="users")` names it yourself. Tables are `STRICT`, so SQLite refuses a value of the wrong type. That needs SQLite 3.37 (2021) or newer; pass `strict=False` for older ones.

Objects are made with keyword arguments, type-checked like a dataclass's, and compare equal when their values are. They aren't dataclasses, though: `dataclasses.replace()`, `asdict()` and `fields()` don't work on them. On the class, `User.name` is a column to build queries with; on an object, `user.name` is a `str`.

Values are checked against their columns when they're written or compared, so a `datetime` in a `Col[date]`, or `None` in a column that can't hold it, raises a `TypeError` before reaching SQLite.

## Queries

```py
users = await db.select(User).where(User.score > 3)  # list[User]
names = await db.select(User.name).order_by(User.name)  # list[str]
pairs = await db.select(User.name, User.score)  # list[tuple[str, int]]
gecko = await db.select(User).where(User.name == "gecko").one()  # User, or NotFound
```

A query does nothing until it's awaited, and each method returns a new query, so they can be kept and built on. Clauses can come in any order. A query selects from the table of its first column, or of its conditions: `db.select(fn.count()).where(User.score > 3)`.

- **Building:** `where(*conditions)`, `join(Model, on)`, `left_join(Model, on)`, `order_by(*keys)`, `group_by(*exprs)`, `having(*conditions)`, `limit(n)`, `offset(n)`, `page(number, size)` (counting from 1) and `distinct()`. Calling `where()` again adds conditions. Columns of a `left_join()`ed table are None in rows without a match, whatever their type says.
- **Running:** `await query` or `await query.all()` for a list, `first()` for a row or None, `one()` for exactly one row (`NotFound` or `MultipleFound` otherwise), `count()` and `exists()`.
- **Changing rows:** `await db.update(User).set(User.score, User.score + 1).where(...)` and `await db.delete(Session).where(...)`, each giving the number of rows changed. Without `where()`, every row changes.
- **One object at a time:** `db.add(obj)`, `db.add_all(objs)`, `db.get(User, key)`, `db.save(obj)` (writes its values back) and `db.remove(obj)`.

`query.sql()` shows the statement and its parameters without running it.

## Expressions

Columns combine with operators into typed expressions:

```py
(User.score + 1) * 2  # Expr[int], parenthesized as written
(User.score > 3) & ~User.banned  # conditions combine with &, | and ~
User.bio == None  # IS NULL
User.name.in_(["gecko", "zed"])  # or a query that selects one column
User.name.startswith("ge")  # also endswith, contains; case-sensitive, no wildcards
User.name.like("ge%")  # SQL's LIKE
User.score.between(1, 10)
User.score.desc(nulls="last")  # for order_by
```

Python's `and`, `or` and `not` can't be overloaded, so using them on an expression raises a `TypeError` instead of quietly picking one side. `&` binds tighter than `==`, so put each comparison in parentheses. `all_of(*conditions)` and `any_of(*conditions)` combine a list.

Values in queries are sent as parameters, never pasted into the SQL.

`pyrosequel.fn` has SQL functions: `count`, `sum`, `avg`, `min`, `max`, `lower`, `upper`, `length` and `coalesce`, typed like the rest. `fn.raw("julianday(?)", "now")` covers anything else.

```py
from pyrosequel import fn

per_author = await (
    db.select(User.name, fn.count(Post.id))
    .left_join(Post, Post.author == User.id)
    .group_by(User.id)
    .having(fn.count(Post.id) > 2)
)
```

## Transactions

Each statement commits as it runs. A transaction groups them:

```py
async with db.transaction():
    await db.update(Account).set(Account.balance, Account.balance - 10).where(Account.id == a)
    await db.update(Account).set(Account.balance, Account.balance + 10).where(Account.id == b)
```

It commits when the block ends and rolls back if the block raises. Transactions nest, and an inner one that raises rolls back only its own statements. While one is open, other tasks' statements wait for it. Tasks started inside it, as with `asyncio.gather()`, run their statements in it, one at a time, and it waits for their own nested transactions before it ends. Like any locks, that can deadlock tasks that wait for each other while inside transactions.

A transaction starts with `BEGIN IMMEDIATE`, so another connection to the same file waits for it (up to `connect(..., timeout=5.0)` seconds) instead of failing halfway. In an async generator, close the generator with `contextlib.aclosing()` if it yields inside a transaction; otherwise the transaction stays open until the event loop gets round to closing it.

## Plain SQL

`await db.execute(sql, params)` runs a statement and returns how many rows it changed; `await db.fetch(sql, params)` returns rows as tuples. Use `?` for parameters.

Statements are logged at debug level on the `pyrosequel` logger.

## Development

```sh
uv sync
uv run python -m unittest
uv run pyright
uv run ruff check
```

`tests/typing_check.py` isn't run: pyright checks it, and it fails if a type mistake it lists stops being an error.

## License

BSD 3-Clause. See [LICENSE](LICENSE).
