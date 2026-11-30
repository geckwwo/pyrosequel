import unittest
from datetime import date
from typing import Any, ClassVar

from pyrosequel import Col, Model, column, foreign, primary_key
from pyrosequel.model import create_table_sql

from .support import Post, Session, User


class SchemaTest(unittest.TestCase):
    def test_create_table(self) -> None:
        self.assertEqual(
            create_table_sql(User, exist_ok=True),
            [
                'CREATE TABLE IF NOT EXISTS "users" ("id" INTEGER PRIMARY KEY, "name" TEXT NOT NULL UNIQUE, '
                '"score" INTEGER NOT NULL DEFAULT 0, "admin" INTEGER NOT NULL DEFAULT 0, "bio" TEXT DEFAULT NULL, '
                '"born" TEXT DEFAULT NULL) STRICT'
            ],
        )

    def test_foreign_keys_and_indexes(self) -> None:
        self.assertEqual(
            create_table_sql(Post, exist_ok=False),
            [
                'CREATE TABLE "posts" ("id" INTEGER PRIMARY KEY, '
                '"author" INTEGER NOT NULL REFERENCES "users" ("id") ON DELETE CASCADE, "title" TEXT NOT NULL, '
                '"published" TEXT DEFAULT NULL, "rating" REAL NOT NULL DEFAULT 0.0, "data" BLOB DEFAULT NULL) STRICT',
                'CREATE INDEX "posts_author_index" ON "posts" ("author")',
            ],
        )

    def test_names_and_defaults_are_quoted(self) -> None:
        class Odd(Model, table='we"ird', strict=False):
            order: Col[str] = column(default="it's")
            blob: Col[bytes] = column(default=b"\x00\xff")

        self.assertEqual(
            create_table_sql(Odd, exist_ok=False)[0],
            'CREATE TABLE "we""ird" ("order" TEXT NOT NULL DEFAULT \'it\'\'s\', '
            "\"blob\" BLOB NOT NULL DEFAULT X'00ff')",
        )

    def test_class_attributes(self) -> None:
        self.assertEqual(User.__table__, "users")
        self.assertEqual(Session.__table__, "Session")
        self.assertIs(User.__primary_key__, User.id)
        self.assertEqual([col.name for col in User.__columns__], ["id", "name", "score", "admin", "bio", "born"])
        self.assertEqual((User.bio.py_type, User.bio.nullable), (str, True))
        self.assertEqual(repr(User.name), "User.name")


class ObjectTest(unittest.TestCase):
    def test_defaults(self) -> None:
        user = User(name="gecko")
        self.assertEqual((user.name, user.score, user.admin, user.bio), ("gecko", 0, False, None))
        self.assertEqual(Session(token="t", user=1).last_seen, 1000)

    def test_unset_key(self) -> None:
        user = User(name="gecko")
        with self.assertRaisesRegex(AttributeError, "isn't set yet"):
            _ = user.id
        self.assertEqual(repr(user), "User(name='gecko', score=0, admin=False, bio=None, born=None)")

    def test_arguments_are_checked(self) -> None:
        with self.assertRaisesRegex(TypeError, r"missing 'title'"):
            Post(author=1)  # pyright: ignore[reportCallIssue]
        with self.assertRaisesRegex(TypeError, "unexpected keyword argument 'nick'"):
            User(name="a", nick="b")  # pyright: ignore[reportCallIssue]
        with self.assertRaisesRegex(TypeError, "unexpected keyword argument 'id'"):
            User(name="a", id=3)  # pyright: ignore[reportCallIssue]

    def test_equality(self) -> None:
        self.assertEqual(User(name="a", born=date(2000, 1, 1)), User(name="a", born=date(2000, 1, 1)))
        self.assertNotEqual(User(name="a"), User(name="b"))
        self.assertNotEqual(User(name="a"), "a")
        with self.assertRaises(TypeError):
            hash(User(name="a"))

    def test_columns_are_hashable_and_have_no_truth_value(self) -> None:
        self.assertEqual(len({User.name, User.name, User.score}), 2)
        with self.assertRaisesRegex(TypeError, "no truth value"):
            bool(User.name == "gecko")
        with self.assertRaisesRegex(TypeError, "no truth value"):
            _ = (User.score > 1) and (User.score < 3)


