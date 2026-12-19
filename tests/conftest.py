import sqlite3
from pathlib import Path

import pytest

from iptv_manager.repository import Repository


@pytest.fixture
def repo(tmp_path: Path) -> Repository:
    database = Repository(tmp_path / "manager.db")
    database.init_schema()
    return database


@pytest.fixture
def connection(repo: Repository) -> sqlite3.Connection:
    with repo.connect() as db:
        yield db
