"""Tests for scripts/check_pii_inventory.py (Req 15.1, 15.2, 15.6; task 25.3).

Synthetic metadata and registries check that each kind of offender is named.
``test_real_repo_reports_known_gaps`` pins the gaps the checker finds in the
repository today; shrink ``KNOWN_REAL_GAPS`` as each one is fixed.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, LargeBinary, MetaData, String, Table

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "check_pii_inventory.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_pii_inventory", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cpi = _load_script()

GLOSSARY = ("email_addresses", "names")


def _entry(locations: list[str], recipients: list[str]) -> dict[str, Any]:
    return {
        "purpose": "p",
        "legal_basis": "contract",
        "locations": locations,
        "recipients": recipients,
        "encryption": "e",
        "roles": {"admin": "all"},
        "retention_key": "retention.k",
        "retention": "r",
    }


def _metadata() -> MetaData:
    md = MetaData()
    Table("accounts", md, Column("id", Integer, primary_key=True))
    Table(
        "people",
        md,
        Column("id", Integer, primary_key=True),
        Column("account_id", Integer, ForeignKey("accounts.id")),  # FK *_id: skipped
        Column("email_ct", LargeBinary, info={"pii": "email_addresses"}),
        Column("email_sent_at", DateTime),  # timestamp: skipped
        Column("password_hash", String, info={"pii": None}),  # reviewed, not PII
        Column("program_name", String),  # allowlisted below
        Column("description", String),  # "ip" only inside a word
    )
    return md


def _run(inventory: Any, md: MetaData, **overrides: Any) -> list[str]:
    kwargs: dict[str, Any] = {
        "categories": GLOSSARY,
        "egress_clients": [SimpleNamespace(id="smtp", categories=frozenset({"email_addresses"}))],
        "storage_locations": [SimpleNamespace(id="log_api", categories=frozenset({"email_addresses"}))],
        "retention_keys": {"retention.k"},
        "allowlist": {"people.program_name"},
    }
    kwargs.update(overrides)
    return cpi.check(inventory, md, **kwargs)


def _valid_inventory() -> dict[str, Any]:
    return {
        "categories": {
            "email_addresses": _entry(["people.email_ct", "log_api"], ["smtp"]),
            "names": _entry(["log_api"], []),
        }
    }


def test_complete_inventory_passes() -> None:
    assert _run(_valid_inventory(), _metadata()) == []


def test_each_offender_is_named(tmp_path: Path) -> None:
    inv = _valid_inventory()
    inv["categories"]["email_addresses"]["locations"] = []  # column and log_api unlisted, empty locations
    inv["categories"]["email_addresses"]["recipients"] = []  # smtp unlisted
    del inv["categories"]["names"]  # missing Glossary category
    inv["categories"]["extra"] = _entry(["x"], [])  # not a Glossary category
    inv["categories"]["email_addresses"]["purpose"] = "  "
    inv["categories"]["email_addresses"]["retention_key"] = None
    path = tmp_path / "pii_inventory.yaml"
    path.write_text(yaml.safe_dump(inv), encoding="utf-8")

    md = _metadata()
    Table(
        "visitors",
        md,
        Column("id", Integer, primary_key=True),
        Column("source_ip", String),  # heuristic hit, no marker
        Column("voice_consent", Boolean),  # heuristic hit, no marker
        Column("phone_ct", LargeBinary, info={"pii": "phones"}),  # unknown category
    )
    problems = _run(yaml.safe_load(path.read_text(encoding="utf-8")), md)
    text = "\n".join(problems)

    expected = [
        "category names: no inventory entry",
        "category extra: not a Glossary category",
        "category email_addresses: empty purpose",
        "category email_addresses: empty locations",
        "category email_addresses: empty retention_key",
        "column visitors.source_ip: name matches PII heuristic 'ip'",
        "column visitors.voice_consent: name matches PII heuristic 'voice'",
        "column visitors.phone_ct: info[\"pii\"] = 'phones' is not a Glossary category",
        "column people.email_ct (email_addresses): not listed under categories.email_addresses.locations",
        "egress client smtp (email_addresses): not listed under categories.email_addresses.recipients",
        "storage location log_api (email_addresses): not listed under categories.email_addresses.locations",
    ]
    missing = [e for e in expected if e not in text]
    assert not missing, (missing, problems)
    for skipped in ("people.account_id", "people.email_sent_at", "people.password_hash", "people.program_name"):
        assert skipped not in text
    assert "description" not in text


def test_unknown_retention_key_is_named() -> None:
    inv = _valid_inventory()
    inv["categories"]["names"]["retention_key"] = "retention.nope"
    assert _run(inv, _metadata()) == ["category names: unknown retention_key 'retention.nope'"]


SAFE_PARTS = ("course", "plan", "run", "total", "kind", "hash", "ct", "at")


@given(
    word=st.sampled_from(cpi.PII_NAME_HEURISTICS),
    prefix=st.lists(st.sampled_from(SAFE_PARTS), max_size=2),
    suffix=st.lists(st.sampled_from(SAFE_PARTS), max_size=2),
    plural=st.booleans(),
)
def test_heuristic_matches_whole_name_parts_only(
    word: str, prefix: list[str], suffix: list[str], plural: bool
) -> None:
    """**Validates: Requirements 15.2**"""
    name = "_".join([*prefix, word + ("s" if plural else ""), *suffix])
    assert cpi.heuristic_match(name) == word
    assert cpi.heuristic_match("_".join([*prefix, "x" + word, *suffix])) is None


# Real gaps in the repository today (by offender prefix). Fix the code or the
# inventory, then drop the entry here.
KNOWN_REAL_GAPS = {
    # Heuristic-matching columns without info={"pii": ...}.
    "column voice_profiles.name",
    "column voice_profiles.provider_voice_id",
    "column voice_profiles.consent",
    "column users.password_hash",
    "column users.mfa_secret_ct",
    "column auth_sessions.approx_location",
    "column refresh_tokens.token_hash",
    "column auth_tokens.token_hash",
    # retention_key: null (no configured Retention_Policy).
    "category payment_provider_ids",
    "category voice_embeddings",
    "category support_messages",
}


def test_real_repo_reports_known_gaps(capsys: pytest.CaptureFixture[str]) -> None:
    assert cpi.main(["--root", str(REPO_ROOT)]) == 1
    lines = [line[4:] for line in capsys.readouterr().out.splitlines() if line.startswith("  - ")]
    assert {line.split(":", 1)[0] for line in lines} == KNOWN_REAL_GAPS, lines


def test_missing_inventory_file_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cpi.main(["--root", str(tmp_path)]) == 1
    assert "cannot be read" in capsys.readouterr().out


def test_temp_copy_of_real_inventory_with_unlisted_column_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "docs" / "privacy" / "pii_inventory.yaml"
    target.parent.mkdir(parents=True)
    shutil.copy(REPO_ROOT / "docs" / "privacy" / "pii_inventory.yaml", target)
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    data["categories"]["ip_addresses"]["locations"].remove("cost_usage.scope_id")
    target.write_text(yaml.safe_dump(data), encoding="utf-8")

    assert cpi.main(["--root", str(tmp_path)]) == 1
    assert (
        "column cost_usage.scope_id (ip_addresses): not listed under categories.ip_addresses.locations"
        in capsys.readouterr().out
    )