class DefinitionErrorTest(unittest.TestCase):
    def assertRefused(self, message: str, body: dict[str, Any], **kwargs: Any) -> None:
        with self.assertRaisesRegex(TypeError, message):
            type("Bad", (Model,), {**body, "__module__": __name__}, **kwargs)

    def test_annotations(self) -> None:
        self.assertRefused("annotate columns as Col", {"__annotations__": {"name": str}})
        self.assertRefused(r"Col\[list\] isn't supported", {"__annotations__": {"tags": Col[list]}})  # pyright: ignore[reportMissingTypeArgument]
        self.assertRefused("one type, optionally with None", {"__annotations__": {"x": Col[int | str]}})
        self.assertRefused("has no columns", {})

    def test_keys(self) -> None:
        self.assertRefused(
            r"use column\(primary_key=True\)", {"__annotations__": {"id": Col[str]}, "id": primary_key()}
        )
        self.assertRefused(
            "can't be None", {"__annotations__": {"id": Col[str | None]}, "id": column(primary_key=True)}
        )
        self.assertRefused(
            "more than one primary key",
            {"__annotations__": {"a": Col[int], "b": Col[str]}, "a": primary_key(), "b": column(primary_key=True)},
        )

    def test_defaults(self) -> None:
        self.assertRefused("write defaults as column", {"__annotations__": {"n": Col[int]}, "n": 0})
        self.assertRefused(
            r"default '0' doesn't fit Col\[int\]", {"__annotations__": {"n": Col[int]}, "n": column(default="0")}
        )
        self.assertRefused(
            r"default None doesn't fit Col\[int\]", {"__annotations__": {"n": Col[int]}, "n": column(default=None)}
        )
        self.assertRefused(r"doesn't fit Col\[date\]", {"__annotations__": {"d": Col[date]}, "d": column(default=0)})
        with self.assertRaisesRegex(TypeError, "not both"):
            column(default=1, default_factory=lambda: 1)

    def test_foreign_keys(self) -> None:
        self.assertRefused(
            r"is Col\[str\], but User.id is Col\[int\]", {"__annotations__": {"u": Col[str]}, "u": foreign(User.id)}
        )
        self.assertRefused("primary key or unique", {"__annotations__": {"u": Col[int]}, "u": foreign(User.score)})
        self.assertRefused("takes a column", {"__annotations__": {"u": Col[int]}, "u": foreign("User.id")})  # pyright: ignore[reportArgumentType]

    def test_tables_dont_inherit(self) -> None:
        with self.assertRaisesRegex(TypeError, "can't subclass User"):

            class Admin(User):  # pyright: ignore[reportUnusedClass]
                level: Col[int]

    def test_class_variables_are_skipped(self) -> None:
        class Note(Model):
            kind: ClassVar[str] = "note"
            text: Col[str]

        self.assertEqual([col.name for col in Note.__columns__], ["text"])
        self.assertEqual(Note.kind, "note")


class ReviewedDefinitionTest(unittest.TestCase):
    def test_a_name_that_hides_its_type(self) -> None:
        with self.assertRaisesRegex(TypeError, "hides the type in its annotation"):

            class Event(Model):  # pyright: ignore[reportUnusedClass]
                date: Col[date] = column(unique=True)  # pyright: ignore[reportGeneralTypeIssues, reportInvalidTypeForm]

    def test_options_without_an_annotation(self) -> None:
        with self.assertRaisesRegex(TypeError, r"Bad.body has column options but no Col\[type\] annotation"):
            type("Bad", (Model,), {"__annotations__": {"title": Col[str]}, "body": column(default="x")})

    def test_foreign_key_actions(self) -> None:
        def refuse(message: str, annotation: object, spec: object) -> None:
            with self.assertRaisesRegex(TypeError, message):
                type("Bad", (Model,), {"__annotations__": {"u": annotation}, "u": spec})

        refuse('"set null" needs a column that can be None', Col[int], foreign(User.id, on_delete="set null"))
        refuse(r'"set default" needs column\(default=...\)', Col[int], foreign(User.id, on_update="set default"))
        with self.assertRaisesRegex(ValueError, "isn't a foreign key action"):
            foreign(User.id, on_delete="drop table users")  # pyright: ignore[reportArgumentType]

    def test_orderings_check_nulls(self) -> None:
        with self.assertRaisesRegex(ValueError, "nulls goes 'first' or 'last'"):
            User.name.asc(nulls="last, (select 1)")  # pyright: ignore[reportArgumentType]
