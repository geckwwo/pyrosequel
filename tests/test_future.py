"""Models in a module with `from __future__ import annotations`, where annotations are strings."""

from __future__ import annotations

import unittest

from pyrosequel import connect


class FutureAnnotationsTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_model_defined_in_a_function(self) -> None:
        from datetime import date as Day

        from pyrosequel import Col, Model, column, primary_key

        class Note(Model):
            id: Col[int] = primary_key()
            text: Col[str]
            due: Col[Day | None] = column(default=None)

        self.assertEqual(
            [(col.name, col.py_type) for col in Note.__columns__], [("id", int), ("text", str), ("due", Day)]
        )
        async with connect() as db:
            await db.create_tables(Note)
            note = await db.add(Note(text="hi", due=Day(2025, 1, 2)))
            self.assertEqual(await db.get(Note, note.id), note)
