"""Web layer tests: auth gate, login flow, and health endpoint."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from server.app import app
from server.auth import check_credentials, create_session, verify_session


@pytest.fixture
def client():
    return TestClient(app, follow_redirects=False)


def test_chat_requires_login(client):
    resp = client.get("/chat")
    assert resp.status_code == 303 and resp.headers["location"] == "/login"


def test_stream_api_rejects_anonymous(client):
    resp = client.post("/api/chat/stream", json={"message": "hi", "thread_id": "t"})
    assert resp.status_code == 401


def test_login_with_wrong_password_is_rejected(client):
    resp = client.post("/login", data={"username": "tester", "password": "nope"})
    assert resp.status_code == 200 and "Invalid username or password" in resp.text
    assert "session" not in resp.cookies


def test_login_sets_signed_session_cookie(client):
    resp = client.post("/login", data={"username": "tester", "password": "s3cret"})
    assert resp.status_code == 303
    assert verify_session(resp.cookies["session"]) == "tester"


def test_tampered_session_is_rejected():
    token = create_session("tester")
    assert verify_session(token[:-2] + "xx") is None
    assert verify_session(None) is None


def test_check_credentials_requires_both_fields():
    assert check_credentials("tester", "s3cret")
    assert not check_credentials("tester", "")
    assert not check_credentials("admin", "s3cret")


def test_health_reports_load_fingerprint(client):
    body = client.get("/health").json()
    assert len(body["db_fingerprint"]) == 64
    assert body["dataset_revision"]
