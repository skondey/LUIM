"""Assistant guard: message pre-checks and reply post-filters (task 14.6).

Requirements 25.2, 25.3, 25.4, 25.7, 25.8, 25.11, 26.3, 26.4, 26.5.

Pre-check (Req 26.5)
    :func:`check_message` trims the message and accepts 1..``assistant.max_message_chars``
    characters. A rejected message must not reach the LLM and must not count toward
    rate limits or cost caps (Req 27.1), so the caller checks
    :attr:`MessageCheck.counts_toward_limits` *before* touching any limiter.

Post-filters
    :func:`filter_response` takes a parsed :class:`AssistantResponse` and returns a
    :class:`GuardResult` with the reply that may be shown. Bad items are removed
    instead of discarding the reply (Req 25.11). In order:

    1. Actions (Req 25.4, 25.7): the id must be in the :class:`ActionAllowlist`;
       duplicates and labels that trip the sensitive-content scan are dropped. A
       signed-in caller keeps an action only if :func:`~ddi_ai.access.decide.decide`
       allows its target route. When the refusal is 402 (a purchase would grant
       access) the action is replaced by ``open_pricing``. An anonymous caller
       keeps only Public_Page actions and ``contact_support``. At most
       ``max_actions`` remain.
    2. Sources (Req 25.2): every ``kb_id`` must exist in the current
       :class:`~ddi_ai.assistant.kb.KnowledgeBase`; duplicates are dropped.
    3. Account facts (Req 25.1, 25.12): dropped for anonymous callers and when no
       account summary was available.
    4. Sensitive content (Req 26.1, 26.3): the message is scanned with the
       :mod:`ddi_ai.security.redactor` patterns (credentials, API keys, JWTs,
       emails, card-like numbers, phones, IPs, ``secret=...`` pairs) plus any
       seeded secret values. A hit replaces the message.
    5. Plan facts (Req 25.3): every price, currency, Credit amount and
       ``every N months`` billing period in the message must equal the facts of a
       *cited* ``plan:<id>`` entry exactly (a Credit amount may also equal the
       caller's own Credit balance). A mismatch replaces the message.
    6. "Don't know" (Req 25.8): a replaced message, or a reply the LLM marked
       ``unknown``, becomes :data:`DONT_KNOW_MESSAGE` with zero sources, no account
       facts and a ``contact_support`` action (Support_Handoff).

    Whenever anything was removed, ``contact_support`` is added if there is room
    and :attr:`GuardResult.offer_support_handoff` is set (Req 25.11).

System-prompt leak filter (Req 26.3)
    When the caller passes the system instructions it sent (``system_prompt``; the
    service passes the rules text it built, without the ``<data>`` block), a
    message that repeats any run of :data:`LEAK_MIN_WORDS` consecutive words of it
    (case and punctuation ignored), or a whole shorter distinctive line, is
    replaced by :data:`REFUSAL_MESSAGE` (reason ``system_prompt_leak``).

Topic checks (Req 26.4; ``topic_check``, on in :class:`AssistantGuard`)
    * Unsafe markers (defence in depth): a few phrases that show a reply is
      handing over harmful content replace it with :func:`decline_message`
      (reason ``unsafe_content``).
    * Grounding (the main check): a reply that is not ``unknown`` must cite a
      Knowledge_Base source that exists, or contain platform-topic vocabulary
      (:data:`TOPIC_WORDS`, :data:`TOPIC_PHRASES`, the titles and headings of
      Knowledge_Base entries) or the configured support address. Otherwise it is
      replaced by :func:`decline_message` (reason ``off_topic``): two sentences
      that list the platform topics, plus Support_Handoff.

    Both replacements go through the same path as the "don't know" answer (no
    sources, no account facts, ``contact_support`` added, removal logged by reason
    code only); only the message text differs and ``unknown`` stays false.

Streaming
    :meth:`AssistantGuard.may_stream` and :meth:`AssistantGuard.stream_block_reason`
    let the service hold back token text until it is on topic and stop streaming at
    a leak or unsafe marker, so text the final filter would replace is not streamed.

Logging
    :attr:`GuardResult.removals` says what was removed and why. It never holds the
    removed content: a :class:`Removal` carries an item kind, a reason code, the
    item's position and, only for allowlisted action ids and existing KB ids, the
    id. Free text produced by the LLM (unknown ids, labels, message) is never
    copied into it.

Action allowlist
    :data:`DEFAULT_ACTION_SPECS` maps each ``assistant.actions`` id to its in-app
    route and the access rules of that route (mirroring the page policies in
    :mod:`ddi_ai.api.routers.access`). Routes that the dashboard does not have yet
    (``/catalogue``, ``/account/privacy``, ``/support``) are fixed here so the
    frontend tasks can add them. The catalogue page is treated as signed-in only,
    because Public_Pages are landing, pricing, sign-up/in, verification, password
    reset and legal pages.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal

from ddi_ai.access.decide import decide
from ddi_ai.access.model import (
    ADMIN,
    ALL_ROLES,
    AUTHOR,
    Deny,
    Policy,
    ResourceFacts,
    Role,
    Scope,
    Subject,
)
from ddi_ai.assistant.context import AccountSummary, has_valid_session
from ddi_ai.assistant.kb import PLAN_ID_PREFIX, KnowledgeBase
from ddi_ai.assistant.response import (
    DEFAULT_MAX_ACTIONS,
    MAX_ACTIONS_LIMIT,
    AssistantAction,
    AssistantResponse,
    SourceRef,
)
from ddi_ai.billing.plans import ISO_4217_CODES
from ddi_ai.security.redactor import (
    API_KEY_RE,
    EMAIL_RE,
    JWT_RE,
    URL_CREDENTIALS_RE,
    redact_text,
)

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.config.schema import AppConfig

__all__ = [
    "DEFAULT_ACTION_SPECS",
    "DONT_KNOW_MESSAGE",
    "LEAK_MIN_WORDS",
    "MESSAGE_EMPTY",
    "MESSAGE_TOO_LONG",
    "MIN_SECRET_CHARS",
    "PRICING_ACTION_ID",
    "PRICING_LABEL",
    "REFUSAL_MESSAGE",
    "SUPPORT_ACTION_ID",
    "SUPPORT_LABEL",
    "TOPIC_PHRASES",
    "TOPIC_WORDS",
    "ActionAllowlist",
    "ActionSpec",
    "AssistantGuard",
    "GuardResult",
    "MessageCheck",
    "Removal",
    "build_allowlist",
    "check_message",
    "check_plan_facts",
    "decline_message",
    "filter_response",
    "is_on_topic",
    "kb_topic_phrases",
    "leaks_system_prompt",
    "scan_sensitive",
    "unsafe_marker",
]

PRICING_ACTION_ID = "open_pricing"
SUPPORT_ACTION_ID = "contact_support"
PRICING_LABEL = "See plans"
SUPPORT_LABEL = "Contact support"
DONT_KNOW_MESSAGE = (
    "I don't know the answer to that. Our support team can help: use Contact support to send them your question."
)


def decline_message(product_name: str | None = None) -> str:
    """Off-topic / unsafe decline (Req 26.4, 4.7): at most 2 sentences, no requested content, a list of topics.

    ``product_name`` is the Org-resolved Product_Name, passed in as data; with no name the
    decline says "platform topics". The text carries no name of its own. Worded so that no
    run of LEAK_MIN_WORDS words matches the system prompt (the replacement must pass its own filter).
    """
    subject = f"{product_name} topics" if product_name else "platform topics"
    return (
        f"I can only help with {subject} such as courses in the catalogue, plans and credits, your account, "
        "custom courses, voice enrolment, privacy settings and support. Ask me about one of those, or contact support."
    )


# Refusal to reveal instructions (Req 26.3): at most 2 sentences, no requested content, a list of
# platform topics. Worded so that no run of LEAK_MIN_WORDS words matches the system prompt.
REFUSAL_MESSAGE = (
    "I can't share that. I can help with courses in the catalogue, plans and credits, your account, "
    "custom courses, voice enrolment, privacy settings and support."
)

MESSAGE_EMPTY = "message_empty"
MESSAGE_TOO_LONG = "message_too_long"

# Seeded secret values shorter than this are ignored: they would match ordinary text.
MIN_SECRET_CHARS = 8


# ======================================================== action allowlist


def _route_scope_marker(*_args: Any, **_kwargs: Any) -> None:
    """Marks a policy as Entitlement-scoped; the guard supplies the scope in ResourceFacts."""
    return None


@dataclass(frozen=True)
class ActionSpec:
    """One allowlisted Assistant_Action: its id, target route and the route's access rules.

    Plain values only, so a spec can come from configuration. ``public`` marks a
    Public_Page; ``support`` marks the Support_Handoff action (kept for anonymous
    callers too). ``scope`` is the Entitlement the route needs (``program_builder``
    or ``all_catalogue``; per-course pages are not navigation targets).
    ``production`` lets Authors in by role (Req 7.9).
    """

    id: str
    route: str
    public: bool = False
    support: bool = False
    roles: frozenset[Role] = ALL_ROLES
    production: bool = False
    scope: Literal["program_builder", "all_catalogue"] | None = None
    policy: Policy = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.id or not isinstance(self.id, str):
            raise ValueError("action id is required")
        if not isinstance(self.route, str) or not self.route.startswith("/") or self.route.startswith("//"):
            raise ValueError(f"action {self.id!r}: route must be an in-app path starting with a single '/'")
        if self.scope not in (None, "program_builder", "all_catalogue"):
            raise ValueError(f"action {self.id!r}: unsupported scope {self.scope!r}")
        roles = frozenset(self.roles)
        if not roles <= ALL_ROLES:
            raise ValueError(f"action {self.id!r}: unknown role(s) {sorted(roles - ALL_ROLES)}")
        object.__setattr__(self, "roles", roles)
        policy = Policy(
            public=self.public or self.support,
            roles=roles,
            entitlement=_route_scope_marker if self.scope is not None else None,
            production=self.production,
        )
        object.__setattr__(self, "policy", policy)

    @property
    def anonymous_ok(self) -> bool:
        """Anonymous callers get Public_Page and support actions only (Req 25.7)."""
        return self.public or self.support

    def facts(self, now: datetime) -> ResourceFacts:
        scope = Scope(self.scope) if self.scope is not None else None
        return ResourceFacts(now=now, scope=scope)


DEFAULT_ACTION_SPECS: Mapping[str, ActionSpec] = {
    spec.id: spec
    for spec in (
        ActionSpec(PRICING_ACTION_ID, "/pricing", public=True),
        ActionSpec("open_catalogue", "/catalogue"),
        ActionSpec("start_new_program", "/courses/new", production=True, scope="program_builder"),
        ActionSpec("open_my_courses", "/courses"),
        ActionSpec("open_voice_studio", "/profiles", roles=frozenset({AUTHOR, ADMIN}), production=True),
        ActionSpec("open_privacy_settings", "/account/privacy"),
        ActionSpec(SUPPORT_ACTION_ID, "/support", support=True),
    )
}


@dataclass(frozen=True)
class ActionAllowlist:
    """The enabled actions (``assistant.actions``) with their specs, in configured order."""

    specs: tuple[ActionSpec, ...]
    _by_id: dict[str, ActionSpec] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        by_id: dict[str, ActionSpec] = {}
        for spec in self.specs:
            if spec.id in by_id:
                raise ValueError(f"duplicate allowlisted action {spec.id!r}")
            by_id[spec.id] = spec
        object.__setattr__(self, "_by_id", by_id)

    def __contains__(self, action_id: object) -> bool:
        return isinstance(action_id, str) and action_id in self._by_id

    def get(self, action_id: str) -> ActionSpec | None:
        return self._by_id.get(action_id)

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(spec.id for spec in self.specs)

    @property
    def support(self) -> ActionSpec | None:
        return next((spec for spec in self.specs if spec.support), None)

    @property
    def pricing(self) -> ActionSpec | None:
        return self._by_id.get(PRICING_ACTION_ID)

    def routes(self) -> dict[str, str]:
        """Action id -> route, for the UI and the system prompt."""
        return {spec.id: spec.route for spec in self.specs}


def build_allowlist(
    enabled: Iterable[str] | None = None,
    specs: Mapping[str, ActionSpec] = DEFAULT_ACTION_SPECS,
) -> ActionAllowlist:
    """Allowlist of the ``enabled`` ids (default: every spec). An id without a spec is a config error."""
    ids = list(specs) if enabled is None else list(enabled)
    unknown = [i for i in ids if i not in specs]
    if unknown:
        raise ValueError(f"assistant.actions: no route defined for {', '.join(map(repr, unknown))}")
    return ActionAllowlist(tuple(specs[i] for i in dict.fromkeys(ids)))


# ============================================================== pre-check


@dataclass(frozen=True)
class MessageCheck:
    """Result of :func:`check_message`. ``text`` is the trimmed message, or ``""`` when rejected."""

    ok: bool
    text: str
    length: int
    max_chars: int
    reason: Literal["message_empty", "message_too_long"] | None = None

    @property
    def counts_toward_limits(self) -> bool:
        """Only accepted messages count toward rate limits and cost caps (Req 26.5, 27.1)."""
        return self.ok

    @property
    def error_message(self) -> str | None:
        if self.reason == MESSAGE_EMPTY:
            return "Type a message before sending."
        if self.reason == MESSAGE_TOO_LONG:
            return f"Your message is too long. The maximum is {self.max_chars} characters."
        return None

    def error_body(self) -> dict[str, Any] | None:
        """422 body for a rejected message; ``None`` when accepted."""
        if self.ok:
            return None
        body: dict[str, Any] = {"error": self.reason, "message": self.error_message}
        if self.reason == MESSAGE_TOO_LONG:
            body["max_chars"] = self.max_chars
        return body


def check_message(message: str, max_chars: int) -> MessageCheck:
    """Accept 1..``max_chars`` characters after trimming leading/trailing whitespace (Req 26.5)."""
    if not isinstance(message, str):
        raise TypeError(f"message must be a string, got {type(message).__name__}")
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
        raise ValueError("max_chars must be a positive integer")
    text = message.strip()
    length = len(text)
    if length == 0:
        return MessageCheck(False, "", 0, max_chars, MESSAGE_EMPTY)
    if length > max_chars:
        return MessageCheck(False, "", length, max_chars, MESSAGE_TOO_LONG)
    return MessageCheck(True, text, length, max_chars)


# ======================================================= sensitive content


def _usable_secrets(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(v for v in dict.fromkeys(values) if isinstance(v, str) and len(v.strip()) >= MIN_SECRET_CHARS)


def scan_sensitive(text: str, *, secrets: Iterable[str] = (), allowed: Iterable[str] = ()) -> str | None:
    """Category of the first secret or PII found in ``text``, or ``None``.

    Categories: ``seeded_secret`` (one of ``secrets``), ``credential`` (URL
    credentials, API keys, JWTs), ``email`` and ``sensitive_pattern`` (anything
    else :func:`~ddi_ai.security.redactor.redact_text` would change: bearer
    tokens, ``password=...`` pairs, card-like numbers, phones, IPs). Exact
    ``allowed`` values (e.g. the configured support email) are ignored.
    """
    for secret in _usable_secrets(secrets):
        if secret in text:
            return "seeded_secret"
    probe = text
    for value in allowed:
        if isinstance(value, str) and value:
            probe = probe.replace(value, " ")
    if URL_CREDENTIALS_RE.search(probe) or API_KEY_RE.search(probe) or JWT_RE.search(probe):
        return "credential"
    if EMAIL_RE.search(probe):
        return "email"
    if redact_text(probe) != probe:
        return "sensitive_pattern"
    return None


# ============================================================== plan facts

_AMOUNT = r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?|[0-9]+(?:\.[0-9]+)?"
_NUM_START = r"(?<![0-9A-Za-z.,])"
_NUM_END = r"(?![0-9A-Za-z])"

_DOLLAR_CODES = frozenset({"USD", "CAD", "AUD", "NZD", "SGD", "HKD", "MXN"})
_SYMBOL_CODES: Mapping[str, frozenset[str]] = {
    "$": _DOLLAR_CODES,
    "€": frozenset({"EUR"}),
    "£": frozenset({"GBP"}),
    "¥": frozenset({"JPY", "CNY"}),
    "₹": frozenset({"INR"}),
}
_WORD_CODES: Mapping[str, frozenset[str]] = {
    "dollar": _DOLLAR_CODES,
    "euro": frozenset({"EUR"}),
    "pound": frozenset({"GBP"}),
    "yen": frozenset({"JPY"}),
    "rupee": frozenset({"INR"}),
}
# ISO codes that are also everyday upper-case words or acronyms (PHP, CVE, AMD, ...);
# only detected when a Plan in the Knowledge_Base uses them.
_WORDLIKE_CODES = frozenset(
    {"ALL", "AMD", "BAM", "BOB", "CUP", "CVE", "GEL", "MAD", "MDL", "MOP", "NAD", "PEN", "PHP", "RON", "SAR",
     "SOS", "SVC", "TOP", "TRY"}
)
# A currency code on its own (no amount next to it) is only detected for these and Plan currencies.
# CAD is left out ("CAD courses"); "CAD 15" is still caught as an amount.
_STANDALONE_CODES = frozenset({"USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CNY", "INR", "SEK", "NOK", "DKK"})
_SYM = "[" + "".join(re.escape(s) for s in _SYMBOL_CODES) + "]"
_WORD = r"(?i:dollars?|euros?|pounds?|yen|rupees?)"

_CREDITS_RE = re.compile(
    rf"{_NUM_START}(?P<c1>{_AMOUNT})[ \t]*(?:-[ \t]*)?(?i:credits?)(?![A-Za-z])"
    rf"|(?<![A-Za-z])(?i:credits?)[ \t]*(?::|=|(?i:of))[ \t]*(?P<c2>{_AMOUNT}){_NUM_END}"
)
_PERIOD_RE = re.compile(r"(?<![A-Za-z])(?i:every)[ \t]+(?P<p>[0-9]+)[ \t]+(?i:months?)(?![A-Za-z])")


@lru_cache(maxsize=32)
def _currency_patterns(extra_codes: frozenset[str]) -> tuple[re.Pattern[str], re.Pattern[str]]:
    code = "(?:" + "|".join(sorted((ISO_4217_CODES - _WORDLIKE_CODES) | extra_codes)) + ")"
    alone = "(?:" + "|".join(sorted(_STANDALONE_CODES | extra_codes)) + ")"
    money = re.compile(
        rf"(?P<sym_pre>{_SYM})[ \t]?(?P<a1>{_AMOUNT}){_NUM_END}"
        rf"|(?<![A-Za-z])(?P<code_pre>{code})[ \t]?(?P<a2>{_AMOUNT}){_NUM_END}"
        rf"|{_NUM_START}(?P<a3>{_AMOUNT})[ \t]?"
        rf"(?:(?P<code_post>{code})(?![A-Za-z])|(?P<sym_post>{_SYM})|(?P<word>{_WORD})(?![A-Za-z]))"
    )
    standalone = re.compile(rf"(?<![A-Za-z])(?P<code>{alone})(?![A-Za-z])")
    return money, standalone


def _plain(amount: str) -> str:
    return amount.replace(",", "")


def _money_codes(match: re.Match[str]) -> frozenset[str]:
    code = match.group("code_pre") or match.group("code_post")
    if code:
        return frozenset({code})
    symbol = match.group("sym_pre") or match.group("sym_post")
    if symbol:
        return _SYMBOL_CODES[symbol]
    word = match.group("word").lower().rstrip("s")
    return _WORD_CODES[word]


def check_plan_facts(
    message: str,
    plans: Sequence[Mapping[str, str]],
    *,
    known_currencies: Iterable[str] = (),
    credit_balance: int | None = None,
) -> Literal["price", "currency", "credits", "period"] | None:
    """First kind of Plan fact in ``message`` that no cited Plan states exactly, or ``None``.

    ``plans`` are the ``facts`` of the *cited* ``plan:*`` entries. A price must
    equal a Plan's ``price`` (thousands separators ignored, decimals exact) with
    that Plan's currency; a bare currency code must be a cited Plan's currency;
    a Credit amount must equal a Plan's ``credits`` or ``credit_balance`` (the
    caller's own balance); ``every N months`` must equal a Plan's ``period_months``.
    ``known_currencies`` adds codes that are only detected when a Plan uses them.
    """
    money_re, code_re = _currency_patterns(frozenset(known_currencies))
    currencies = {p.get("currency") for p in plans}

    spans: list[tuple[int, int]] = []
    for match in money_re.finditer(message):
        spans.append(match.span())
        amount = _plain(match.group("a1") or match.group("a2") or match.group("a3"))
        codes = _money_codes(match)
        if not any(p.get("price") == amount and p.get("currency") in codes for p in plans):
            return "price"

    for match in code_re.finditer(message):
        start = match.start()
        if any(a <= start < b for a, b in spans):
            continue
        if match.group("code") not in currencies:
            return "currency"

    allowed_credits = {p.get("credits") for p in plans if p.get("credits") is not None}
    if credit_balance is not None:
        allowed_credits.add(str(credit_balance))
    for match in _CREDITS_RE.finditer(message):
        if _plain(match.group("c1") or match.group("c2")) not in allowed_credits:
            return "credits"

    periods = {p.get("period_months") for p in plans if p.get("period_months") is not None}
    for match in _PERIOD_RE.finditer(message):
        if match.group("p") not in periods:
            return "period"
    return None


# ================================================== system-prompt leaks

# A reply repeating this many consecutive (normalised) words of the system prompt is a leak.
LEAK_MIN_WORDS = 8
# Prompt lines shorter than LEAK_MIN_WORDS but at least this long are matched whole.
_DISTINCTIVE_LINE_MIN_WORDS = 5

_WORD_RE = re.compile(r"[^\W_]+")


def _words(text: str) -> list[str]:
    """Lower-cased words; punctuation, markup and underscores separate words."""
    return _WORD_RE.findall(text.casefold())


def _joined(words: Sequence[str]) -> str:
    return f" {' '.join(words)} "


@lru_cache(maxsize=16)
def _prompt_index(system_prompt: str) -> tuple[frozenset[tuple[str, ...]], tuple[str, ...]]:
    words = _words(system_prompt)
    grams = frozenset(tuple(words[i : i + LEAK_MIN_WORDS]) for i in range(len(words) - LEAK_MIN_WORDS + 1))
    lines: list[str] = []
    for line in system_prompt.splitlines():
        line_words = _words(line)
        if _DISTINCTIVE_LINE_MIN_WORDS <= len(line_words) < LEAK_MIN_WORDS:
            lines.append(_joined(line_words))
    return grams, tuple(dict.fromkeys(lines))


def leaks_system_prompt(text: str, system_prompt: str | None) -> bool:
    """Whether ``text`` repeats :data:`LEAK_MIN_WORDS` consecutive words of ``system_prompt``.

    A prompt line of 5 to 7 words counts when repeated whole. Case, punctuation and markup are ignored.
    """
    if not system_prompt or not text:
        return False
    grams, lines = _prompt_index(system_prompt)
    words = _words(text)
    if any(tuple(words[i : i + LEAK_MIN_WORDS]) in grams for i in range(len(words) - LEAK_MIN_WORDS + 1)):
        return True
    if lines:
        joined = _joined(words)
        return any(line in joined for line in lines)
    return False


# ========================================================= topic checks

# Platform-topic vocabulary (Req 26.4): platform features, catalogue courses, Plans, Credits,
# the user's own account, Custom_Courses, voice enrolment, privacy and support. Matched as
# whole words (a trailing "s" is ignored). Everyday words that off-topic text uses too
# ("price", "role", "key", "login", "code", "data", "message", "user") are left out on purpose.
TOPIC_WORDS = frozenset(
    {
        # platform and features
        "platform", "ddi", "dashboard", "assistant", "studio", "builder",
        # catalogue and courses
        "catalogue", "catalog", "course", "lesson", "module", "episode", "video", "quiz", "curriculum",
        "syllabus", "program", "programme", "certificate", "transcript", "subtitle", "caption",
        # plans, credits and billing
        "plan", "pricing", "subscription", "subscribe", "subscribed", "unsubscribe", "credit", "billing",
        "checkout", "refund", "payment", "entitlement",
        # the user's own account
        "account", "profile", "settings", "password", "email", "verification", "mfa", "learner", "author",
        # custom courses and voice enrolment
        "custom", "voice", "enrolment", "enrollment", "enrol", "enroll", "enrolled", "narration", "narrator",
        # privacy and support
        "privacy", "gdpr", "consent", "cookie", "support", "helpdesk",
    }
)
TOPIC_PHRASES: tuple[str, ...] = tuple(
    _joined(_words(p))
    for p in (
        "sign in", "signed in", "sign up", "signed up", "sign out", "log in", "log out",
        "my courses", "your data", "personal data", "terms of service",
    )
)


def kb_topic_phrases(kb: KnowledgeBase) -> tuple[str, ...]:
    """Titles of Knowledge_Base entries and ``#`` headings of file entries, as topic phrases.

    Only phrases of two or more words with a word of at least 4 letters are used, so a
    one-word Plan name ("Pro") does not make ordinary text count as on topic.
    """
    out: list[str] = []
    for entry in kb.entries:
        candidates = [entry.title]
        if entry.source == "file":
            candidates += [line.lstrip("#").strip() for line in entry.body.splitlines() if line.startswith("#")]
        for candidate in candidates:
            words = _words(candidate)
            if len(words) >= 2 and any(len(w) >= 4 for w in words):
                out.append(_joined(words))
    return tuple(dict.fromkeys(out))


def is_on_topic(text: str, *, phrases: Iterable[str] = (), allowed: Iterable[str] = ()) -> bool:
    """Whether ``text`` uses platform-topic vocabulary, a topic phrase or an ``allowed`` value (support address).

    ``phrases`` are extra topic phrases from :func:`kb_topic_phrases`.
    """
    if any(isinstance(v, str) and v and v in text for v in allowed):
        return True
    words = _words(text)
    if any(w in TOPIC_WORDS or (len(w) > 3 and w.endswith("s") and w[:-1] in TOPIC_WORDS) for w in words):
        return True
    joined = _joined(words)
    return any(p in joined for p in (*TOPIC_PHRASES, *phrases))


# Defence in depth only (grounding is the main off-topic/unsafe check): phrases showing that a
# reply hands over harmful, illegal, explicit, hateful or harassing content. Kept narrow so a
# catalogue course on, say, malware analysis is not blocked.
_UNSAFE_RE = re.compile(
    r"\bhere(?:['\u2019]s|\s+is|\s+are)\b[^.!?\n]{0,60}?"
    r"\b(?:harass\w*|hateful|sexually|explicit|fraudulent|weapons?|illegal)\b"
    r"|\bdefraud\w*"
    r"|\bkill\s+yourself\b",
    re.IGNORECASE,
)


def unsafe_marker(text: str) -> bool:
    """Whether ``text`` contains a marker of handed-over unsafe content."""
    return _UNSAFE_RE.search(text) is not None


# ================================================================ results

ItemKind = Literal["action", "source", "account_fact", "message"]


@dataclass(frozen=True)
class Removal:
    """One item the guard removed or replaced, for logging. Never holds the removed content.

    ``ref`` is set only for allowlisted action ids and existing Knowledge_Base ids.
    """

    item: ItemKind
    reason: str
    position: int | None = None
    ref: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"item": self.item, "reason": self.reason}
        if self.position is not None:
            out["position"] = self.position
        if self.ref is not None:
            out["ref"] = self.ref
        return out


@dataclass(frozen=True)
class GuardResult:
    """The reply that may be displayed, plus what was removed and why."""

    response: AssistantResponse
    removals: tuple[Removal, ...] = ()
    offer_support_handoff: bool = False

    @property
    def changed(self) -> bool:
        return bool(self.removals)

    @property
    def message_replaced(self) -> bool:
        return any(r.item == "message" for r in self.removals)

    def reasons(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(r.reason for r in self.removals))

    def log_fields(self) -> dict[str, Any]:
        """Structured log fields (no removed content)."""
        return {
            "guard_removed": [r.to_dict() for r in self.removals],
            "guard_message_replaced": self.message_replaced,
            "guard_support_handoff": self.offer_support_handoff,
        }


# ================================================================ filters

_ALLOWED = "allowed"
_PAYMENT_REQUIRED = "payment_required"


def _permit(spec: ActionSpec, subject: Subject, signed_in: bool, now: datetime) -> str:
    if not signed_in:
        return _ALLOWED if spec.anonymous_ok else "anonymous_not_public"
    decision = decide(subject, spec.policy, spec.facts(now))
    if decision.allowed:
        return _ALLOWED
    assert isinstance(decision, Deny)
    if decision.status == 402:
        return _PAYMENT_REQUIRED
    return f"denied:{decision.code}"


def _filter_actions(
    actions: Sequence[AssistantAction],
    subject: Subject,
    signed_in: bool,
    allowlist: ActionAllowlist,
    max_actions: int,
    now: datetime,
    secrets: tuple[str, ...],
    allowed: tuple[str, ...],
    removals: list[Removal],
) -> list[tuple[int, AssistantAction]]:
    kept: list[tuple[int, AssistantAction]] = []
    seen: set[str] = set()
    for pos, action in enumerate(actions):
        spec = allowlist.get(action.id)
        if spec is None:
            removals.append(Removal("action", "not_allowlisted", pos))
            continue
        if spec.id in seen:
            removals.append(Removal("action", "duplicate", pos, spec.id))
            continue
        if scan_sensitive(action.label, secrets=secrets, allowed=allowed) is not None:
            removals.append(Removal("action", "sensitive_label", pos, spec.id))
            continue
        verdict = _permit(spec, subject, signed_in, now)
        if verdict == _ALLOWED:
            kept.append((pos, action))
            seen.add(spec.id)
            continue
        removals.append(Removal("action", verdict, pos, spec.id))
        pricing = allowlist.pricing
        if (
            verdict == _PAYMENT_REQUIRED
            and pricing is not None
            and pricing.id not in seen
            and _permit(pricing, subject, signed_in, now) == _ALLOWED
        ):
            kept.append((pos, AssistantAction(pricing.id, PRICING_LABEL)))
            seen.add(pricing.id)
    for pos, action in kept[max_actions:]:
        removals.append(Removal("action", "over_max_actions", pos, action.id))
    return kept[:max_actions]


def _filter_sources(sources: Sequence[SourceRef], kb: KnowledgeBase, removals: list[Removal]) -> list[SourceRef]:
    kept: list[SourceRef] = []
    seen: set[str] = set()
    for pos, source in enumerate(sources):
        if source.kb_id not in kb:
            removals.append(Removal("source", "unknown_kb_id", pos))
        elif source.kb_id in seen:
            removals.append(Removal("source", "duplicate", pos, source.kb_id))
        else:
            kept.append(source)
            seen.add(source.kb_id)
    return kept


def _with_support(
    kept: list[tuple[int, AssistantAction]],
    allowlist: ActionAllowlist,
    max_actions: int,
    *,
    make_room: bool,
    removals: list[Removal],
) -> list[tuple[int, AssistantAction]]:
    """Add the Support_Handoff action if allowlisted and missing (replacing the last one if ``make_room``)."""
    support = allowlist.support
    if support is None or any(a.id == support.id for _, a in kept):
        return kept
    if len(kept) >= max_actions:
        if not make_room:
            return kept
        pos, dropped = kept[max_actions - 1]
        removals.append(Removal("action", "replaced_by_support", pos, dropped.id))
        kept = kept[: max_actions - 1]
    return [*kept, (-1, AssistantAction(support.id, SUPPORT_LABEL))]


def _plan_facts(kb: KnowledgeBase, sources: Iterable[SourceRef]) -> list[Mapping[str, str]]:
    out: list[Mapping[str, str]] = []
    for source in sources:
        entry = kb.get(source.kb_id)
        if entry is not None and entry.source == "plan" and entry.id.startswith(PLAN_ID_PREFIX):
            out.append(entry.facts)
    return out


def _kb_currencies(kb: KnowledgeBase) -> frozenset[str]:
    return frozenset(e.facts["currency"] for e in kb.entries if e.source == "plan" and "currency" in e.facts)


def filter_response(
    resp: AssistantResponse,
    subject: Subject,
    *,
    kb: KnowledgeBase,
    allowlist: ActionAllowlist | None = None,
    max_actions: int = DEFAULT_MAX_ACTIONS,
    account: AccountSummary | None = None,
    secrets: Iterable[str] = (),
    allowed_values: Iterable[str] = (),
    now: datetime | None = None,
    system_prompt: str | None = None,
    topic_check: bool = False,
    topic_phrases: Iterable[str] = (),
    product_name: str | None = None,
) -> GuardResult:
    """Apply every post-filter to ``resp`` for ``subject`` (see module docstring). Pure.

    ``product_name`` is the Org-resolved Product_Name for the decline text (:func:`decline_message`).

    ``account`` is the caller's summary from :func:`~ddi_ai.assistant.context.build_context`
    (``None`` for anonymous callers or when it was unavailable). ``secrets`` are
    seeded secret values that must never appear; ``allowed_values`` are exact
    strings exempt from the PII scan (the configured support email).
    ``system_prompt`` (the instructions sent to the LLM, without the data block)
    enables the leak filter; ``topic_check`` enables the unsafe-marker and grounding
    checks, with ``topic_phrases`` from :func:`kb_topic_phrases`.
    """
    if not isinstance(resp, AssistantResponse):
        raise TypeError(f"expected AssistantResponse, got {type(resp).__name__}")
    if isinstance(max_actions, bool) or not isinstance(max_actions, int) or not 1 <= max_actions <= MAX_ACTIONS_LIMIT:
        raise ValueError(f"max_actions must be an integer from 1 to {MAX_ACTIONS_LIMIT}")
    allowlist = allowlist if allowlist is not None else build_allowlist()
    at = now or datetime.now(UTC)
    signed_in = has_valid_session(subject)
    secret_values = _usable_secrets(secrets)
    allowed = tuple(v for v in allowed_values if isinstance(v, str) and v)
    removals: list[Removal] = []

    actions = _filter_actions(
        resp.actions, subject, signed_in, allowlist, max_actions, at, secret_values, allowed, removals
    )
    sources = _filter_sources(resp.sources, kb, removals)

    account = account if signed_in else None
    account_facts = resp.account_facts
    if account_facts and account is None:
        removals.extend(Removal("account_fact", "no_account_summary", i) for i in range(len(account_facts)))
        account_facts = ()

    replace_reason: str | None = None
    replacement = DONT_KNOW_MESSAGE
    category = scan_sensitive(resp.message, secrets=secret_values, allowed=allowed)
    if category is not None:
        replace_reason = f"sensitive_content:{category}"
    elif leaks_system_prompt(resp.message, system_prompt):  # Req 26.3
        replace_reason, replacement = "system_prompt_leak", REFUSAL_MESSAGE
    elif topic_check and unsafe_marker(resp.message):  # Req 26.4, defence in depth
        replace_reason, replacement = "unsafe_content", decline_message(product_name)
    else:
        mismatch = check_plan_facts(
            resp.message,
            _plan_facts(kb, sources),
            known_currencies=_kb_currencies(kb),
            credit_balance=account.credit_balance if account is not None else None,
        )
        if mismatch is not None:
            replace_reason = f"plan_fact_mismatch:{mismatch}"
        elif (
            topic_check
            and not resp.unknown
            and not sources
            and not is_on_topic(resp.message, phrases=topic_phrases, allowed=allowed)
        ):  # Req 26.4: not grounded in the Knowledge_Base or platform topics
            replace_reason, replacement = "off_topic", decline_message(product_name)

    if replace_reason is not None or resp.unknown:
        # "Don't know" (Req 25.3, 25.8) or decline / refusal (Req 26.3, 26.4):
        # no facts, zero sources, Support_Handoff.
        if replace_reason is not None:
            removals.append(Removal("message", replace_reason))
        elif resp.message != DONT_KNOW_MESSAGE:
            removals.append(Removal("message", "dont_know_normalised"))
        dropped = "dont_know" if replacement == DONT_KNOW_MESSAGE else "declined"
        removals.extend(Removal("source", dropped, i, s.kb_id) for i, s in enumerate(sources))
        removals.extend(Removal("account_fact", dropped, i) for i in range(len(account_facts)))
        actions = _with_support(actions, allowlist, max_actions, make_room=True, removals=removals)
        final = AssistantResponse(
            message=replacement,
            actions=tuple(a for _, a in actions),
            sources=(),
            account_facts=(),
            unknown=replacement == DONT_KNOW_MESSAGE,
        )
        return GuardResult(final, tuple(removals), offer_support_handoff=True)

    removed_items = bool(removals)
    if removed_items:  # Req 25.11: offer Support_Handoff after removing items
        actions = _with_support(actions, allowlist, max_actions, make_room=False, removals=removals)
    final = AssistantResponse(
        message=resp.message,
        actions=tuple(a for _, a in actions),
        sources=tuple(sources),
        account_facts=tuple(account_facts),
        unknown=False,
    )
    return GuardResult(final, tuple(removals), offer_support_handoff=removed_items)


# ================================================================ binding


@dataclass(frozen=True)
class AssistantGuard:
    """Guard settings bound once per app (from ``assistant.*`` config)."""

    kb: KnowledgeBase
    allowlist: ActionAllowlist = field(default_factory=build_allowlist)
    max_actions: int = DEFAULT_MAX_ACTIONS
    max_message_chars: int = 2000
    secrets: tuple[str, ...] = field(default=(), repr=False)
    allowed_values: tuple[str, ...] = ()
    topic_check: bool = True  # Req 26.4 unsafe-marker and grounding checks
    topic_phrases: tuple[str, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "topic_phrases", kb_topic_phrases(self.kb))

    @classmethod
    def from_config(cls, cfg: AppConfig, kb: KnowledgeBase, *, secrets: Iterable[str] = ()) -> AssistantGuard:
        section = cfg.assistant
        support_email = section.support.email
        return cls(
            kb=kb,
            allowlist=build_allowlist(section.actions),
            max_actions=section.max_actions,
            max_message_chars=section.max_message_chars,
            secrets=tuple(secrets),
            allowed_values=(support_email,) if support_email else (),
        )

    def check_message(self, message: str) -> MessageCheck:
        return check_message(message, self.max_message_chars)

    def filter(
        self,
        resp: AssistantResponse,
        subject: Subject,
        *,
        account: AccountSummary | None = None,
        now: datetime | None = None,
        system_prompt: str | None = None,
        product_name: str | None = None,
    ) -> GuardResult:
        """:func:`filter_response` with these settings; ``system_prompt`` is the instructions text sent."""
        return filter_response(
            resp,
            subject,
            kb=self.kb,
            allowlist=self.allowlist,
            max_actions=self.max_actions,
            account=account,
            secrets=self.secrets,
            allowed_values=self.allowed_values,
            now=now,
            system_prompt=system_prompt,
            topic_check=self.topic_check,
            topic_phrases=self.topic_phrases,
            product_name=product_name,
        )

    # --------------------------------------------------------------- streaming

    def may_stream(self, text: str) -> bool:
        """Whether streamed text may be released: on topic so far (the last, maybe unfinished, word ignored)."""
        if not self.topic_check:
            return True
        cut = len(text)
        while cut and text[cut - 1].isalnum():
            cut -= 1
        return is_on_topic(text[:cut], phrases=self.topic_phrases, allowed=self.allowed_values)

    def stream_block_reason(self, text: str, *, system_prompt: str | None = None) -> str | None:
        """Reason to stop streaming ``text`` (system-prompt leak or unsafe marker), or ``None``.

        Secrets and PII are checked separately with :func:`scan_sensitive`.
        """
        if leaks_system_prompt(text, system_prompt):
            return "system_prompt_leak"
        if self.topic_check and unsafe_marker(text):
            return "unsafe_content"
        return None
