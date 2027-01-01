import hashlib
from pathlib import Path

import pytest

from plumb.source import SqliteSource


@pytest.fixture
def sample_db(tmp_path: Path) -> Path:
    """A fresh sample database in a folder whose name needs URI escaping."""
    from make_sample_db import build_sample_db

    path = tmp_path / "db (x) #1 é" / "sample.db"
    build_sample_db(path)
    return path


@pytest.fixture
def source(sample_db: Path) -> SqliteSource:
    return SqliteSource(sample_db, hashlib.sha256(sample_db.read_bytes()).hexdigest())
