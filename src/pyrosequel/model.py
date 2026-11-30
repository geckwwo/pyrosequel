"""Models: one class per table, one `Col[type]` annotation per column.

    class User(Model):
        id: Col[int] = primary_key()
        name: Col[str] = column(unique=True)
        bio: Col[str | None] = column(default=None)

On the class, `User.name` is a column for queries. On an object, `user.name` is a `str`.
"""

from __future__ import annotations

import inspect
import types
from collections.abc import Callable, Sequence
from datetime import date, datetime
from typing import Any, ClassVar, Literal, Self, Union, cast, dataclass_transform, get_args, get_origin, overload

from ._sql import Builder, literal, quote
from .expr import DECODERS, Expr, Param, identity

SQL_TYPES: dict[type, str] = {
    int: "INTEGER",
    bool: "INTEGER",
    float: "REAL",
    str: "TEXT",
    bytes: "BLOB",
    date: "TEXT",
    datetime: "TEXT",
}
"""The Python types a column can have, and how SQLite stores them."""

type Action = Literal["cascade", "restrict", "set null", "set default", "no action"]
"""What happens to a row when the row its foreign key points at is deleted or changes its key."""

ACTIONS: tuple[str, ...] = get_args(Action.__value__)


class _Missing:
    def __repr__(self) -> str:
        return "MISSING"


MISSING: Any = _Missing()


class ColumnSpec:
    """What `column()`, `primary_key()` and `foreign()` return, until the model turns it into a `Col`."""

    __slots__ = (
        "auto",
        "default",
        "default_factory",
        "index",
        "on_delete",
        "on_update",
        "primary_key",
        "references",
        "unique",
    )

    def __init__(
        self,
        *,
        primary_key: bool = False,
        auto: bool = False,
        unique: bool = False,
        index: bool = False,
        default: object = MISSING,
        default_factory: Callable[[], object] | None = None,
        references: Col[Any] | None = None,
        on_delete: Action | None = None,
        on_update: Action | None = None,
    ) -> None:
        if default is not MISSING and default_factory is not None:
            raise TypeError("a column takes a default or a default_factory, not both")
        for action in (on_delete, on_update):
            if action is not None and action not in ACTIONS:
                raise ValueError(f"{action!r} isn't a foreign key action: use {', '.join(map(repr, ACTIONS))}")
        self.primary_key, self.auto, self.unique, self.index = primary_key, auto, unique, index
        self.default, self.default_factory = default, default_factory
        self.references, self.on_delete, self.on_update = references, on_delete, on_update


def column(
    *,
    primary_key: bool = False,
    unique: bool = False,
    index: bool = False,
    default: Any = MISSING,
    default_factory: Callable[[], Any] | None = None,
) -> Any:
    """Options for a column. `default` and `default_factory` fill it in when an object is made without it;
    `default` also goes in the table, for rows inserted without pyrosequel. `primary_key=True` is for a key
    you set yourself; for one that SQLite numbers, use `primary_key()`."""
    return ColumnSpec(
        primary_key=primary_key, unique=unique, index=index, default=default, default_factory=default_factory
    )


def primary_key(*, init: Literal[False] = False) -> Any:
    """An integer primary key that SQLite assigns: `id: Col[int] = primary_key()`. It isn't a constructor
    argument; `Database.add()` sets it on the object."""
    return ColumnSpec(primary_key=True, auto=True)


def foreign(
    target: Col[Any],
    *,
    on_delete: Action | None = None,
    on_update: Action | None = None,
    unique: bool = False,
    index: bool = False,
    default: Any = MISSING,
    default_factory: Callable[[], Any] | None = None,
) -> Any:
    """A column that holds another table's key: `author: Col[int] = foreign(User.id, on_delete="cascade")`.
    Its type has to match the target's. SQLite doesn't index foreign keys by itself: pass `index=True` to
    look rows up by this column quickly."""
    return ColumnSpec(
        references=target,
        on_delete=on_delete,
        on_update=on_update,
        unique=unique,
        index=index,
        default=default,
        default_factory=default_factory,
    )


