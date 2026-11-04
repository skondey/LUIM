"""``load_envelope(..., kek=...)``: the config KEK (which includes ``.env``) is used when
``DDI_DATA_KEK`` is absent from ``os.environ``. No database: a fake sessionmaker
returns the stored ``encryption_keys`` rows.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import SecretStr

pytest.importorskip("sqlalchemy", reason="SQLAlchemy (requirements.txt) is required")

from ddi_ai.security.crypto import Envelope, KeyUnavailableError, aad  # noqa: E402
from ddi_ai.workers.auth_mail import load_envelope  # noqa: E402

KEK = "ab" * 32  # 64 hex chars, like `openssl rand -hex 32`


class _Result:
    def __init__(self, rows: list[tuple[str, bytes]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[str, bytes]]:
        return self._rows


class _Session:
    def __init__(self, rows: list[tuple[str, bytes]]) -> None:
        self._rows = rows

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, _statement: Any) -> _Result:
        return _Result(self._rows)


def _sessionmaker(rows: list[tuple[str, bytes]]) -> Any:
    return lambda: _Session(rows)


@pytest.mark.parametrize("kek", [KEK, SecretStr(KEK)], ids=["str", "SecretStr"])
async def test_load_envelope_uses_given_kek_without_env(monkeypatch, kek):
    monkeypatch.delenv("DDI_DATA_KEK", raising=False)
    source = Envelope(KEK)
    wrapped = source.create_data_key("email")
    ciphertext = source.encrypt("email", "a@example.com", aad("users", "email_ct", 1))

    envelope = await load_envelope(_sessionmaker([("email", wrapped)]), kek=kek)

    assert envelope.has_data_key("email")
    assert envelope.decrypt_text("email", ciphertext, aad("users", "email_ct", 1)) == "a@example.com"


async def test_load_envelope_without_kek_still_reads_environ(monkeypatch):
    monkeypatch.delenv("DDI_DATA_KEK", raising=False)
    with pytest.raises(KeyUnavailableError):
        await load_envelope(_sessionmaker([]))
