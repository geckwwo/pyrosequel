"""Typed SQL expressions.

Columns are expressions, and operators on them build bigger ones: `(User.score + 1) * 2`,
`User.name == "gecko"`, `(User.score > 3) & User.active`. Every operation is parenthesized when
it's compiled, so SQL evaluates it in the order Python reads it, and every value is a parameter.

`Expr` is covariant: an `Expr[int]` can stand where an `Expr[int | None]` or an `Expr[float]` is
expected, so non-null and nullable columns, and ints and floats, mix as they do in SQL.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Literal, cast, overload

from ._sql import Builder, Node, Value

if TYPE_CHECKING:
    from .model import Model
    from .query import Select

type Decoder = Callable[[Any], Any]
type Nulls = Literal["first", "last"]


def identity(value: Any) -> Any:
    return value


def _or_none(convert: Decoder) -> Decoder:
    def decode(value: Any) -> Any:
        return None if value is None else convert(value)

    return decode


DECODERS: dict[type, Decoder] = {
    bool: _or_none(bool),
    date: _or_none(date.fromisoformat),
    datetime: _or_none(datetime.fromisoformat),
}
"""How to read back the types that SQLite doesn't have."""

TO_BOOL = DECODERS[bool]


def wrap(value: object) -> Expr[Any]:
    """An expression as it is, or a value as a parameter."""
    return cast(Expr[Any], value) if isinstance(value, Expr) else Param(value)


