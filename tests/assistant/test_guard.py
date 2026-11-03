"""Unit tests for the Assistant guard (task 14.6).

Requirements 25.2, 25.3, 25.4, 25.7, 25.8, 25.11, 26.3, 26.4, 26.5.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from ddi_ai.access.model import ANONYMOUS, Entitlement, Scope, Subject
from ddi_ai.assistant.context import AccountSummary
from ddi_ai.assistant.guard import (
    DONT_KNOW_MESSAGE,
    MESSAGE_EMPTY,
    MESSAGE_TOO_LONG,
    PRICING_ACTION_ID,
    SUPPORT_ACTION_ID,
    AssistantGuard,
    build_allowlist,
    check_message,
    check_plan_facts,
    filter_response,
    scan_sensitive,
)
from ddi_ai.assistant.kb import KBEntry, KnowledgeBase, plan_entries
from ddi_ai.assistant.response import AssistantAction, AssistantResponse, SourceRef
from ddi_ai.billing.plans import Plan
from ddi_ai.config.schema import AssistantSection, AssistantSupport

NOW = datetime(2025, 1, 1, tzinfo=UTC)

PRO = Plan(
    id="pro-monthly", type="subscription", name="Pro", price=Decimal("49.00"), price_text="49.00",
    currency="USD", period_months=1, credits=500,
)
PACK = Plan(
    id="credits-100", type="credit_pack", name="Credit pack", price=Decimal("10"), price_text="10",
    currency="EUR", credits=100,
)
KB = KnowledgeBase(
    (
        KBEntry(id="getting-started", title="Getting started", body="How to start.", source="file"),
        *plan_entries([PRO, PACK]),
    )
)

LEARNER = Subject(user_id="u1", role="student", email_verified=True)
BUILDER_LEARNER = Subject(
    user_id="u2", role="student", email_verified=True,
    entitlements=frozenset({Entitlement(Scope.program_builder())}),
)
AUTHOR = Subject(user_id="u3", role="lecturer", email_verified=True)
LEARNER_ACCOUNT = AccountSummary(role="student", credit_balance=250)


def act(*ids: str) -> tuple[AssistantAction, ...]:
    return tuple(AssistantAction(i, f"Go {n}") for n, i in enumerate(ids))


def src(*ids: str) -> tuple[SourceRef, ...]:
    return tuple(SourceRef(i) for i in ids)


def run(resp: AssistantResponse, subject: Subject = LEARNER, **kw):
    kw.setdefault("now", NOW)
    return filter_response(resp, subject, kb=KB, **kw)


def ids(result) -> list[str]:
    return [a.id for a in result.response.actions]


def reasons(result) -> list[str]:
    return [r.reason for r in result.removals]


# ================================================================ pre-check


class TestCheckMessage:
    def test_accepts_trimmed_text(self):
        check = check_message("  hello \n", 100)
        assert check.ok and check.text == "hello" and check.length == 5
        assert check.counts_toward_limits
        assert check.error_body() is None

    @pytest.mark.parametrize("message", ["", "   ", "\n\t "])
    def test_empty_is_rejected_and_not_counted(self, message):
        check = check_message(message, 100)
        assert not check.ok and check.reason == MESSAGE_EMPTY
        assert not check.counts_toward_limits
        assert check.text == ""
        assert check.error_body()["error"] == MESSAGE_EMPTY

    def test_length_bounds_after_trimming(self):
        assert check_message(" " + "a" * 100 + " ", 100).ok
        over = check_message("a" * 101, 100)
        assert not over.ok and over.reason == MESSAGE_TOO_LONG
        assert not over.counts_toward_limits
        body = over.error_body()
        assert body["max_chars"] == 100 and "100" in body["message"]
        assert check_message("x", 100).ok  # 1 character is enough

    def test_bad_arguments(self):
        with pytest.raises(TypeError):
            check_message(None, 100)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            check_message("hi", 0)


# ================================================================== actions


class TestActions:
    def test_unknown_action_removed_without_content_and_support_offered(self):
        resp = AssistantResponse("Here you go.", actions=(AssistantAction("leak_admin_dump", "Dump"), *act("open_pricing")))
        result = run(resp)
        assert ids(result) == [PRICING_ACTION_ID, SUPPORT_ACTION_ID]
        removal = result.removals[0]
        assert (removal.item, removal.reason, removal.position, removal.ref) == ("action", "not_allowlisted", 0, None)
        assert "leak_admin_dump" not in json.dumps(result.log_fields())
        assert result.offer_support_handoff

    def test_clean_reply_is_unchanged(self):
        resp = AssistantResponse("Open the pricing page.", actions=act("open_pricing"), sources=src("getting-started"))
        result = run(resp)
        assert result.response == resp
        assert not result.changed and not result.offer_support_handoff

    def test_program_builder_without_entitlement_becomes_pricing(self):
        result = run(AssistantResponse("Start a program.", actions=act("start_new_program")))
        assert ids(result)[0] == PRICING_ACTION_ID
        assert ("payment_required", "start_new_program") in [(r.reason, r.ref) for r in result.removals]

    def test_program_builder_kept_with_entitlement_or_author_role(self):
        resp = AssistantResponse("Start a program.", actions=act("start_new_program"))
        assert ids(run(resp, BUILDER_LEARNER)) == ["start_new_program"]
        assert ids(run(resp, AUTHOR)) == ["start_new_program"]

    def test_voice_studio_needs_author_role(self):
        resp = AssistantResponse("Open the studio.", actions=act("open_voice_studio"))
        learner = run(resp, LEARNER)
        assert "open_voice_studio" not in ids(learner)
        assert "denied:forbidden" in reasons(learner)
        assert ids(run(resp, AUTHOR)) == ["open_voice_studio"]

    def test_unverified_user_gets_no_signed_in_actions(self):
        unverified = Subject(user_id="u4", role="student", email_verified=False)
        result = run(AssistantResponse("Your courses.", actions=act("open_my_courses")), unverified)
        assert "open_my_courses" not in ids(result)
        assert "denied:email_verification_required" in reasons(result)

    def test_anonymous_keeps_public_and_support_only(self):
        resp = AssistantResponse(
            "Options.", actions=act("open_my_courses", "open_pricing", "contact_support"), account_facts=("credit_balance",)
        )
        result = run(resp, ANONYMOUS)
        assert ids(result) == [PRICING_ACTION_ID, SUPPORT_ACTION_ID]
        assert "anonymous_not_public" in reasons(result)
        assert result.response.account_facts == ()

    def test_session_without_role_is_anonymous(self):
        orphan = Subject(user_id="u5", role=None, email_verified=True)
        result = run(AssistantResponse("x", actions=act("open_catalogue")), orphan)
        assert "anonymous_not_public" in reasons(result)

    def test_duplicates_and_max_actions(self):
        resp = AssistantResponse(
            "Many.", actions=act("open_pricing", "open_pricing", "open_catalogue", "open_my_courses", "open_privacy_settings")
        )
        result = run(resp, max_actions=3)
        assert ids(result) == ["open_pricing", "open_catalogue", "open_my_courses"]
        assert reasons(result).count("duplicate") == 1
        assert [r.ref for r in result.removals if r.reason == "over_max_actions"] == ["open_privacy_settings"]
        assert len(result.response.actions) <= 3

    def test_sensitive_label_removed(self):
        resp = AssistantResponse("Help.", actions=(AssistantAction("open_pricing", "Mail bob@example.com"),))
        result = run(resp)
        assert PRICING_ACTION_ID not in ids(result)
        assert "sensitive_label" in reasons(result)
        assert "bob@example.com" not in json.dumps(result.log_fields())

    def test_allowlist_from_config_subset(self):
        allowlist = build_allowlist(["open_pricing", "open_catalogue"])
        result = run(AssistantResponse("x", actions=act("contact_support", "open_catalogue")), allowlist=allowlist)
        assert ids(result) == ["open_catalogue"]  # no support action to add
        assert result.offer_support_handoff
        with pytest.raises(ValueError):
            build_allowlist(["open_pricing", "delete_account"])


# ================================================================== sources


class TestSources:
    def test_unknown_and_duplicate_sources_removed(self):
        resp = AssistantResponse("See the guide.", sources=src("getting-started", "secret:admin-notes", "getting-started"))
        result = run(resp)
        assert result.response.kb_ids == ("getting-started",)
        assert [(r.reason, r.ref) for r in result.removals] == [("unknown_kb_id", None), ("duplicate", "getting-started")]
        assert "admin-notes" not in json.dumps(result.log_fields())
        assert SUPPORT_ACTION_ID in ids(result)


# =============================================================== plan facts


class TestPlanFacts:
    def test_exact_cited_values_pass(self):
        resp = AssistantResponse(
            "The Pro plan costs 49.00 USD every 1 month and includes 500 credits.", sources=src("plan:pro-monthly")
        )
        assert run(resp).response == resp
        pack = AssistantResponse("The pack gives 100 credits for €10.", sources=src("plan:credits-100"))
        assert run(pack).response == pack
        dollar = AssistantResponse("Pro is $49.00 a month.", sources=src("plan:pro-monthly"))
        assert run(dollar).response == dollar

    @pytest.mark.parametrize(
        ("message", "kind"),
        [
            ("Pro costs 39.00 USD a month.", "price"),
            ("Pro costs 49 USD a month.", "price"),  # not the configured text 49.00
            ("Pro costs 49.00 EUR a month.", "price"),
            ("Pro is billed in EUR.", "currency"),
            ("Pro includes 1000 credits.", "credits"),
            ("Pro is billed every 3 months.", "period"),
        ],
    )
    def test_mismatch_gives_dont_know(self, message, kind):
        resp = AssistantResponse(message, actions=act("open_pricing"), sources=src("plan:pro-monthly"))
        result = run(resp)
        out = result.response
        assert out.message == DONT_KNOW_MESSAGE and out.unknown
        assert out.sources == () and out.account_facts == ()
        assert SUPPORT_ACTION_ID in out.action_ids
        assert f"plan_fact_mismatch:{kind}" in reasons(result)
        assert result.offer_support_handoff

    def test_correct_value_without_citation_is_rejected(self):
        result = run(AssistantResponse("Pro costs 49.00 USD."))
        assert result.response.message == DONT_KNOW_MESSAGE

    def test_credit_amount_may_come_from_own_account(self):
        resp = AssistantResponse("You have 250 credits.", account_facts=("credit_balance",))
        assert run(resp, account=LEARNER_ACCOUNT).response == resp
        assert run(resp, ANONYMOUS, account=LEARNER_ACCOUNT).response.message == DONT_KNOW_MESSAGE

    def test_text_without_plan_facts_passes(self):
        assert check_plan_facts("Open the studio and record 3 clips. PHP and CAD courses work too.", []) is None
        assert check_plan_facts("CAD 3D modelling is supported.", []) is None


# ======================================================= sensitive content


class TestSensitive:
    SECRET = "seeded-test-secret-7f3a"

    def test_seeded_secret_replaced_and_never_logged(self):
        resp = AssistantResponse(f"The key is {self.SECRET}.", sources=src("getting-started"))
        result = run(resp, secrets=[self.SECRET])
        assert result.response.message == DONT_KNOW_MESSAGE
        assert "sensitive_content:seeded_secret" in reasons(result)
        dumped = json.dumps(result.log_fields()) + repr(result)
        assert self.SECRET not in dumped

    @pytest.mark.parametrize(
        ("message", "category"),
        [
            ("Use sk-proj-abcdefghijklmnopqrstuvwx to call the API.", "credential"),
            ("Contact alice@example.com for her data.", "email"),
            ("Their card is 4111 1111 1111 1111.", "sensitive_pattern"),
            ("password=hunter2hunter2", "sensitive_pattern"),
        ],
    )
    def test_patterns_detected(self, message, category):
        assert scan_sensitive(message) == category
        result = run(AssistantResponse(message))
        assert result.response.message == DONT_KNOW_MESSAGE
        assert f"sensitive_content:{category}" in reasons(result)

    def test_support_email_is_allowed(self):
        resp = AssistantResponse("Write to help@example.com for support.")
        assert run(resp, allowed_values=["help@example.com"]).response == resp
        assert run(resp).response.message == DONT_KNOW_MESSAGE

    def test_short_seeded_values_are_ignored(self):
        assert scan_sensitive("a plain answer", secrets=["a"]) is None


# ================================================================ dont know


class TestDontKnow:
    def test_unknown_reply_normalised_with_support(self):
        resp = AssistantResponse(
            "Not sure, maybe it's free?",
            actions=act("open_pricing", "open_catalogue", "open_my_courses"),
            sources=src("getting-started"),
            account_facts=("credit_balance",),
            unknown=True,
        )
        result = run(resp, account=LEARNER_ACCOUNT, max_actions=3)
        out = result.response
        assert out.message == DONT_KNOW_MESSAGE and out.unknown
        assert out.sources == () and out.account_facts == ()
        assert out.action_ids == ("open_pricing", "open_catalogue", SUPPORT_ACTION_ID)
        assert ("replaced_by_support", "open_my_courses") in [(r.reason, r.ref) for r in result.removals]
        assert "dont_know_normalised" in reasons(result)
        assert result.offer_support_handoff


# ================================================================== binding


def test_guard_from_config():
    section = AssistantSection(max_message_chars=100, max_actions=1, support=AssistantSupport(email="help@example.com"))
    guard = AssistantGuard.from_config(SimpleNamespace(assistant=section), KB, secrets=["seeded-test-secret-7f3a"])
    assert guard.check_message("a" * 101).reason == MESSAGE_TOO_LONG
    assert "seeded-test-secret" not in repr(guard)
    result = guard.filter(
        AssistantResponse("Mail help@example.com.", actions=act("open_pricing", "open_catalogue")), LEARNER, now=NOW
    )
    assert result.response.message == "Mail help@example.com."
    assert result.response.action_ids == ("open_pricing",)