class Col[T](Expr[T]):
    """A column. On the model class it's an expression for queries (`User.name == "gecko"`); on an object it's
    the value (`user.name`)."""

    __slots__ = ("model", "name", "nullable", "py_type", "spec")

    def __init__(self, model: type[Model], name: str, py_type: type, nullable: bool, spec: ColumnSpec) -> None:
        self.model, self.name, self.py_type, self.nullable, self.spec = model, name, py_type, nullable, spec

    @overload
    def __get__(self, obj: None, owner: type[Any]) -> Self: ...
    @overload
    def __get__(self, obj: Model, owner: type[Any]) -> T: ...
    def __get__(self, obj: Model | None, owner: type[Any]) -> Self | T:
        if obj is None:
            return self
        try:
            return obj.__dict__[self.name]
        except KeyError:
            raise AttributeError(
                f"{type(obj).__name__}.{self.name} isn't set yet: SQLite assigns it when the object is added"
            ) from None

    def __set__(self, obj: Model, value: T) -> None:
        obj.__dict__[self.name] = value

    def check(self, value: object) -> None:
        """Refuse a value this column can't hold before it reaches SQLite: a type checker lets a datetime
        through where a date is expected, and nothing checks untyped code."""
        if value is None:
            if not self.nullable:
                raise TypeError(f"{self!r} can't be None")
        elif not _accepts(self.py_type, value):
            raise TypeError(f"{self!r} holds {self.py_type.__name__} values, not {type(value).__name__}")

    def assigned(self, value: object) -> Expr[Any]:
        """`value` as this column's new value, checked."""
        if isinstance(value, Expr):
            return cast(Expr[Any], value)
        self.check(value)
        return Param(value)

    def coerce(self, value: object) -> Expr[Any]:
        if isinstance(value, Expr):
            return cast(Expr[Any], value)
        if value is not None and not _accepts(self.py_type, value):
            raise TypeError(f"{self!r} holds {self.py_type.__name__} values, not {type(value).__name__}")
        return Param(value)

    @property
    def decoder(self) -> Callable[[Any], T]:
        return DECODERS.get(self.py_type, identity)

    def source(self) -> type[Model]:
        return self.model

    def compile(self, b: Builder) -> str:
        return f"{quote(self.model.__table__)}.{quote(self.name)}"

    def __repr__(self) -> str:
        return f"{self.model.__name__}.{self.name}"


def _column_type(annotation: object, where: str) -> tuple[type, bool]:
    """The Python type of a `Col[...]` annotation, and whether it allows None."""
    if get_origin(annotation) is not Col:
        raise TypeError(f"{where}: annotate columns as Col[type], such as Col[str] or Col[int | None]")
    (inner,) = get_args(annotation)
    nullable = False
    if get_origin(inner) in (Union, types.UnionType):
        options = [option for option in get_args(inner) if option is not types.NoneType]
        if len(options) != 1 or len(options) == len(get_args(inner)):
            raise TypeError(f"{where}: a column has one type, optionally with None, such as Col[int | None]")
        inner, nullable = options[0], True
    if isinstance(inner, ColumnSpec | Col):
        raise TypeError(
            f"{where}: the column's name hides the type in its annotation; "
            "import the type under another name, as in `import datetime as dt` and `Col[dt.date]`"
        )
    if not isinstance(inner, type) or inner not in SQL_TYPES:
        raise TypeError(f"{where}: Col[{getattr(inner, '__name__', inner)}] isn't supported: use {_type_names()}")
    return inner, nullable


def _type_names() -> str:
    names = [t.__name__ for t in SQL_TYPES]
    return ", ".join(names[:-1]) + " or " + names[-1]


def _accepts(py_type: type, value: object) -> bool:
    if py_type is float:
        return isinstance(value, int | float)
    if py_type is date:
        return isinstance(value, date) and not isinstance(value, datetime)
    return isinstance(value, py_type)