class Expr[T](Node):
    """A SQL expression whose value is a `T`: a column, a value, or an operation on them.

    Comparisons give conditions (`Expr[bool]`), which combine with `&`, `|` and `~`. Python's `and`,
    `or` and `not` can't be overloaded, so they raise instead of quietly doing the wrong thing.
    """

    __slots__ = ()

    @property
    def decoder(self) -> Callable[[Any], T]:
        """Turns what SQLite returns into a `T`."""
        return identity

    def source(self) -> type[Model] | None:
        """The table this expression reads, if any. A query with no table selects from it."""
        return None

    def coerce(self, value: object) -> Expr[Any]:
        """`value` as an operand next to this expression. Columns check its type."""
        return wrap(value)

    def __hash__(self) -> int:
        return id(self)

    def __bool__(self) -> bool:
        raise TypeError(
            "a SQL expression has no truth value: combine conditions with &, | and ~ (in parentheses), "
            "not with and, or and not"
        )

    # Comparisons. `== None` and `!= None` are `IS NULL` and `IS NOT NULL`.

    def __eq__[S](self: Expr[S], other: S | Expr[S | None] | None) -> Expr[bool]:  # pyright: ignore[reportIncompatibleMethodOverride]
        if other is None:
            return Postfix(self, "IS NULL")
        return Binary(self, "=", self.coerce(other), TO_BOOL)

    def __ne__[S](self: Expr[S], other: S | Expr[S | None] | None) -> Expr[bool]:  # pyright: ignore[reportIncompatibleMethodOverride]
        if other is None:
            return Postfix(self, "IS NOT NULL")
        return Binary(self, "!=", self.coerce(other), TO_BOOL)

    def __lt__[S](self: Expr[S], other: S | Expr[S | None]) -> Expr[bool]:
        return Binary(self, "<", self.coerce(other), TO_BOOL)

    def __le__[S](self: Expr[S], other: S | Expr[S | None]) -> Expr[bool]:
        return Binary(self, "<=", self.coerce(other), TO_BOOL)

    def __gt__[S](self: Expr[S], other: S | Expr[S | None]) -> Expr[bool]:
        return Binary(self, ">", self.coerce(other), TO_BOOL)

    def __ge__[S](self: Expr[S], other: S | Expr[S | None]) -> Expr[bool]:
        return Binary(self, ">=", self.coerce(other), TO_BOOL)

    def is_null(self) -> Expr[bool]:
        return Postfix(self, "IS NULL")

    def is_not_null(self) -> Expr[bool]:
        return Postfix(self, "IS NOT NULL")

    def in_[S](self: Expr[S], values: Iterable[S] | Select[S] | Select[S | None]) -> Expr[bool]:
        """`IN`, with a collection of values or a query that selects one column."""
        return In(self, values, negate=False)

    def not_in[S](self: Expr[S], values: Iterable[S] | Select[S] | Select[S | None]) -> Expr[bool]:
        return In(self, values, negate=True)

    def between[S](self: Expr[S], low: S | Expr[S | None], high: S | Expr[S | None]) -> Expr[bool]:
        """`low <= self <= high`."""
        return Between(self, self.coerce(low), self.coerce(high))

    # Text

    def like(self: Expr[str | None], pattern: str) -> Expr[bool]:
        """SQL's `LIKE`: `%` matches any text and `_` one character. SQLite ignores case for ASCII letters."""
        return Binary(self, "LIKE", Param(pattern), TO_BOOL)

    def contains(self: Expr[str | None], text: str) -> Expr[bool]:
        """Like Python's `text in value`: no wildcards, and case matters."""
        return Binary(Func("instr", (self, Param(text))), ">", Param(0), TO_BOOL)

    def startswith(self: Expr[str | None], prefix: str) -> Expr[bool]:
        """Like `str.startswith`: no wildcards, and case matters."""
        return Binary(Func("substr", (self, Param(1), Param(len(prefix)))), "=", Param(prefix), TO_BOOL)

    def endswith(self: Expr[str | None], suffix: str) -> Expr[bool]:
        """Like `str.endswith`: no wildcards, and case matters."""
        if not suffix:
            return Postfix(self, "IS NOT NULL")
        return Binary(Func("substr", (self, Param(-len(suffix)))), "=", Param(suffix), TO_BOOL)

    # Arithmetic. `/` follows SQL: an integer divided by an integer is rounded towards zero. Overload 2
    # overlaps overload 3 only for an `Expr[int]`, which overload 1 takes first.

    @overload
    def __add__(self: Expr[int], other: int | Expr[int]) -> Expr[int]: ...
    @overload
    def __add__(  # pyright: ignore[reportOverlappingOverload]
        self: Expr[int | None], other: int | Expr[int | None] | None
    ) -> Expr[int | None]: ...
    @overload
    def __add__(self: Expr[float], other: float | Expr[float]) -> Expr[float]: ...
    @overload
    def __add__(self: Expr[float | None], other: float | Expr[float | None] | None) -> Expr[float | None]: ...
    def __add__(self, other: object) -> Expr[Any]:
        return Binary(self, "+", wrap(other), identity)

    @overload
    def __radd__(self: Expr[int], other: int) -> Expr[int]: ...
    @overload
    def __radd__(self: Expr[int | None], other: int) -> Expr[int | None]: ...  # pyright: ignore[reportOverlappingOverload]
    @overload
    def __radd__(self: Expr[float], other: float) -> Expr[float]: ...
    @overload
    def __radd__(self: Expr[float | None], other: float) -> Expr[float | None]: ...
    def __radd__(self, other: object) -> Expr[Any]:
        return Binary(Param(other), "+", self, identity)

    @overload
    def __sub__(self: Expr[int], other: int | Expr[int]) -> Expr[int]: ...
    @overload
    def __sub__(  # pyright: ignore[reportOverlappingOverload]
        self: Expr[int | None], other: int | Expr[int | None] | None
    ) -> Expr[int | None]: ...
    @overload
    def __sub__(self: Expr[float], other: float | Expr[float]) -> Expr[float]: ...
    @overload
    def __sub__(self: Expr[float | None], other: float | Expr[float | None] | None) -> Expr[float | None]: ...
    def __sub__(self, other: object) -> Expr[Any]:
        return Binary(self, "-", wrap(other), identity)

    @overload
    def __rsub__(self: Expr[int], other: int) -> Expr[int]: ...
    @overload
    def __rsub__(self: Expr[int | None], other: int) -> Expr[int | None]: ...  # pyright: ignore[reportOverlappingOverload]
    @overload
    def __rsub__(self: Expr[float], other: float) -> Expr[float]: ...
    @overload
    def __rsub__(self: Expr[float | None], other: float) -> Expr[float | None]: ...
    def __rsub__(self, other: object) -> Expr[Any]:
        return Binary(Param(other), "-", self, identity)

    @overload
    def __mul__(self: Expr[int], other: int | Expr[int]) -> Expr[int]: ...
    @overload
    def __mul__(  # pyright: ignore[reportOverlappingOverload]
        self: Expr[int | None], other: int | Expr[int | None] | None
    ) -> Expr[int | None]: ...
    @overload
    def __mul__(self: Expr[float], other: float | Expr[float]) -> Expr[float]: ...
    @overload
    def __mul__(self: Expr[float | None], other: float | Expr[float | None] | None) -> Expr[float | None]: ...
    def __mul__(self, other: object) -> Expr[Any]:
        return Binary(self, "*", wrap(other), identity)

    @overload
    def __rmul__(self: Expr[int], other: int) -> Expr[int]: ...
    @overload
    def __rmul__(self: Expr[int | None], other: int) -> Expr[int | None]: ...  # pyright: ignore[reportOverlappingOverload]
    @overload
    def __rmul__(self: Expr[float], other: float) -> Expr[float]: ...
    @overload
    def __rmul__(self: Expr[float | None], other: float) -> Expr[float | None]: ...
    def __rmul__(self, other: object) -> Expr[Any]:
        return Binary(Param(other), "*", self, identity)

    @overload
    def __truediv__(self: Expr[int], other: int | Expr[int]) -> Expr[int]: ...
    @overload
    def __truediv__(  # pyright: ignore[reportOverlappingOverload]
        self: Expr[int | None], other: int | Expr[int | None] | None
    ) -> Expr[int | None]: ...
    @overload
    def __truediv__(self: Expr[float], other: float | Expr[float]) -> Expr[float]: ...
    @overload
    def __truediv__(self: Expr[float | None], other: float | Expr[float | None] | None) -> Expr[float | None]: ...
    def __truediv__(self, other: object) -> Expr[Any]:
        return Binary(self, "/", wrap(other), identity)

    @overload
    def __rtruediv__(self: Expr[int], other: int) -> Expr[int]: ...
    @overload
    def __rtruediv__(self: Expr[int | None], other: int) -> Expr[int | None]: ...  # pyright: ignore[reportOverlappingOverload]
    @overload
    def __rtruediv__(self: Expr[float], other: float) -> Expr[float]: ...
    @overload
    def __rtruediv__(self: Expr[float | None], other: float) -> Expr[float | None]: ...
    def __rtruediv__(self, other: object) -> Expr[Any]:
        return Binary(Param(other), "/", self, identity)

    @overload
    def __mod__(self: Expr[int], other: int | Expr[int]) -> Expr[int]: ...
    @overload
    def __mod__(self: Expr[int | None], other: int | Expr[int | None] | None) -> Expr[int | None]: ...
    def __mod__(self, other: object) -> Expr[Any]:
        return Binary(self, "%", wrap(other), identity)

    @overload
    def __neg__(self: Expr[int]) -> Expr[int]: ...
    @overload
    def __neg__(self: Expr[int | None]) -> Expr[int | None]: ...  # pyright: ignore[reportOverlappingOverload]
    @overload
    def __neg__(self: Expr[float]) -> Expr[float]: ...
    @overload
    def __neg__(self: Expr[float | None]) -> Expr[float | None]: ...
    def __neg__(self) -> Expr[Any]:
        return Prefix("-", self, identity)

    # Logic

    def __and__(self: Expr[bool], other: Expr[bool]) -> Expr[bool]:
        return Binary(self, "AND", other, TO_BOOL)

    def __or__(self: Expr[bool], other: Expr[bool]) -> Expr[bool]:
        return Binary(self, "OR", other, TO_BOOL)

    def __invert__(self: Expr[bool]) -> Expr[bool]:
        return Prefix("NOT ", self, TO_BOOL)

    # Ordering

    def asc(self, nulls: Nulls | None = None) -> Ordering:
        return Ordering(self, descending=False, nulls=nulls)

    def desc(self, nulls: Nulls | None = None) -> Ordering:
        return Ordering(self, descending=True, nulls=nulls)


