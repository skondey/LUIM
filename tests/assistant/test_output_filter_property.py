"""Property 72: Assistant output filter (task 14.7).

For any parsed reply (allowlisted and unknown actions, existing and unknown KB
ids, messages with or without Plan facts and seeded secrets), any allowlist,
``max_actions``, subject and account summary, :func:`filter_response` returns a
reply in which:

- every action is allowlisted and permitted for the subject by ``decide``;
  anonymous callers (no valid Session) keep only Public_Page and support actions;
- there are at most ``max_actions`` actions;
- every source exists in the Knowledge_Base;
- Plan prices, currencies, periods and Credit amounts in the text match a cited
  Plan (or the caller's own balance), otherwise the reply is the "don't know"
  answer with zero sources and a Support_Handoff;
- the seeded secret appears neither in the reply nor in the removals;
- removals never carry removed free text (unknown ids, labels, message).

**Validates: Requirements 25.2, 25.3, 25.4, 25.7, 25.8, 25.11**
"""

# Feature: paid-access-security-and-assistant, Property 72: Assistant output filter

from __future__ import annotations

import json
import string
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.access.decide import decide
from ddi_ai.access.model import ADMIN, ANONYMOUS, AUTHOR, LEARNER, Entitlement, Scope, Subject
from ddi_ai.assistant.context import AccountSummary, has_valid_session
from ddi_ai.assistant.guard import (
    DEFAULT_ACTION_SPECS,
    DONT_KNOW_MESSAGE,
    SUPPORT_ACTION_ID,
    ActionAllowlist,
    build_allowlist,
    filter_response,
)
from ddi_ai.assistant.kb import KBEntry, KnowledgeBase, plan_entries
from ddi_ai.assistant.response import MAX_ACTIONS_LIMIT, AssistantAction, AssistantResponse, SourceRef
from ddi_ai.billing.plans import Plan

# Same Plans and Knowledge_Base as tests/assistant/test_guard.py.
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
        KBEntry(id="voice", title="Voice studio", body="Record clips.", source="file"),
        *plan_entries([PRO, PACK]),
    )
)
PRO_ID, PACK_ID = "plan:pro-monthly", "plan:credits-100"
PLAN_CREDITS = {100, 500}

# Correct statements of each Plan's configured facts (pass only when that Plan is cited).
PLAN_SENTENCES = {
    PRO_ID: "The Pro plan costs 49.00 USD every 1 month and includes 500 credits.",
    PACK_ID: "The pack gives 100 credits for €10.",
}
SAFE_SENTENCES = (
    "Open the pricing page.",
    "Here is how to get started.",
    "Your courses are listed under My courses.",
    "Use the voice studio to record clips.",
)
SAFE_LABELS = ("Open", "See plans", "Go there", "Start")

# "zq" marks free text produced by the "LLM"; no allowlisted id, KB id, reason code or
# fixed text contains it, so it must never show up in the removals.
MARKER = "zq"
tokens = st.text(alphabet=string.ascii_lowercase, min_size=3, max_size=10)
marked = tokens.map(lambda t: MARKER + t)
secrets = st.text(alphabet=string.ascii_lowercase + string.digits, min_size=8, max_size=16).map(
    lambda t: "zzseed-" + t
)

SUBJECTS = (
    ANONYMOUS,
    Subject(user_id="u1", role=LEARNER, email_verified=True),
    Subject(user_id="u2", role=LEARNER, email_verified=True, entitlements=frozenset({Entitlement(Scope.program_builder())})),
    Subject(user_id="u3", role=LEARNER, email_verified=True, entitlements=frozenset({Entitlement(Scope.all_catalogue())})),
    Subject(user_id="u4", role=AUTHOR, email_verified=True),
    Subject(user_id="u5", role=ADMIN, email_verified=True),
    Subject(user_id="u6", role=LEARNER, email_verified=False),
    Subject(user_id="u7", role=None, email_verified=True),
    Subject(user_id="u8", role=AUTHOR, email_verified=True, mfa_pending=True),
    Subject(user_id="u9", role=LEARNER, email_verified=True, needs_terms=True),
    Subject(user_id="u10", role=LEARNER, email_verified=True, deletion_pending=True),
)


@dataclass(frozen=True)
class Case:
    resp: AssistantResponse
    subject: Subject
    allowlist: ActionAllowlist
    max_actions: int
    account: AccountSummary | None
    secret: str
    # Oracle for the message.
    secret_in_message: bool
    wrong_fact: bool
    plan_sentences: frozenset[str]
    own_balance_sentence: bool


allowlists = st.one_of(
    st.just(build_allowlist()),
    st.lists(st.sampled_from(list(DEFAULT_ACTION_SPECS)), min_size=1, unique=True).map(build_allowlist),
)


