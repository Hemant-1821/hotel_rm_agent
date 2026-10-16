"""Session management and login checks — signed cookie, no database needed."""

from __future__ import annotations

import hmac
import os

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

_MAX_AGE = 86400  # 24 h


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} must be set (see .env.example)")
    return value


_s = URLSafeTimedSerializer(_require_env("SESSION_SECRET"))


def check_credentials(username: str, password: str) -> bool:
    """Constant-time comparison against CHAT_USERNAME / CHAT_PASSWORD."""
    expected_user = _require_env("CHAT_USERNAME")
    expected_pass = _require_env("CHAT_PASSWORD")
    user_ok = hmac.compare_digest(username.encode(), expected_user.encode())
    pass_ok = hmac.compare_digest(password.encode(), expected_pass.encode())
    return user_ok and pass_ok


def create_session(username: str) -> str:
    return _s.dumps({"u": username})


def verify_session(token: str | None) -> str | None:
    if not token:
        return None
    try:
        data = _s.loads(token, max_age=_MAX_AGE)
        return data.get("u")
    except (BadSignature, SignatureExpired):
        return None
