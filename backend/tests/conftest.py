import os

import pytest

from app.core.security import reset_login_rate_limits

os.environ.setdefault("JWT_SECRET", "test-only-strong-jwt-secret-value-123456")


@pytest.fixture(autouse=True)
def _reset_rate_limiter() -> None:
    reset_login_rate_limits()