def _check(model: type[Model], name: str, py_type: type, nullable: bool, spec: ColumnSpec) -> None:
    where = f"{model.__name__}.{name}"
    if spec.auto and (py_type is not int or nullable):
        raise TypeError(
            f"{where}: primary_key() is for integer keys that SQLite assigns; "
            "use column(primary_key=True) for a key you set yourself"
        )
    if spec.primary_key and nullable:
        raise TypeError(f"{where}: a primary key can't be None")
    if spec.default is not MISSING and not (
        (spec.default is None and nullable) or (spec.default is not None and _accepts(py_type, spec.default))
    ):
        raise TypeError(
            f"{where}: the default {spec.default!r} doesn't fit Col[{py_type.__name__}{' | None' if nullable else ''}]"
        )
    target = spec.references
    if target is not None:
        if not isinstance(cast(object, target), Col):  # foreign() isn't checked when called untyped
            raise TypeError(f"{where}: foreign() takes a column of another model, such as User.id")
        if target.py_type is not py_type:
            raise TypeError(f"{where} is Col[{py_type.__name__}], but {target!r} is Col[{target.py_type.__name__}]")
        if not (target.spec.primary_key or target.spec.unique):
            raise TypeError(f"{where}: {target!r} has to be a primary key or unique to be pointed at")
        for clause, action in (("on_delete", spec.on_delete), ("on_update", spec.on_update)):
            if action == "set null" and not nullable:
                raise TypeError(f'{where}: {clause}="set null" needs a column that can be None')
            if action == "set default" and spec.default is MISSING:
                raise TypeError(f'{where}: {clause}="set default" needs column(default=...)')


