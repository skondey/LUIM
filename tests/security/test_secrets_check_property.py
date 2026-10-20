"""Property test for the production secret check (Req 16.5).

Every secret field gets a random state (missing, empty, placeholder, short,
valid) and the config routes to a random billing / LLM / voice provider. The
expected outcome is computed here from the requirement, independently of
``required_secrets``, so the routing rules are checked too.

Secret bodies use an alphabet that never occurs in the check's messages, so
"the output contains none of the supplied values" is a meaningful assertion.
"""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import quote

from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import SecretStr

from ddi_ai.config.schema import DEV_DEFAULT_DB_PASSWORD, SECRET_KEY_PLACEHOLDER_PREFIX
from ddi_ai.security.secrets_check import (
    DATABASE_PASSWORD_SETTING,
    check_production_secrets,
    format_problems,
)

# Symbols and Greek letters: none of these appear in setting names or reason texts.
ALPHABET = "!#$%&*+?@^~αβγδλμπσω"
WHITESPACE = " \t"
MIN_LEN = 32
DB = "db_password"  # pseudo-field: the password embedded in DATABASE_URL

# field -> (setting name, Platform-generated)
GENERATED = {
    "jwt_secret": "JWT_SECRET",
    "secret_key": "SECRET_KEY",
    DB: DATABASE_PASSWORD_SETTING,
    "ddi_data_kek": "DDI_DATA_KEK",
    "ddi_index_key": "DDI_INDEX_KEY",
    "ddi_signing_key": "DDI_SIGNING_KEY",
}
STRIPE = {"stripe_secret_key": "STRIPE_SECRET_KEY", "stripe_webhook_secret": "STRIPE_WEBHOOK_SECRET"}
LLM = {
    "anthropic": ("anthropic_api_key", "ANTHROPIC_API_KEY"),
    "openai": ("openai_api_key", "OPENAI_API_KEY"),
    "azure": ("azure_api_key", "AZURE_API_KEY"),
}
VOICE = {
    "elevenlabs": ("elevenlabs_api_key", "ELEVENLABS_API_KEY"),
    "cartesia": ("cartesia_api_key", "CARTESIA_API_KEY"),
    "xtts": None,  # self-hosted: no key
    "piper": None,
}
ALL_FIELDS = (
    list(GENERATED)
    + list(STRIPE)
    + [field for field, _ in LLM.values()]
    + [entry[0] for entry in VOICE.values() if entry is not None]
)
STATES = ("missing", "empty", "placeholder", "short", "valid")


def _pad(draw, body: str) -> str:
    return draw(st.text(WHITESPACE, max_size=2)) + body + draw(st.text(WHITESPACE, max_size=2))


def _draw_value(draw, state: str, pool: frozenset[str]) -> str | None:
    if state == "missing":
        return None
    if state == "empty":
        return draw(st.text(WHITESPACE, max_size=4))
    if state == "placeholder":
        prefix = draw(st.sampled_from([SECRET_KEY_PLACEHOLDER_PREFIX, SECRET_KEY_PLACEHOLDER_PREFIX.upper()]))
        options = [
            st.just(DEV_DEFAULT_DB_PASSWORD),
            st.text(ALPHABET, min_size=1, max_size=48).map(lambda body: prefix + body),
        ]
        if pool:
            options.append(st.sampled_from(sorted(pool)))
        return _pad(draw, draw(st.one_of(options)))
    not_placeholder = lambda v: v not in pool  # noqa: E731
    if state == "short":
        return _pad(draw, draw(st.text(ALPHABET, min_size=1, max_size=MIN_LEN - 1).filter(not_placeholder)))
    return _pad(draw, draw(st.text(ALPHABET, min_size=MIN_LEN, max_size=64).filter(not_placeholder)))


@st.composite
def scenarios(draw):
    # Placeholder values parsed from example files; some are long enough to pass the length rule.
    pool = draw(st.frozensets(st.text(ALPHABET, min_size=1, max_size=48), max_size=5))
    billing = draw(st.sampled_from(["stripe", "fake"]))
    llm = draw(st.sampled_from(sorted(LLM)))
    voice = draw(st.sampled_from(sorted(VOICE)))
    assignment = {}
    for field in ALL_FIELDS:
        state = draw(st.sampled_from(STATES))
        assignment[field] = (state, _draw_value(draw, state, pool))
    return pool, billing, llm, voice, assignment


def _build_config(billing: str, llm: str, voice: str, assignment: dict) -> SimpleNamespace:
    secrets = SimpleNamespace(
        **{
            field: (None if value is None else SecretStr(value))
            for field, (_, value) in assignment.items()
            if field != DB
        }
    )
    db_value = assignment[DB][1]
    url = (
        "postgresql://ddi_ai@db:5432/ddi_ai"
        if db_value is None
        else f"postgresql://ddi_ai:{quote(db_value, safe='')}@db:5432/ddi_ai"
    )
    return SimpleNamespace(
        profile="prod",
        secrets=secrets,
        database=SimpleNamespace(url=url),
        llm=SimpleNamespace(default_provider=llm, router={}),
        voice=SimpleNamespace(engine=voice, stock_voice=SimpleNamespace(enabled=False)),
        rag=SimpleNamespace(enabled=False),
        billing=SimpleNamespace(provider=billing),
    )


def _required(billing: str, llm: str, voice: str) -> dict[str, tuple[str, bool]]:
    """field -> (setting, generated) for the secrets Req 16.4 requires in this config."""
    required = {field: (setting, True) for field, setting in GENERATED.items()}
    if billing == "stripe":
        required.update({field: (setting, False) for field, setting in STRIPE.items()})
    llm_field, llm_setting = LLM[llm]
    required[llm_field] = (llm_setting, False)
    if VOICE[voice] is not None:
        voice_field, voice_setting = VOICE[voice]
        required[voice_field] = (voice_setting, False)
    return required


def _expected_reason(state: str, generated: bool) -> str | None:
    if state == "short":
        return "too_short" if generated else None  # length rule applies to generated secrets only
    return None if state == "valid" else state


# Feature: paid-access-security-and-assistant, Property 58: Production secret check
@settings(max_examples=100, deadline=None)
@given(scenarios())
def test_production_secret_check_property(scenario):
    """**Validates: Requirements 16.5**"""
    pool, billing, llm, voice, assignment = scenario
    config = _build_config(billing, llm, voice, assignment)

    expected = set()
    for field, (setting, generated) in _required(billing, llm, voice).items():
        reason = _expected_reason(assignment[field][0], generated)
        if reason is not None:
            expected.add((setting, reason))

    problems = check_production_secrets(config, placeholders=pool)
    reported = [(p.setting, p.reason) for p in problems]

    # Passes iff every required secret is valid; each failing secret reported once with its reason.
    assert (problems == []) == (not expected)
    assert len(reported) == len(set(reported))
    assert set(reported) == expected

    # Output names each failing setting and contains none of the supplied values.
    output = "\n".join([format_problems(problems), *(str(p) for p in problems), *(repr(p) for p in problems)])
    for setting, _ in expected:
        assert setting in output
    for _, value in assignment.values():
        if value is not None and value.strip():
            assert value.strip() not in output
