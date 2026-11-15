"""Egress registry: outbound clients and the PII categories each sends (Req 15.1, 15.2).

Pure data. ``scripts/check_pii_inventory.py`` (task 25.3) reads
:data:`EGRESS_CLIENTS` and fails CI unless every category a client sends lists
that client's :attr:`EgressClient.id` under ``recipients`` in
``docs/privacy/pii_inventory.yaml``. Storage locations (logs, file stores,
backups) live in :mod:`ddi_ai.security.locations`.

The PII categories are the Glossary list (requirements "PII"), plus the three
categories added by the luim-rebrand-and-custom-branding feature (design Data
Models, Req 24.12): ``branding_overrides``, ``user_brand_assets`` and
``learning_records``. Their ids are the values used in
``info={"pii": <category>}`` on SQLAlchemy columns and as category keys in the
inventory file.

Rules for this file:

* Every module that opens outbound connections (``httpx``, ``litellm``,
  ``stripe``, ``smtplib`` ...) is named in some entry's ``modules``;
  ``tests/unit/test_pii_registries.py`` scans ``ddi_ai/`` and fails otherwise.
* A client that sends no PII is still listed, with empty ``categories``, so the
  register records that it was reviewed.
* ``categories`` is what the Platform hands to the recipient, including what
  the user types into a hosted page the Platform sends them to (Stripe
  Checkout). It is not reduced by redaction: masked emails still count.
* Adding a client (for example an S3 storage backend, an analytics or error
  reporting service) means adding an entry here and recipients in the inventory.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

# ------------------------------------------------------------ PII categories

EMAIL_ADDRESSES = "email_addresses"
NAMES = "names"
IP_ADDRESSES = "ip_addresses"
PAYMENT_PROVIDER_IDS = "payment_provider_ids"  # Payment_Provider customer and subscription ids
VOICE_RECORDINGS = "voice_recordings"
VOICE_EMBEDDINGS = "voice_embeddings"
CONSENT_RECORDS = "consent_records"
ASSISTANT_CONVERSATIONS = "assistant_conversations"
SUPPORT_MESSAGES = "support_messages"
# luim-rebrand-and-custom-branding (migration 0012, Req 24.12, 15.9, 17.8).
BRANDING_OVERRIDES = "branding_overrides"  # user_branding_override.values
USER_BRAND_ASSETS = "user_brand_assets"  # brand_assets rows and files of owner_kind 'user'
# Lesson_Completions, Learning_Events, Saved_List, Weekly_Goal, Milestone_Text, completion dates.
LEARNING_RECORDS = "learning_records"

# Glossary order, then the categories added by later features.
PII_CATEGORIES: tuple[str, ...] = (
    EMAIL_ADDRESSES,
    NAMES,
    IP_ADDRESSES,
    PAYMENT_PROVIDER_IDS,
    VOICE_RECORDINGS,
    VOICE_EMBEDDINGS,
    CONSENT_RECORDS,
    ASSISTANT_CONVERSATIONS,
    SUPPORT_MESSAGES,
    BRANDING_OVERRIDES,
    USER_BRAND_ASSETS,
    LEARNING_RECORDS,
)

PII_CATEGORY_LABELS: Mapping[str, str] = MappingProxyType(
    {
        EMAIL_ADDRESSES: "Email addresses",
        NAMES: "Names",
        IP_ADDRESSES: "IP addresses",
        PAYMENT_PROVIDER_IDS: "Payment_Provider customer and subscription ids",
        VOICE_RECORDINGS: "Voice recordings",
        VOICE_EMBEDDINGS: "Voice embeddings (biometric data)",
        CONSENT_RECORDS: "Consent records",
        ASSISTANT_CONVERSATIONS: "Assistant conversations",
        SUPPORT_MESSAGES: "Support messages",
        BRANDING_OVERRIDES: "User branding overrides",
        USER_BRAND_ASSETS: "User Brand_Assets (uploaded logo, brand mark and hero images)",
        LEARNING_RECORDS: "Learning records (completions, activity, saved courses, goals)",
    }
)


# ------------------------------------------------------------------ registry


@dataclass(frozen=True, slots=True)
class EgressClient:
    """One outbound destination and the PII categories sent to it.

    ``id`` is the recipient key used in the PII_Inventory. ``modules`` are the
    dotted paths of the code that talks to it; some belong to later tasks and
    may not exist yet. ``third_party`` is False for services the operator runs
    on the same host (still a transfer out of the API process).
    """

    id: str
    recipient: str
    destination: str
    purpose: str
    modules: tuple[str, ...]
    categories: frozenset[str]
    third_party: bool = True
    note: str = ""


EGRESS_CLIENTS: tuple[EgressClient, ...] = (
    # ---------------------------------------------------------------- LLMs
    EgressClient(
        id="llm_generation",
        recipient="LLM providers (Anthropic, OpenAI, Azure OpenAI) through LiteLLM",
        destination="api.anthropic.com, api.openai.com, configured llm.azure.api_base",
        purpose="Course research, curriculum design, scripts, QA, translation and RAG embeddings",
        modules=("ddi_ai.llm.client", "ddi_ai.rag.chunker"),
        categories=frozenset(),
        note="Prompts carry program topics, research text and course content only.",
    ),
    EgressClient(
        id="llm_assistant",
        recipient="LLM provider for the Assistant (llm.* provider through LiteLLM)",
        destination="api.anthropic.com, api.openai.com, configured llm.azure.api_base",
        purpose="Answer platform questions from Knowledge_Base passages",
        modules=("ddi_ai.assistant.service", "ddi_ai.llm.client"),
        categories=frozenset({ASSISTANT_CONVERSATIONS}),
        note=(
            "User messages are masked by the Log_Redactor before sending (Req 27.5). The account "
            "summary carries role, Entitlements, Credit balance and course titles, no IP (Req 15.7)."
        ),
    ),
    # --------------------------------------------------------------- voice
    EgressClient(
        id="elevenlabs",
        recipient="ElevenLabs",
        destination="api.elevenlabs.io",
        purpose="Voice cloning (POST /v1/voices/add) and narration synthesis",
        modules=("ddi_ai.voice_engine.providers.elevenlabs",),
        categories=frozenset({VOICE_RECORDINGS, NAMES}),
        note=(
            "Clone uploads the enrollment samples; the voice profile name (may be a person's name) "
            "is sent as the voice name."
        ),
    ),
    EgressClient(
        id="xtts_server",
        recipient="Self-hosted XTTS server (docker-compose.xtts.yml)",
        destination="voice.xtts.base_url (default http://localhost:8020)",
        purpose="Speaker latent creation (/clone_speaker) and synthesis (/tts, /tts_stream)",
        modules=("ddi_ai.voice_engine.providers.xtts",),
        categories=frozenset({VOICE_RECORDINGS, VOICE_EMBEDDINGS}),
        third_party=False,
        note="Reference WAV goes to /clone_speaker; speaker_embedding is sent with every synthesis call.",
    ),
    EgressClient(
        id="huggingface_piper_voices",
        recipient="Hugging Face (rhasspy/piper-voices)",
        destination="huggingface.co",
        purpose="Download stock Piper voice models",
        modules=("ddi_ai.voice_engine.providers.piper",),
        categories=frozenset(),
        note="Model downloads only; Piper synthesis runs locally.",
    ),
    # ----------------------------------------------------- images, research
    EgressClient(
        id="replicate",
        recipient="Replicate",
        destination="api.replicate.com",
        purpose="Thumbnail art generation",
        modules=("ddi_ai.image.generator",),
        categories=frozenset(),
        note="Prompts hold course titles and brand palette; prompts forbid faces.",
    ),
    EgressClient(
        id="duckduckgo",
        recipient="DuckDuckGo",
        destination="html.duckduckgo.com",
        purpose="Course research web search",
        modules=("ddi_ai.research.search",),
        categories=frozenset(),
    ),
    EgressClient(
        id="brave_search",
        recipient="Brave Search API",
        destination="api.search.brave.com",
        purpose="Course research web search",
        modules=("ddi_ai.research.search",),
        categories=frozenset(),
    ),
    EgressClient(
        id="browserless",
        recipient="Browserless",
        destination="production-sfo.browserless.io (or configured)",
        purpose="Render JavaScript-heavy research pages",
        modules=("ddi_ai.research.search",),
        categories=frozenset(),
    ),
    EgressClient(
        id="research_web",
        recipient="Public websites found by research",
        destination="search result URLs (SSRF-guarded)",
        purpose="Fetch research sources",
        modules=("ddi_ai.research.search",),
        categories=frozenset(),
    ),
    EgressClient(
        id="demo_browser",
        recipient="Demo target pages opened by Playwright",
        destination="demo URLs in lesson scripts",
        purpose="Record browser demos",
        modules=("ddi_ai.demo.browser",),
        categories=frozenset(),
    ),
    EgressClient(
        id="publish_notifier",
        recipient="Operator-configured publish webhook or Slack incoming webhook",
        destination="publish.webhook_url / SLACK_WEBHOOK_URL",
        purpose="Notify that a course was published",
        modules=("ddi_ai.agents.publisher",),
        categories=frozenset(),
        note="Payload: slug, title, version, status, URLs and counts.",
    ),
    # ------------------------------------------------ paid access platform
    EgressClient(
        id="stripe",
        recipient="Stripe (Payment_Provider)",
        destination="api.stripe.com and hosted Checkout / Customer Portal",
        purpose="Checkout, Customer Portal and subscription cancellation",
        modules=("ddi_ai.billing.stripe_client", "ddi_ai.billing.checkout", "ddi_ai.privacy.deletion"),
        categories=frozenset({PAYMENT_PROVIDER_IDS, EMAIL_ADDRESSES, NAMES}),
        note=(
            "Customer and subscription ids go to the portal and cancel calls; metadata carries "
            "purchase, plan and user ids only. Email and name are entered on hosted Checkout."
        ),
    ),
    EgressClient(
        id="smtp",
        recipient="SMTP provider (email.smtp_host)",
        destination="email.smtp_host:email.smtp_port",
        purpose=(
            "Verification, reset, security notices, export and deletion notices, admin alerts "
            "and Support_Handoff mail to assistant.support.email"
        ),
        modules=(
            "ddi_ai.accounts.mailer",
            "ddi_ai.workers.auth_mail",
            "ddi_ai.security.alerts",
            "ddi_ai.privacy.export",
            "ddi_ai.privacy.deletion",
            "ddi_ai.assistant.handoff",
        ),
        categories=frozenset({EMAIL_ADDRESSES, NAMES, SUPPORT_MESSAGES, ASSISTANT_CONVERSATIONS}),
        note=(
            "Recipient addresses on every mail; display names in greetings; the support message and, "
            "only with the consent box ticked, the redacted transcript (Req 27.8)."
        ),
    ),
    EgressClient(
        id="hibp",
        recipient="Have I Been Pwned (Pwned Passwords range API)",
        destination="api.pwnedpasswords.com",
        purpose="Breached-password check at sign-up and reset",
        modules=("ddi_ai.accounts.breach",),
        categories=frozenset(),
        note="k-anonymity: only the first 5 hex chars of SHA-1(password); no account data.",
    ),
)


def clients_by_id() -> dict[str, EgressClient]:
    return {c.id: c for c in EGRESS_CLIENTS}


def recipients_by_category() -> dict[str, tuple[str, ...]]:
    """Category -> ids of the clients that send it (every Glossary category present)."""
    return {cat: tuple(c.id for c in EGRESS_CLIENTS if cat in c.categories) for cat in PII_CATEGORIES}


__all__ = [
    "ASSISTANT_CONVERSATIONS",
    "BRANDING_OVERRIDES",
    "CONSENT_RECORDS",
    "EGRESS_CLIENTS",
    "EMAIL_ADDRESSES",
    "EgressClient",
    "IP_ADDRESSES",
    "LEARNING_RECORDS",
    "NAMES",
    "PAYMENT_PROVIDER_IDS",
    "PII_CATEGORIES",
    "PII_CATEGORY_LABELS",
    "SUPPORT_MESSAGES",
    "USER_BRAND_ASSETS",
    "VOICE_EMBEDDINGS",
    "VOICE_RECORDINGS",
    "clients_by_id",
    "recipients_by_category",
]
