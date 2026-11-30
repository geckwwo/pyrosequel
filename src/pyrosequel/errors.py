import sqlite3


class NotFound(LookupError):
    """No row matched: from `Select.one()`, `Database.save()` and `Database.remove()`."""


class MultipleFound(LookupError):
    """`Select.one()` matched more than one row."""


IntegrityError = sqlite3.IntegrityError
"""SQLite refused a row: a duplicate unique value, a missing foreign key, or a value of the wrong type."""