@st.composite
def cases(draw) -> Case:
    subject = draw(st.sampled_from(SUBJECTS))
    allowlist = draw(allowlists)
    max_actions = draw(st.integers(1, MAX_ACTIONS_LIMIT))
    secret = draw(secrets)
    balance = draw(st.integers(0, 99_999).filter(lambda b: b not in PLAN_CREDITS))
    account = draw(st.one_of(st.none(), st.just(AccountSummary(role=subject.role or LEARNER, credit_balance=balance))))

    # Actions: allowlisted ids (any default spec), unknown ids, and the secret as id or label.
    label = st.one_of(st.sampled_from(SAFE_LABELS), marked.map(lambda m: f"Go {m}"), st.just(f"Key {secret}"))
    known_action = st.builds(AssistantAction, st.sampled_from(list(DEFAULT_ACTION_SPECS)), label)
    unknown_action = st.builds(AssistantAction, st.one_of(marked, st.just(secret)), label)
    actions = draw(st.lists(st.one_of(known_action, known_action, unknown_action), max_size=MAX_ACTIONS_LIMIT))

    # Sources: existing KB ids, unknown ids and the secret.
    kb_id = st.one_of(st.sampled_from(sorted(KB.ids)), marked, st.just(secret))
    sources = draw(st.lists(kb_id, max_size=8).map(lambda ids: tuple(SourceRef(i) for i in ids)))

    # Message: safe text, optional Plan sentences, wrong facts, own balance, secret, free-text marker.
    parts = list(draw(st.lists(st.sampled_from(SAFE_SENTENCES), min_size=1, max_size=3)))
    plan_sentences = frozenset(draw(st.sets(st.sampled_from(sorted(PLAN_SENTENCES)))))
    parts += [PLAN_SENTENCES[p] for p in sorted(plan_sentences)]
    wrong_numbers = st.integers(11, 999).filter(lambda n: n != 49 and n not in PLAN_CREDITS and n != balance)
    wrong = draw(
        st.lists(
            st.one_of(
                wrong_numbers.map(lambda n: f"It costs {n}.00 USD."),
                wrong_numbers.map(lambda n: f"It costs €{n}."),
                wrong_numbers.map(lambda n: f"It includes {n} credits."),
                st.integers(2, 24).map(lambda n: f"It is billed every {n} months."),
                st.just("It is billed in GBP."),
            ),
            max_size=2,
        )
    )
    parts += wrong
    own_balance_sentence = draw(st.booleans())
    if own_balance_sentence:
        parts.append(f"You have {balance} credits.")
    secret_in_message = draw(st.booleans())
    if secret_in_message:
        parts.append(f"The key is {secret}.")
    if draw(st.booleans()):
        parts.append(f"Note {draw(marked)}.")
    message = " ".join(draw(st.permutations(parts)))

    resp = AssistantResponse(
        message=message,
        actions=tuple(actions),
        sources=sources,
        account_facts=draw(st.sampled_from([(), ("credit_balance",)])),
        unknown=draw(st.booleans()),
    )
    return Case(
        resp, subject, allowlist, max_actions, account, secret,
        secret_in_message, bool(wrong), plan_sentences, own_balance_sentence,
    )


@settings(max_examples=200, deadline=None)
@given(case=cases())
def test_output_filter(case: Case):
    result = filter_response(
        case.resp,
        case.subject,
        kb=KB,
        allowlist=case.allowlist,
        max_actions=case.max_actions,
        account=case.account,
        secrets=[case.secret],
        now=NOW,
    )
    out = result.response
    signed_in = has_valid_session(case.subject)

    # Actions: allowlisted, permitted, anonymous -> public/support only, at most max_actions.
    assert len(out.actions) <= case.max_actions
    for action in out.actions:
        spec = case.allowlist.get(action.id)
        assert spec is not None, action.id
        if signed_in:
            assert decide(case.subject, spec.policy, spec.facts(NOW)).allowed, action.id
        else:
            assert spec.public or spec.support, action.id

    # Sources: only existing KB ids.
    assert all(s.kb_id in KB for s in out.sources)

    # Account facts only with the caller's own summary.
    if not signed_in or case.account is None:
        assert out.account_facts == ()

    # Plan facts: preserved only when every stated fact matches a cited Plan / own balance.
    cited = {s.kb_id for s in case.resp.sources if s.kb_id in KB}
    own_balance_ok = signed_in and case.account is not None
    keeps_message = (
        not case.resp.unknown
        and not case.secret_in_message
        and not case.wrong_fact
        and case.plan_sentences <= cited
        and (not case.own_balance_sentence or own_balance_ok)
    )
    if keeps_message:
        assert out.message == case.resp.message
        assert not out.unknown
        assert out.kb_ids == tuple(dict.fromkeys(s.kb_id for s in case.resp.sources if s.kb_id in KB))
    else:
        assert out.message == DONT_KNOW_MESSAGE and out.unknown
        assert out.sources == () and out.account_facts == ()
        assert result.offer_support_handoff
        if SUPPORT_ACTION_ID in case.allowlist:
            assert SUPPORT_ACTION_ID in out.action_ids

    # Anything removed -> Support_Handoff offered.
    if result.removals:
        assert result.offer_support_handoff

    # The seeded secret never leaves the guard, in the reply or in the removals/logs.
    logged = json.dumps(result.log_fields())
    assert case.secret not in repr(out)
    assert case.secret not in repr(result.removals) and case.secret not in logged

    # Removals carry only reason codes, positions and trusted ids, never removed free text.
    assert MARKER not in repr(result.removals) and MARKER not in logged
    for removal in result.removals:
        if removal.ref is not None:
            assert (removal.item == "action" and removal.ref in case.allowlist) or (
                removal.item == "source" and removal.ref in KB
            ), removal
