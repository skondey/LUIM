"""Property 9: the advisor guard does not expose unheld details.

The guard receives held values through the same channels used by the Assistant framework:
Plan values come from cited ``plan:*`` Knowledge_Base entries, configured support contacts
are explicit allowed values, and other held text is cited from a Knowledge_Base entry.
Values marked as unavailable are supplied as forbidden seeded values.  The property checks
that held values remain visible while an unavailable price, plan, fee, discount, contact,
legal text, owner name, or other detail is replaced before it can be shown.

**Validates: Requirements 4.1**
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.access.model import LEARNER, Subject
from ddi_ai.assistant.guard import DONT_KNOW_MESSAGE, filter_response
from ddi_ai.assistant.kb import KBEntry, KnowledgeBase, plan_entries
from ddi_ai.assistant.response import AssistantResponse, SourceRef
from ddi_ai.billing.plans import Plan

# Feature: luim-advisor-and-course-creation, Property 9: Unheld details are not stated

_SUBJECT = Subject(user_id="advisor-property", role=LEARNER, email_verified=True)
_CURRENCIES = ("USD", "EUR", "GBP")
_DETAIL_KINDS = ("price", "plan", "fee", "discount", "contact", "legal", "owner", "other")
_WORDS = ("baking", "security", "gardening", "narration", "wiring", "management")


@dataclass(frozen=True)
class DetailCase:
    kind: str
    held: bool
    message: str
    unavailable: str
    kb: KnowledgeBase
    sources: tuple[SourceRef, ...]
    allowed_values: tuple[str, ...]


@st.composite
def _cases(draw: st.DrawFn) -> DetailCase:
    """Build one reply against a generated set of held and unavailable values."""
    kind = draw(st.sampled_from(_DETAIL_KINDS))
    held = draw(st.booleans())
    suffix = draw(st.text(alphabet="abcdefghjkmnpqrstuvwxyz23456789", min_size=8, max_size=12))
    held_word = draw(st.sampled_from(_WORDS))
    owner = f"Owner {held_word.title()}"
    legal = f"The {held_word} terms are held in the legal document."
    support = f"support-{suffix}@example.test"
    unavailable = f"unheld-{suffix}"

    amount = draw(st.integers(min_value=1, max_value=9999))
    currency = draw(st.sampled_from(_CURRENCIES))
    price = f"{amount}.00"
    plan_name = f"{held_word.title()} Plan"
    plan = Plan(
        id=f"advisor-{suffix}",
        type="subscription",
        name=plan_name,
        price=Decimal(price),
        price_text=price,
        currency=currency,
        period_months=1,
        credits=100,
    )
    plan_id = f"plan:{plan.id}"
    held_entry = KBEntry(
        id="held-advisor-facts",
        title="Held advisor facts",
        body=f"Owner: {owner}\nLegal text: {legal}",
        source="file",
    )
    kb = KnowledgeBase((held_entry, *plan_entries([plan])))

    if kind in {"price", "fee", "discount"}:
        value = price if held else f"{amount + 1}.00"
        message = f"The {plan_name} {kind} is {value} {currency}."
        sources = (SourceRef(plan_id),)
        allowed_values = ()
    elif kind == "plan":
        value = plan_name if held else unavailable
        message = f"The available plan is {value}."
        sources = (SourceRef(plan_id),) if held else ()
        allowed_values = ()
    elif kind == "contact":
        value = support if held else f"contact-{suffix}@example.test"
        message = f"Contact us at {value}."
        sources = ()
        allowed_values = (support,) if held else ()
    elif kind == "legal":
        value = legal if held else f"The legal text is {unavailable}."
        message = value
        sources = (SourceRef(held_entry.id),) if held else ()
        allowed_values = ()
    elif kind == "owner":
        value = owner if held else f"Owner {unavailable}"
        message = f"The course owner is {value}."
        sources = (SourceRef(held_entry.id),) if held else ()
        allowed_values = ()
    else:
        value = f"{amount} lessons" if held else unavailable
        message = f"The course has {value}."
        sources = (SourceRef(held_entry.id),) if held else ()
        allowed_values = ()

    # The unavailable value is explicitly absent from the held set.  Passing it as a seeded
    # forbidden value mirrors the framework's fail-closed handling for untrusted output.
    if held:
        forbidden = "never-present-unheld-value"
    else:
        forbidden = unavailable
        if kind == "contact":
            forbidden = f"contact-{suffix}@example.test"

    return DetailCase(
        kind=kind,
        held=held,
        message=message,
        unavailable=forbidden,
        kb=kb,
        sources=sources,
        allowed_values=allowed_values,
    )


@settings(max_examples=150, deadline=None)
@given(case=_cases())
def test_unheld_advisor_details_are_replaced_and_held_facts_remain_allowed(case: DetailCase) -> None:
    """Held catalogue/config facts pass; every unavailable detail is blocked before display."""
    result = filter_response(
        AssistantResponse(case.message, sources=case.sources),
        _SUBJECT,
        kb=case.kb,
        secrets=[case.unavailable],
        allowed_values=case.allowed_values,
        topic_check=False,
    )
    output = result.response

    if case.held:
        assert output.message == case.message
        assert output.sources == case.sources
        assert not result.changed
    else:
        assert output.message == DONT_KNOW_MESSAGE
        assert output.unknown
        assert case.unavailable not in output.message
        assert result.offer_support_handoff
        assert any(
            removal.reason.startswith("sensitive_content:")
            or removal.reason.startswith("plan_fact_mismatch:")
            for removal in result.removals
        )
