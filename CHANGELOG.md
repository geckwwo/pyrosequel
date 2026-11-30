# Changelog

## 0.2.0

A rewrite. Models are typed classes, queries are values you await, and pyright (strict) checks the library and what it promises callers. No dependencies: `aiosqlite` is replaced by the standard `sqlite3` module on a thread of its own. Needs Python 3.12. Nothing from 0.1 carries over unchanged; the list below is a map.

### Models

- Columns are annotations: `name: Col[str]`, `bio: Col[str | None] = column(default=None)`. `IntegerField`, `TextField`, `NotNull`, `Default`, `PrimaryKey`, `ForeignKeyField`, `Cascade` and `Everything` are gone.
- Columns are NOT NULL unless their type includes `None`. 0.1 columns were nullable unless marked `NotNull()`.
- New column types: `float`, `bytes`, `bool`, `date` and `datetime`. Datetimes with a time zone are stored in UTC.
- Values are checked against their columns when they're written or compared, so a wrong type raises a `TypeError` before reaching SQLite.
- `primary_key()` is an integer key that SQLite numbers; `db.add()` sets it on the object. `column(primary_key=True)` is a key you set yourself.
- `foreign(User.id, on_delete="cascade")` replaces `ForeignKeyField(User.id, Cascade())`. Its type has to match the target's, and the target has to be a primary key or unique.
- `column(unique=True)`, `column(index=True)` and `default_factory=` are new.
- Models aren't registered with a database: `db.register_model()` and `register_models()` are gone, and a model works with any database. Tables are named after the class, or `class User(Model, table="users")`.
- Tables are created `STRICT`, so SQLite refuses values of the wrong type. `strict=False` turns that off.
- Objects are made with keyword arguments, type-checked like a dataclass's: `User(name="gecko")`. Rows come back as objects instead of tuples.

### Queries

- `db.select(User)`, `db.update(User)` and `db.delete(User)` replace `User.select()`, `User.update()` and the missing delete. `.cast()` is gone: await the query.
- `db.select(User.name, User.score)` gives typed tuples, and one column gives plain values.
- `first()`, `one()`, `count()` and `exists()` are new; `cast_one()` is gone.
- Each method returns a new query instead of changing it, and clauses can be added in any order.
- `where()` can be called more than once, and conditions combine with `&`, `|`, `~`, `all_of()` and `any_of()`.
- `order_by(User.score.desc())` replaces `order_by(column, "desc")`, `order_by_desc()` and `order_by_asc()`. Nulls can go first or last.
- `paginate(size, page)` is `page(number, size)`, and pages count from 1.
- New: `group_by()`, `having()`, `distinct()`, `left_join()` as well as `join()` (was `inner_join()`), `in_()` with a list or a query, `between()`, `like()`, `startswith()`, `endswith()` and `contains()`.
- `pyrosequel.fn` replaces `sqlfn`: `count`, `sum`, `avg`, `min`, `max`, `lower`, `upper`, `length`, `coalesce` and `raw`.
- `insert().select()`, `union()` and `returning()` are gone. `db.execute()` and `db.fetch()` run any SQL.
- `db.add()`, `add_all()`, `get()`, `save()` and `remove()` work with single objects.

### Database

- `async with connect("app.db") as db:` replaces `await SQLiteDatabase.connect(...)`.
- Transactions: `async with db.transaction():`, which can nest. Other tasks' statements wait for an open one; tasks started inside it take turns in it, and it waits for their nested transactions. It begins with `BEGIN IMMEDIATE`, and a cancellation can't leave it half begun or half ended.
- `db.create_tables(*models)` and `db.drop_tables(*models)` replace `Model.create_table()` and `drop_table()`, and skip tables that exist (or don't) unless told otherwise.

### Fixed

These bugs in 0.1 are gone with the code that had them:

- Writes were never committed, so inserts and updates to a database file were lost when it closed.
- `pip install pyrosequel` didn't install `aiosqlite`, which was listed as a build requirement, so `import pyrosequel` failed.
- Expressions weren't parenthesized: `(score + 1) * 2` ran as `score + 1 * 2`.
- `column == None` compared with `= NULL`, which matches nothing.
- AND and OR existed but nothing could build them, and `where()` could only be called once.
- Clauses were written in the order they were called, so `.limit(1).where(...)` was a syntax error.
- Two `set()` calls on an update wrote `SET a = ? SET b = ?`.
- `Default(...)` always failed, because `CREATE TABLE` doesn't take parameters.
- `ForeignKeyField(User.id, NotNull())` took `NotNull()` as `on_delete`.
- `order_by()` pasted its direction into the SQL, so a direction from a request could inject SQL.
- `insert().select()` was a coroutine by mistake.
- Models couldn't be registered before connecting, and columns couldn't be put in sets.
- The package's links pointed to a repository that no longer existed.

## 0.1.2

The last release before the rewrite. Its source is the first commit of this repository.
