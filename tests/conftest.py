"""Shared fixtures. Tests run fully offline: no Postgres, no LLM API calls."""

from __future__ import annotations

import importlib
import os
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Must be set before agent/server modules are imported.
os.environ.setdefault("ANTHROPIC_API_KEY", "test-key-not-used")
os.environ.setdefault("SESSION_SECRET", "test-session-secret")
os.environ.setdefault("CHAT_USERNAME", "tester")
os.environ.setdefault("CHAT_PASSWORD", "s3cret")


class FakeCursor:
    def __init__(self, db: "FakeDB") -> None:
        self._db = db
        self._result = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self._db.queries.append((sql, params))
        self._result = self._db.results.pop(0)

    def fetchone(self):
        return self._result

    def fetchall(self):
        return self._result


class FakeConn:
    def __init__(self, db: "FakeDB") -> None:
        self._db = db

    def cursor(self):
        return FakeCursor(self._db)


class FakeDB:
    """Stands in for tools._db.get_db. Each execute() consumes the next queued result."""

    def __init__(self, results: list) -> None:
        self.results = list(results)
        self.queries: list[tuple[str, dict]] = []

    @contextmanager
    def __call__(self):
        yield FakeConn(self)


@pytest.fixture
def fake_db(monkeypatch):
    """Factory: fake_db("tools.otb_summary", [row, ...]) patches that module's get_db."""

    def _install(module_name: str, results: list) -> FakeDB:
        db = FakeDB(results)
        monkeypatch.setattr(importlib.import_module(module_name), "get_db", db)
        return db

    return _install
