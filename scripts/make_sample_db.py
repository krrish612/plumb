"""Build a small sample SQLite database and print its SHA-256.

Usage: python scripts/make_sample_db.py sample/sample.db
"""

import hashlib
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

SQL = """
CREATE TABLE authors (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    country TEXT DEFAULT 'unknown'
);
CREATE TABLE books (
    id INTEGER PRIMARY KEY,
    author_id INTEGER NOT NULL REFERENCES authors(id),
    title TEXT NOT NULL,
    price REAL,
    cover BLOB
);
CREATE TABLE loans (
    book_id INTEGER NOT NULL REFERENCES books,
    borrower TEXT NOT NULL,
    due TEXT,
    PRIMARY KEY (borrower, book_id)
) WITHOUT ROWID;
CREATE VIEW book_list AS
    SELECT b.title, a.name AS author
    FROM books b JOIN authors a ON a.id = b.author_id;
INSERT INTO authors VALUES
    (1, 'Jorge Luis Borges', 'Argentina'),
    (2, 'Stanisław Lem', 'Poland'),
    (3, '紫式部', 'Japan');
INSERT INTO books VALUES
    (1, 1, 'Ficciones', 12.5, X'00FF10'),
    (2, 2, 'Solaris', 9.99, NULL),
    (3, 2, 'Cyberiada', NULL, NULL),
    (4, 3, '源氏物語', 30.0, NULL);
"""


def build_sample_db(path: Path) -> str:
    """Write the sample database to a new file and return its SHA-256.

    Raises:
        FileExistsError: If the path already exists. Nothing is overwritten.
    """
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(SQL)
        data = conn.serialize()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as file:
        file.write(data)
    return hashlib.sha256(data).hexdigest()


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python scripts/make_sample_db.py <new-file.db>", file=sys.stderr)
        return 2
    try:
        print(build_sample_db(Path(sys.argv[1])))
    except FileExistsError:
        print("error: that file already exists; nothing was written", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
