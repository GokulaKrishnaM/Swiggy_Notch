import pytest
from app import config as C


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch):
    """Tests make many calls from one client; the rate-limit test sets its own limit."""
    monkeypatch.setattr(C, "RATE_LIMIT_PER_MIN", 0)
    from app.main import reset_rate_limiter
    reset_rate_limiter()
