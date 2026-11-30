"""Typed async models and queries for SQLite. No dependencies.

class User(Model):
    id: Col[int] = primary_key()
    name: Col[str] = column(unique=True)
    score: Col[int] = column(default=0)

async with connect("app.db") as db:
    await db.create_tables(User)
    gecko = await db.add(User(name="gecko"))
    top = await db.select(User).where(User.score > 3).order_by(User.score.desc())
"""

from . import fn
from ._meta import VERSION as __version__
from ._sql import Value
from .database import Database, connect
from .errors import IntegrityError, MultipleFound, NotFound
from .expr import Expr, Ordering, all_of, any_of
from .model import Col, Model, column, foreign, primary_key
from .query import Delete, Select, Update

__all__ = [
    "Col",
    "Database",
    "Delete",
    "Expr",
    "IntegrityError",
    "Model",
    "MultipleFound",
    "NotFound",
    "Ordering",
    "Select",
    "Update",
    "Value",
    "__version__",
    "all_of",
    "any_of",
    "column",
    "connect",
    "fn",
    "foreign",
    "primary_key",
]