class Param[T](Expr[T]):
    """A value, sent as a `?` parameter."""

    __slots__ = ("value",)

    def __init__(self, value: T) -> None:
        self.value = value

    def compile(self, b: Builder) -> str:
        return b.param(self.value)

    def __repr__(self) -> str:
        return f"Param({self.value!r})"


class Binary[T](Expr[T]):
    __slots__ = ("_decoder", "left", "op", "right")

    def __init__(self, left: Expr[Any], op: str, right: Expr[Any], decoder: Callable[[Any], T]) -> None:
        self.left, self.op, self.right, self._decoder = left, op, right, decoder

    @property
    def decoder(self) -> Callable[[Any], T]:
        return self._decoder

    def source(self) -> type[Model] | None:
        return self.left.source() or self.right.source()

    def compile(self, b: Builder) -> str:
        return f"({self.left.compile(b)} {self.op} {self.right.compile(b)})"


class Prefix[T](Expr[T]):
    __slots__ = ("_decoder", "op", "operand")

    def __init__(self, op: str, operand: Expr[Any], decoder: Callable[[Any], T]) -> None:
        self.op, self.operand, self._decoder = op, operand, decoder

    @property
    def decoder(self) -> Callable[[Any], T]:
        return self._decoder

    def source(self) -> type[Model] | None:
        return self.operand.source()

    def compile(self, b: Builder) -> str:
        return f"({self.op}{self.operand.compile(b)})"


