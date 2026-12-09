from __future__ import annotations

from pydantic import SecretStr

from backend.config import Settings
from backend.utils.helpers import clamp, incident_code, short_id
from backend.utils.logger import redact


def test_database_url_uses_test_db_and_driver() -> None:
    s = Settings(postgres_password=SecretStr("pw"), postgres_db="main", postgres_test_db="t")
    assert s.database_url() == "postgresql+asyncpg://aiops:pw@localhost:5432/main"
    assert s.database_url(test=True).endswith("/t")
    assert s.psycopg_conninfo().startswith("postgresql://aiops:pw@")


def test_default_secret_key_is_flagged() -> None:
    assert Settings(secret_key=SecretStr("change-me")).secret_key_is_default
    assert not Settings(secret_key=SecretStr("x" * 40)).secret_key_is_default


def test_upload_limit_in_bytes() -> None:
    assert Settings(max_upload_mb=10).max_upload_bytes == 10 * 1024 * 1024


def test_redact_masks_credentials() -> None:
    line = (
        "calling api with Authorization: Bearer abc.def.ghi api_key=sk-1234567890abcdefXYZ "
        "postgresql+asyncpg://aiops:hunter2@localhost/aiops password=topsecret"
    )
    masked = redact(line)
    for secret in ("abc.def.ghi", "sk-1234567890abcdefXYZ", "hunter2", "topsecret"):
        assert secret not in masked


def test_helpers() -> None:
    assert incident_code(2026, 42) == "INC-2026-0042"
    assert short_id("ev_log").startswith("ev_log_")
    assert clamp(1.7) == 1.0 and clamp(-0.2) == 0.0