@dataclass_transform(kw_only_default=True, field_specifiers=(column, primary_key, foreign))
class Model:
    """A table. Subclass it, and annotate each column with `Col[type]`:

        class Post(Model, table="posts"):
            id: Col[int] = primary_key()
            author: Col[int] = foreign(User.id, on_delete="cascade")
            title: Col[str]
            published: Col[datetime | None] = column(default=None)

    The table is named after the class unless `table=` says otherwise. Tables are created `STRICT`, so SQLite
    refuses values of the wrong type; pass `strict=False` for a table that has to accept them, or for SQLite
    older than 3.37. Objects are made with keyword arguments, `Post(author=1, title="Hi")`, and compare equal
    when their values are.
    """

    __table__: ClassVar[str]
    __columns__: ClassVar[tuple[Col[Any], ...]] = ()
    __primary_key__: ClassVar[Col[Any] | None] = None
    __strict__: ClassVar[bool] = True

    def __init_subclass__(cls, *, table: str | None = None, strict: bool = True, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for base in cls.__mro__[1:]:
            if base is not Model and issubclass(base, Model):
                raise TypeError(f"{cls.__name__} can't subclass {base.__name__}: a model is one table")
        cls.__table__ = table or cls.__name__
        cls.__strict__ = strict
        columns: list[Col[Any]] = []
        for name, annotation in _annotations(cls).items():
            if annotation is ClassVar or get_origin(annotation) is ClassVar:
                continue
            py_type, nullable = _column_type(annotation, f"{cls.__name__}.{name}")
            spec = cls.__dict__.get(name, MISSING)
            if spec is MISSING:
                spec = ColumnSpec()
            elif not isinstance(spec, ColumnSpec):
                raise TypeError(f"{cls.__name__}.{name}: write defaults as column(default={spec!r})")
            _check(cls, name, py_type, nullable, spec)
            col = Col[Any](cls, name, py_type, nullable, spec)
            setattr(cls, name, col)
            columns.append(col)
        for name, value in cls.__dict__.items():
            if isinstance(value, ColumnSpec):
                raise TypeError(f"{cls.__name__}.{name} has column options but no Col[type] annotation")
        if not columns:
            raise TypeError(f"{cls.__name__} has no columns: annotate them as Col[type]")
        keys = [col for col in columns if col.spec.primary_key]
        if len(keys) > 1:
            raise TypeError(f"{cls.__name__} has more than one primary key: {', '.join(map(repr, keys))}")
        cls.__columns__ = tuple(columns)
        # Assigned on the class, not through Col.__set__, which pyright assumes for a Col-typed attribute.
        cls.__primary_key__ = keys[0] if keys else None  # pyright: ignore[reportAttributeAccessIssue]

    def __init__(self, **values: Any) -> None:
        cls = type(self)
        missing: list[str] = []
        for col in cls.__columns__:
            if col.name in values and not col.spec.auto:
                self.__dict__[col.name] = values.pop(col.name)
            elif col.spec.default is not MISSING:
                self.__dict__[col.name] = col.spec.default
            elif col.spec.default_factory is not None:
                self.__dict__[col.name] = col.spec.default_factory()
            elif not col.spec.auto:
                missing.append(col.name)
        if values:
            raise TypeError(f"{cls.__name__}() got an unexpected keyword argument {next(iter(values))!r}")
        if missing:
            raise TypeError(f"{cls.__name__}() is missing {', '.join(map(repr, missing))}")

    def __repr__(self) -> str:
        values = [f"{col.name}={self.__dict__[col.name]!r}" for col in self.__columns__ if col.name in self.__dict__]
        return f"{type(self).__name__}({', '.join(values)})"

    def __eq__(self, other: object) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        return all(
            self.__dict__.get(col.name, MISSING) == other.__dict__.get(col.name, MISSING) for col in self.__columns__
        )


def _annotations(cls: type[Model]) -> dict[str, Any]:
    """The class's own annotations, evaluated. With `from __future__ import annotations` they're strings,
    which can name things local to the function that defines the class, so those are tried too."""
    try:
        return inspect.get_annotations(cls, eval_str=True)
    except NameError:
        frame = inspect.currentframe()
        try:
            # This function, Model.__init_subclass__, then the code with the class statement.
            caller = frame.f_back.f_back if frame and frame.f_back else None
            names = dict(caller.f_locals) if caller else {}
        finally:
            del frame
        return inspect.get_annotations(cls, eval_str=True, locals={**names, **vars(cls)})


def from_row[M: Model](model: type[M], row: Sequence[Any]) -> M:
    """An object made from a row with the model's columns in order, without calling `__init__`."""
    obj = model.__new__(model)
    for col, value in zip(model.__columns__, row, strict=True):
        obj.__dict__[col.name] = col.decoder(value)
    return obj


def key_of(obj: Model) -> tuple[Col[Any], Any]:
    """The object's primary key column and value."""
    model = type(obj)
    key = model.__primary_key__
    if key is None:
        raise TypeError(f"{model.__name__} has no primary key, so its rows can't be told apart")
    if key.name not in obj.__dict__:
        raise ValueError(f"{model.__name__}.{key.name} isn't set: add the object first")
    return key, obj.__dict__[key.name]


def create_table_sql(model: type[Model], exist_ok: bool) -> list[str]:
    """`CREATE TABLE`, and `CREATE INDEX` for indexed columns."""
    definitions: list[str] = []
    for col in model.__columns__:
        spec = col.spec
        parts = [quote(col.name), SQL_TYPES[col.py_type]]
        if spec.primary_key:
            parts.append("PRIMARY KEY")
        if not col.nullable and not spec.auto:  # an INTEGER PRIMARY KEY is never NULL anyway
            parts.append("NOT NULL")
        if spec.unique:
            parts.append("UNIQUE")
        if spec.default is not MISSING:
            parts.append(f"DEFAULT {literal(spec.default)}")
        if spec.references is not None:
            target = spec.references
            parts.append(f"REFERENCES {quote(target.model.__table__)} ({quote(target.name)})")
            if spec.on_delete:
                parts.append(f"ON DELETE {spec.on_delete.upper()}")
            if spec.on_update:
                parts.append(f"ON UPDATE {spec.on_update.upper()}")
        definitions.append(" ".join(parts))
    if_not_exists = "IF NOT EXISTS " if exist_ok else ""
    table = quote(model.__table__)
    strict = " STRICT" if model.__strict__ else ""
    statements = [f"CREATE TABLE {if_not_exists}{table} ({', '.join(definitions)}){strict}"]
    for col in model.__columns__:
        if col.spec.index:
            index = quote(f"{model.__table__}_{col.name}_index")
            statements.append(f"CREATE INDEX {if_not_exists}{index} ON {table} ({quote(col.name)})")
    return statements
