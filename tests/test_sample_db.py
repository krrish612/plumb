import hashlib
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "make_sample_db.py"


def run_builder(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(path)],
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_builder_prints_sha256_of_the_file_it_wrote(tmp_path: Path) -> None:
    path = tmp_path / "new folder" / "sample.db"
    result = run_builder(path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == hashlib.sha256(path.read_bytes()).hexdigest()


def test_builder_refuses_to_overwrite_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "sample.db"
    path.write_bytes(b"precious")
    result = run_builder(path)
    assert result.returncode == 1
    assert "already exists" in result.stderr
    assert path.read_bytes() == b"precious"


def test_builder_output_is_reproducible(tmp_path: Path) -> None:
    first = run_builder(tmp_path / "a.db")
    second = run_builder(tmp_path / "b.db")
    assert first.returncode == 0, first.stderr
    assert first.stdout == second.stdout


def test_sample_database_has_the_shapes_the_other_tests_need(sample_db: Path) -> None:
    with closing(sqlite3.connect(sample_db)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        names = conn.execute("SELECT type, name FROM sqlite_schema ORDER BY name").fetchall()
        assert names == [
            ("table", "authors"),
            ("view", "book_list"),
            ("table", "books"),
            ("table", "loans"),
        ]
        assert conn.execute("SELECT name FROM authors ORDER BY id").fetchall() == [
            ("Jorge Luis Borges",),
            ("Stanisław Lem",),
            ("紫式部",),
        ]
        assert conn.execute("SELECT count(*) FROM loans").fetchone() == (0,)
        assert conn.execute("SELECT cover FROM books WHERE id = 1").fetchone() == (b"\x00\xff\x10",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