class Postfix(Expr[bool]):
    __slots__ = ("op", "operand")

    def __init__(self, operand: Expr[Any], op: str) -> None:
        self.operand, self.op = operand, op

    @property
    def decoder(self) -> Callable[[Any], bool]:
        return TO_BOOL

    def source(self) -> type[Model] | None:
        return self.operand.source()

    def compile(self, b: Builder) -> str:
        return f"({self.operand.compile(b)} {self.op})"


class Between(Expr[bool]):
    __slots__ = ("high", "low", "operand")

    def __init__(self, operand: Expr[Any], low: Expr[Any], high: Expr[Any]) -> None:
        self.operand, self.low, self.high = operand, low, high

    @property
    def decoder(self) -> Callable[[Any], bool]:
        return TO_BOOL

    def source(self) -> type[Model] | None:
        return self.operand.source()

    def compile(self, b: Builder) -> str:
        return f"({self.operand.compile(b)} BETWEEN {self.low.compile(b)} AND {self.high.compile(b)})"


class In(Expr[bool]):
    __slots__ = ("negate", "operand", "values")

    def __init__(self, operand: Expr[Any], values: Iterable[Any] | Node, negate: bool) -> None:
        if isinstance(values, str | bytes):
            raise TypeError("in_() takes a collection of values or a query, not a single string")
        self.operand, self.negate = operand, negate
        self.values: Node | tuple[Expr[Any], ...] = (
            values if isinstance(values, Node) else tuple(operand.coerce(value) for value in values)
        )

    @property
    def decoder(self) -> Callable[[Any], bool]:
        return TO_BOOL

    def source(self) -> type[Model] | None:
        return self.operand.source()

    def compile(self, b: Builder) -> str:
        operand = self.operand.compile(b)
        if isinstance(self.values, Node):
            values = self.values.compile(b)
        else:
            values = ", ".join(value.compile(b) for value in self.values)
        return f"({operand} {'NOT IN' if self.negate else 'IN'} ({values}))"


class Func[T](Expr[T]):
    """A call to an SQL function. See `pyrosequel.fn`."""

    __slots__ = ("_decoder", "args", "distinct", "name")

    def __init__(
        self, name: str, args: tuple[Expr[Any], ...], decoder: Callable[[Any], T] = identity, distinct: bool = False
    ) -> None:
        self.name, self.args, self._decoder, self.distinct = name, args, decoder, distinct

    @property
    def decoder(self) -> Callable[[Any], T]:
        return self._decoder

    def source(self) -> type[Model] | None:
        return next((source for arg in self.args if (source := arg.source()) is not None), None)

    def compile(self, b: Builder) -> str:
        args = ", ".join(arg.compile(b) for arg in self.args) if self.args else "*"
        return f"{self.name}({'DISTINCT ' if self.distinct else ''}{args})"


class Raw(Expr[Any]):
    """SQL text with `?` placeholders. See `pyrosequel.fn.raw`."""

    __slots__ = ("params", "text")

    def __init__(self, text: str, params: tuple[Value, ...]) -> None:
        self.text, self.params = text, params

    def compile(self, b: Builder) -> str:
        for param in self.params:
            b.param(param)
        return f"({self.text})"


class Ordering(Node):
    """An `ORDER BY` key: `User.score.desc()`, or `User.name.asc(nulls="last")`."""

    __slots__ = ("descending", "expr", "nulls")

    def __init__(self, expr: Expr[Any], descending: bool, nulls: Nulls | None) -> None:
        if nulls not in (None, "first", "last"):
            raise ValueError(f"nulls goes 'first' or 'last', not {nulls!r}")
        self.expr, self.descending, self.nulls = expr, descending, nulls

    def compile(self, b: Builder) -> str:
        nulls = f" NULLS {self.nulls.upper()}" if self.nulls else ""
        return f"{self.expr.compile(b)} {'DESC' if self.descending else 'ASC'}{nulls}"


def all_of(*conditions: Expr[bool]) -> Expr[bool]:
    """Every condition holds: `a & b & c`. True when there are none, like `all()`."""
    if not conditions:
        return Raw("1", ())
    result = conditions[0]
    for condition in conditions[1:]:
        result = result & condition
    return result


def any_of(*conditions: Expr[bool]) -> Expr[bool]:
    """At least one condition holds: `a | b | c`. False when there are none, like `any()`."""
    if not conditions:
        return Raw("0", ())
    result = conditions[0]
    for condition in conditions[1:]:
        result = result | condition
    return result
