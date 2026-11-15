"""Security and Auth_Service wiring of the API app (paid-access task 7.17).

:func:`ddi_ai.api.main.create_app` builds the app synchronously and without a
database connection, so tests and tooling can import and build it offline.
Everything that needs Postgres or Redis happens in :func:`startup` (the app
lifespan), and only for profiles other than ``test``:

* :func:`build_gate` - the Access_Gate (``app.state.access_gate``): the
  :class:`~ddi_ai.api.auth.TokenService` as token verifier, account and
  Session rows from Postgres, revocation keys from Redis, Entitlements from
  ``entitlements``; ``Gate.dev_subject`` when ``api.auth.disabled`` (dev only).
* :func:`csrf_key_from_config` - the CSRF HMAC key (``app.state.csrf_key``),
  derived from ``SECRET_KEY`` or ``JWT_SECRET``; ephemeral outside prod when
  neither is set.
* :func:`session_resolver` - maps the ``__Host-ddi_rt`` refresh cookie to its
  Session id for :class:`~ddi_ai.security.csrf.CSRFMiddleware` (only an unused,
  unexpired token of a non-revoked Session resolves).
* :func:`access_audit_sink` - Access_Gate refusals go to ``app.state.access_audit``
  when set (tests), to the Postgres Audit_Log once :func:`startup` wired it,
  else to the ``ddi_ai.access.audit`` log.
* :func:`startup` - loads the ``email``/``profile``/``mfa``/``jwt`` data keys
  (created on first use), replaces the in-memory JWT keyring with the
  store-backed one (``JwtKeyring.load``, ``JWT_SECRET`` seeds ``env-1``),
  builds the :class:`~ddi_ai.accounts.service.AuthService` with its Session
  manager, MFA, lockout and Redis rate limiter (``app.state.auth_service``,
  ``session_manager``, ``auth_rate_limiter``, ``voice_audit``, plus the SQL
  ``preference_store`` for ``/api/me/preferences`` and ``display_name_store`` for
  ``/api/me/shell`` and ``/api/me/display-name``) and runs
  :func:`~ddi_ai.accounts.bootstrap.run_startup_bootstrap`.
* :func:`_wire_admin` (called with the auth wiring) - the Admin_Console services
  (``app.state.admin_service``, ``cap_limits``, ``cap_service``, ``alert_store``,
  ``audit_reader``, ``jwt_keyring``; task 11.7) and ``cost_reports`` (task 10.8).
* :func:`_wire_billing` - the Payment_Provider gateway, checkout service, portal
  customer lookup and webhook service (``app.state.billing_gateway``,
  ``checkout_service``, ``billing_customers``, ``webhook_service``; task 9.14).
* :func:`_wire_privacy` - ``app.state.export_service`` and ``deletion_service``
  for the privacy routes (task 13.7).
* :func:`_wire_branding` - ``app.state.branding_service`` over the SQL branding store
  and the Default_Branding ``create_app`` loaded, plus the startup check of stored Org
  colours against a replaced Default_Branding (luim task 3.2).
* :func:`_wire_learning` - ``app.state.learning_service`` over the SQL learning store, the
  Learning_Catalog, the ``profile`` data key, the Branding_Service and the Display_Name
  store, for the ``/api/learning`` and ``/api/search`` routes (luim task 5.7).
* :func:`anomaly_detector` - one Redis-backed detector on ``app.state.anomaly_detector``
  (task 11.5), passed to the Session manager (``on_reuse``), the AuthService (failed
  sign-ins), the webhook service (signature failures) and the export service. The Gate's ``terms`` source is the
  :class:`~ddi_ai.privacy.legal.LegalService` (``Subject.needs_terms``).

Values already on ``app.state`` are kept, so tests can preset fakes. In the
prod profile a wiring failure stops startup; elsewhere it is logged and the
auth routes answer 503 until the database is reachable and the app restarts.
"""

from __future__ import annotations

import hashlib
import hmac
import inspect
import logging
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from ddi_ai.access.gate import Gate
from ddi_ai.access.middleware import AccessRefusal, log_refusal
from ddi_ai.access.model import ADMIN, Subject
from ddi_ai.config.schema import AppConfig

logger = logging.getLogger(__name__)

MIN_KEY_CHARS = 32
MAX_COOKIE_CHARS = 512
CSRF_KEY_CONTEXT = b"ddi-ai:csrf-key:v1"
SQL_WIRED_STATE_ATTR = "platform_sql_wired"
ACCESS_AUDIT_STATE_ATTR = "access_audit"
DEV_USER_ID = "local-user"  # same id as ddi_ai.api.deps.ANONYMOUS_OWNER


def _secret_text(value: object) -> str | None:
    if value is not None and hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return value if isinstance(value, str) and value else None


def _strong(value: object) -> str | None:
    text = _secret_text(value)
    return text if text is not None and len(text) >= MIN_KEY_CHARS else None


def uses_platform_sql(config: AppConfig) -> bool:
    """Whether :func:`startup` wires Postgres/Redis-backed services (every profile but ``test``)."""
    return config.profile != "test"


# ================================================================== gate


def dev_subject(config: AppConfig) -> Subject | None:
    """The local Admin used when ``api.auth.disabled`` (refused in prod by ``check_auth_config``)."""
    if not config.api.auth.disabled:
        return None
    return Subject(user_id=DEV_USER_ID, role=ADMIN, email_verified=True)


def build_gate(config: AppConfig, verifier: Any) -> Gate:
    """The Access_Gate. Opens no connection: stores connect on first use."""
    from ddi_ai.access.gate import RedisRevocationCache, SqlAccountStore
    from ddi_ai.billing.entitlements import SqlEntitlementSource
    from ddi_ai.privacy.legal import LegalService, SqlLegalAcceptanceStore

    cache = None
    try:
        cache = RedisRevocationCache(url=config.redis.url)
    except Exception as exc:  # noqa: BLE001 - the Gate falls back to the Session rows
        logger.warning("revocation cache unavailable (%s); Session rows are read per request", type(exc).__name__)
    return Gate(
        verifier=verifier,
        accounts=SqlAccountStore(),
        cache=cache,
        entitlements=SqlEntitlementSource(),
        # Subject.needs_terms (Req 22.7); reads legal_acceptances only while a re-acceptance is in force.
        terms=LegalService.from_config(config, SqlLegalAcceptanceStore() if uses_platform_sql(config) else None),
        dev_subject=dev_subject(config),
    )


# ================================================================== CSRF


def csrf_key_from_config(config: AppConfig) -> bytes:
    """32-byte CSRF key: HMAC of ``SECRET_KEY`` (else ``JWT_SECRET``); random outside prod."""
    base = _strong(config.secrets.secret_key) or _strong(config.secrets.jwt_secret)
    if base is None:
        if config.profile == "prod":  # the secret check normally stops earlier
            raise RuntimeError("SECRET_KEY or JWT_SECRET is required for the CSRF key in prod")
        logger.warning("no SECRET_KEY/JWT_SECRET: using an ephemeral CSRF key (profile %s)", config.profile)
        return secrets.token_bytes(32)
    return hmac.new(base.encode("utf-8"), CSRF_KEY_CONTEXT, hashlib.sha256).digest()


def session_resolver(state: Any) -> Callable[[str], Awaitable[str | None]]:
    """CSRF ``resolve_session_id``: refresh cookie value -> live Session id, else ``None``."""

    async def resolve(cookie_value: str) -> str | None:
        from ddi_ai.accounts.sessions import InMemorySessionStore, SqlSessionStore
        from ddi_ai.accounts.tokens import hash_token
        from ddi_ai.api.routers.auth import session_manager_from_state

        if not isinstance(cookie_value, str) or not cookie_value or len(cookie_value) > MAX_COOKIE_CHARS:
            return None
        manager = session_manager_from_state(state)
        if manager is None:
            return None
        token_hash = hash_token(cookie_value)
        now = datetime.now(UTC)
        store = manager.store
        if isinstance(store, InMemorySessionStore):
            row = store.tokens.get(token_hash)
            if row is None or row.used_at is not None or now >= row.expires_at:
                return None
            record = store.sessions.get(row.session_id)
            return None if record is None or record.revoked_at is not None else str(record.id)
        if isinstance(store, SqlSessionStore):
            return await _sql_session_id(store, token_hash, now)
        return None

    return resolve


async def _sql_session_id(store: Any, token_hash: str, now: datetime) -> str | None:
    from sqlalchemy import select

    from ddi_ai.db.tables import AuthSession, RefreshToken

    stmt = (
        select(RefreshToken.session_id)
        .join(AuthSession, AuthSession.id == RefreshToken.session_id)
        .where(
            RefreshToken.token_hash == token_hash,
            RefreshToken.used_at.is_(None),
            RefreshToken.expires_at > now,
            AuthSession.revoked_at.is_(None),
        )
    )
    async with store._maker()() as session:  # noqa: SLF001 - same sessionmaker as the store
        sid = (await session.execute(stmt)).scalar_one_or_none()
    return None if sid is None else str(sid)


# ================================================================== audit


def access_audit_sink(state: Any) -> Callable[[AccessRefusal], Awaitable[None]]:
    """``DefaultDenyMiddleware(audit=...)`` sink resolved per refusal (see module docstring)."""
    sql_sink: Callable[[AccessRefusal], Awaitable[None]] | None = None

    async def sink(refusal: AccessRefusal) -> None:
        nonlocal sql_sink
        override = getattr(state, ACCESS_AUDIT_STATE_ATTR, None)
        if override is not None:
            result = override(refusal)
            if inspect.isawaitable(result):
                await result
            return
        if not getattr(state, SQL_WIRED_STATE_ATTR, False):
            log_refusal(refusal)
            return
        if sql_sink is None:
            from ddi_ai.db.session import get_async_sessionmaker
            from ddi_ai.security.audit import AuditLog

            sql_sink = AuditLog().access_refusal_sink(get_async_sessionmaker())
        await sql_sink(refusal)

    return sink


# ================================================================== anomaly detection


def anomaly_detector(state: Any, config: AppConfig, *, client: Any = None) -> Any:
    """The app's one :class:`~ddi_ai.security.anomaly.AnomalyDetector` (``app.state.anomaly_detector``).

    Built on first call over Redis (``client`` when given, else ``redis.url``; the
    beat worker reads the same counters) and kept on ``state``; a preset value is
    returned as is. ``None`` when it cannot be built: every hook is optional.
    """
    existing = getattr(state, "anomaly_detector", None)
    if existing is not None:
        return existing
    try:
        from ddi_ai.security.anomaly import AnomalyDetector, RedisAnomalyStore

        store = RedisAnomalyStore(client=client) if client is not None else RedisAnomalyStore(url=config.redis.url)
        detector = AnomalyDetector.from_config(config, store)
    except Exception as exc:  # noqa: BLE001 - the app runs without anomaly counters
        logger.warning("anomaly detector unavailable (%s); security counters are off", type(exc).__name__)
        return None
    state.anomaly_detector = detector
    return detector


# ================================================================== startup


async def load_platform_envelope(sessionmaker: Callable[[], Any], kek: object, categories: tuple[str, ...]) -> Any:
    """Envelope with the stored DEKs of ``categories``; missing ones are created and stored.

    Raises ``KeyUnavailableError`` for a missing/short KEK and ``DecryptionError``
    when a stored DEK does not unwrap (wrong KEK: fail closed at startup).
    """
    from sqlalchemy import select
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from ddi_ai.db.tables import EncryptionKey
    from ddi_ai.security.crypto import Envelope

    keys = EncryptionKey.__table__

    async def stored() -> dict[str, bytes]:
        async with sessionmaker() as session:
            rows = (
                await session.execute(
                    select(keys.c.category, keys.c.wrapped_dek).where(keys.c.category.in_(categories))
                )
            ).all()
        return {row[0]: bytes(row[1]) for row in rows}

    envelope = Envelope(kek, await stored())
    missing = [c for c in categories if not envelope.has_data_key(c)]
    if not missing:
        return envelope
    async with sessionmaker() as session:
        for category in missing:
            wrapped = envelope.create_data_key(category)
            await session.execute(
                pg_insert(keys)
                .values(category=category, wrapped_dek=wrapped, kek_version=envelope.kek_version)
                .on_conflict_do_nothing(index_elements=[keys.c.category])
            )
        await session.commit()
    logger.info("created data keys: %s", ", ".join(missing))
    return Envelope(kek, await stored())  # another process may have stored its key first


async def _wire_auth(state: Any, config: AppConfig) -> Any:
    """Build and install the store-backed keyring and AuthService; returns the Envelope."""
    import redis as redis_lib

    from ddi_ai.accounts.breach import BreachChecker
    from ddi_ai.accounts.jwt_keys import JWT_KEY_CATEGORY, JwtKeyring, JwtKeyringError, SqlJwtKeyStore
    from ddi_ai.accounts.lockout import RedisLockout
    from ddi_ai.accounts.mfa import (
        MFA_CATEGORY,
        Argon2Hasher,
        MfaService,
        RedisMfaChallengeStore,
        SqlMfaStore,
        default_issuer,
    )
    from ddi_ai.accounts.service import (
        EMAIL_CATEGORY,
        PROFILE_CATEGORY,
        AuthService,
        SqlAccountStore,
        current_legal_versions,
    )
    from ddi_ai.accounts.sessions import RedisRevocationPublisher, SessionManager, SqlSessionStore
    from ddi_ai.accounts.tokens import AuthTokens, SqlAuthTokenStore
    from ddi_ai.db.session import get_async_sessionmaker
    from ddi_ai.security.audit import AuditLog
    from ddi_ai.security.ratelimit import RedisRateLimiter
    from ddi_ai.workers.auth_mail import CeleryMailQueue

    kek = _strong(config.secrets.ddi_data_kek)
    if kek is None:
        raise RuntimeError("DDI_DATA_KEK is not set; accounts cannot be encrypted")
    maker = get_async_sessionmaker()
    envelope = await load_platform_envelope(
        maker, kek, (EMAIL_CATEGORY, PROFILE_CATEGORY, MFA_CATEGORY, JWT_KEY_CATEGORY)
    )

    tokens = state.tokens
    try:
        keyring = await JwtKeyring.load(
            SqlJwtKeyStore(maker), envelope, seed_secret=_strong(config.secrets.jwt_secret),
            access_ttl=tokens.access_ttl,
        )
    except JwtKeyringError:
        if config.profile == "prod":
            raise
        logger.warning("no stored JWT key and no JWT_SECRET; keeping the ephemeral in-memory key")
        keyring = tokens.keyring
    tokens.keyring = keyring  # the Gate verifies through this TokenService

    client = redis_lib.Redis.from_url(config.redis.url, socket_timeout=0.5, socket_connect_timeout=0.5)
    audit_log = AuditLog()

    async def audit(entry: Any) -> None:
        async with maker() as session, session.begin():
            await audit_log.append(session, entry)

    detector = anomaly_detector(state, config, client=client)
    sessions = SessionManager.from_config(
        SqlSessionStore(maker), keyring, config, publisher=RedisRevocationPublisher(client), audit=audit,
        on_reuse=None if detector is None else detector.on_reuse,
    )
    hasher = Argon2Hasher()
    holder: dict[str, AuthService] = {}

    async def on_mfa_security_event(user_id: Any, kind: str) -> None:
        service = holder.get("service")
        if service is not None:
            await service.on_mfa_security_event(user_id, kind)

    async def mfa_issuer() -> str:
        """Org-resolved Product_Name for the authenticator issuer and label (Req 4.1), read per enrolment."""
        from ddi_ai.api.routers.branding import branding_service_from_state

        service = branding_service_from_state(state)
        if service is None:  # no platform database, so no Org value: the Default_Branding name
            return await default_issuer()
        return (await service.org_names()).product_name

    mfa = MfaService(
        SqlMfaStore(maker), envelope, on_security_event=on_mfa_security_event, hasher=hasher,
        challenges=RedisMfaChallengeStore(client), issuer=mfa_issuer,
    )
    service = AuthService(
        SqlAccountStore(maker, audit_log=audit_log),
        hasher=hasher,
        tokens=AuthTokens.from_config(SqlAuthTokenStore(maker), config),
        sessions=sessions,
        mfa=mfa,
        lockout=RedisLockout.from_config(config, client),
        envelope=envelope,
        audit=audit,
        mail=CeleryMailQueue(),
        breach=BreachChecker.from_config(config),
        index_key=_secret_text(config.secrets.ddi_index_key),
        legal_versions=lambda: current_legal_versions(config),
        detector=detector,
    )
    holder["service"] = service

    state.auth_service = service
    state.session_manager = sessions
    if getattr(state, "auth_rate_limiter", None) is None:
        state.auth_rate_limiter = RedisRateLimiter(client)
    if getattr(state, "voice_audit", None) is None:
        state.voice_audit = audit
    if getattr(state, "course_audit", None) is None:  # course edits (ddi_ai.api.course_edits, C8)
        state.course_audit = audit
    if getattr(state, "preference_store", None) is None:  # /api/me/preferences (task 16.15)
        from ddi_ai.accounts.preferences import SqlPreferenceStore

        state.preference_store = SqlPreferenceStore(maker)
    if getattr(state, "display_name_store", None) is None:  # /api/me/shell, /api/me/display-name (luim 4.1)
        from ddi_ai.accounts.display_name import SqlDisplayNameStore

        state.display_name_store = SqlDisplayNameStore(maker, envelope)
    setattr(state, SQL_WIRED_STATE_ATTR, True)
    try:
        await _wire_admin(state, config, service, envelope, keyring, maker, audit_log, client)
    except Exception as exc:
        if config.profile == "prod":
            logger.error("admin wiring failed (%s); refusing to start", type(exc).__name__)
            raise
        logger.error("admin wiring failed (%s): Admin_Console routes answer 503", type(exc).__name__)
    return envelope


async def _wire_admin(
    state: Any, config: AppConfig, auth: Any, envelope: Any, keyring: Any, maker: Any, audit_log: Any, client: Any
) -> None:
    """Admin_Console services (paid-access task 11.7); values already set are kept.

    * ``admin_service`` - :class:`~ddi_ai.admin.service.AdminService` over the SQL Admin
      store, the AuthService (role changes, deactivation) and its account store, with
      audit-failure alerts through an :class:`~ddi_ai.security.alerts.AlertDispatcher`.
    * ``cap_limits`` - config caps plus Admin overrides (loaded now, best effort); also
      the limits of ``cap_service`` when this creates it, so cap changes apply at once.
    * ``alert_store``, ``audit_reader`` and ``jwt_keyring`` for the alert, Audit_Log
      and key-rotation routes.
    * ``cost_reports`` - :class:`~ddi_ai.billing.cost_report.StoredCostReports` over the
      reports the ``billing.monthly_cost_report`` beat job stores (task 10.8).
    """
    from ddi_ai.admin.service import AdminService, CapLimitsCache, SqlAdminStore
    from ddi_ai.billing.caps import CapLimits, CapService, SqlCostUsageStore
    from ddi_ai.security.alerts import AlertDispatcher, RedisOutOfBandQueue, SqlAlertStore
    from ddi_ai.security.audit import SqlAuditReader

    if getattr(state, "alert_store", None) is None:
        state.alert_store = SqlAlertStore(maker, audit_log=audit_log)
    if getattr(state, "audit_reader", None) is None:
        state.audit_reader = SqlAuditReader(maker, audit_log)
    if getattr(state, "jwt_keyring", None) is None:
        state.jwt_keyring = keyring
    if getattr(state, "cost_reports", None) is None:  # stored monthly cost reports (task 10.8)
        try:
            from ddi_ai.billing.cost_report import FileCostReportStore, StoredCostReports
            from ddi_ai.storage.files import get_storage

            state.cost_reports = StoredCostReports(FileCostReportStore(get_storage()))
        except Exception as exc:  # noqa: BLE001 - the cost report routes answer 503 without it
            logger.warning("cost reports unavailable (%s)", type(exc).__name__)
    if getattr(state, "admin_service", None) is not None:
        return
    store = SqlAdminStore(maker, audit=audit_log)
    caps = getattr(state, "cap_limits", None)
    if not isinstance(caps, CapLimitsCache):
        caps = CapLimitsCache(lambda: CapLimits.from_config(config))
        try:
            await caps.refresh(store)
        except Exception as exc:  # noqa: BLE001 - config values apply until the next refresh
            logger.warning("Admin cap overrides not loaded (%s); using configured caps", type(exc).__name__)
        state.cap_limits = caps
    alerts = AlertDispatcher(
        state.alert_store, out_of_band=RedisOutOfBandQueue(client=client), app_name=config.app.name
    )
    if getattr(state, "cap_service", None) is None:
        state.cap_service = CapService(SqlCostUsageStore(maker), caps, alerts=alerts)
    state.admin_service = AdminService(
        store,
        auth=auth,
        accounts=auth.accounts,
        envelope=envelope,
        caps=caps,
        index_key=_secret_text(config.secrets.ddi_index_key),
        alerts=alerts,
    )


async def _wire_billing(state: Any, config: AppConfig) -> None:
    """Billing services on ``app.state`` (paid-access task 9.14); values already set are kept.

    * ``billing_gateway`` - ``billing.provider`` (``fake`` / ``stripe`` with STRIPE_SECRET_KEY).
    * ``checkout_service`` - valid Plans from config over the SQL purchase, subscription,
      Entitlement and Catalogue stores.
    * ``billing_customers`` - portal customer ids from ``purchases.customer_ct``.
    * ``webhook_service`` - only when STRIPE_WEBHOOK_SECRET is set (the webhook answers 503
      otherwise); events are encrypted under the ``billing`` data key and queued on Celery.
    """
    from ddi_ai.billing.checkout import CheckoutService, SqlCatalogue, SqlPurchaseStore, SqlSubscriptionSource
    from ddi_ai.billing.entitlements import SqlEntitlementSource
    from ddi_ai.billing.portal import SqlCustomerLookup
    from ddi_ai.billing.stripe_client import build_gateway
    from ddi_ai.billing.webhooks import (
        PAYLOAD_KEY_CATEGORY,
        PROVIDER_ID_KEY_CATEGORY,
        SqlWebhookStore,
        WebhookService,
        celery_enqueue,
    )
    from ddi_ai.db.session import get_async_sessionmaker

    maker = get_async_sessionmaker()
    gateway = getattr(state, "billing_gateway", None)
    if gateway is None:
        try:
            gateway = build_gateway(config.billing.provider, _secret_text(config.secrets.stripe_secret_key))
        except ValueError as exc:  # e.g. provider stripe without STRIPE_SECRET_KEY
            if config.profile == "prod":
                raise
            logger.warning("billing gateway unavailable (%s): checkout and portal answer 503", exc)
        state.billing_gateway = gateway
    if gateway is not None and getattr(state, "checkout_service", None) is None:
        state.checkout_service = CheckoutService.from_config(
            config,
            gateway=gateway,
            purchases=SqlPurchaseStore(maker),
            subscriptions=SqlSubscriptionSource(maker),
            entitlements=SqlEntitlementSource(maker),
            catalogue=SqlCatalogue(maker),
        )
    if getattr(state, "program_runs", None) is None or getattr(state, "program_meter", None) is None:
        from ddi_ai.billing.program_runs import wire_program_runs

        wire_program_runs(state, config, maker)  # Program_Builder metering (task 10.7)

    needs_customers = getattr(state, "billing_customers", None) is None
    needs_webhooks = getattr(state, "webhook_service", None) is None
    if not (needs_customers or needs_webhooks):
        return
    kek = _strong(config.secrets.ddi_data_kek)
    if kek is None:
        raise RuntimeError("DDI_DATA_KEK is not set; billing data cannot be encrypted")
    envelope = await load_platform_envelope(maker, kek, (PAYLOAD_KEY_CATEGORY, PROVIDER_ID_KEY_CATEGORY))
    if needs_customers:
        state.billing_customers = SqlCustomerLookup(envelope, maker, category=PROVIDER_ID_KEY_CATEGORY)
    if needs_webhooks:
        if _secret_text(config.secrets.stripe_webhook_secret) is None:
            if config.profile == "prod":
                raise RuntimeError("STRIPE_WEBHOOK_SECRET is not set; payment webhooks cannot be verified")
            logger.warning("no STRIPE_WEBHOOK_SECRET: the payment webhook answers 503 (profile %s)", config.profile)
            return
        state.webhook_service = WebhookService.from_config(
            config, store=SqlWebhookStore(maker), envelope=envelope, enqueue=celery_enqueue(),
            detector=anomaly_detector(state, config),
        )


def _wire_reauth(state: Any, config: AppConfig) -> None:
    """Privacy re-auth (paid-access task 13.1): ``app.state.reauth_service`` and ``reauth_checker``.

    Claims live in Redis (:class:`~ddi_ai.privacy.reauth.RedisReauthStore`); the service reuses
    the Auth_Service's accounts, hasher, MFA, lockout and audit sink. Values already set are kept.
    """
    from ddi_ai.accounts.service import AuthService
    from ddi_ai.privacy.reauth import ReauthService, RedisReauthStore

    if getattr(state, "reauth_service", None) is None:
        service = getattr(state, "auth_service", None)
        if not isinstance(service, AuthService):
            logger.warning("no auth service: privacy re-auth answers 503")
            return
        state.reauth_service = ReauthService.from_auth_service(service, RedisReauthStore(url=config.redis.url))
    if getattr(state, "reauth_checker", None) is None:
        state.reauth_checker = state.reauth_service.checker()


async def _wire_privacy(state: Any, config: AppConfig) -> None:
    """Privacy_Service routes (paid-access task 13.7); values already set are kept.

    * ``export_service`` - :class:`~ddi_ai.privacy.export.ExportService` over the SQL
      request store and data source; requests are queued on Celery
      (:class:`~ddi_ai.privacy.export.CeleryExportQueue`), the worker builds and mails.
    * ``deletion_service`` - :class:`~ddi_ai.privacy.deletion.DeletionService` over the
      SQL stores; the API only starts requests (Security_Event through the AuthService),
      the step runner runs in the worker (task 13.8).

    ``legal_service`` is the Gate's ``terms`` source (:func:`build_gate`), picked up by
    :func:`ddi_ai.api.routers.legal.legal_service_from_state`.
    """
    from ddi_ai.branding.names import org_product_name

    from ddi_ai.accounts.service import AuthService
    from ddi_ai.db.session import get_async_sessionmaker
    from ddi_ai.privacy.deletion import DeletionService, SqlAccountData, SqlDeletionStore
    from ddi_ai.privacy.export import (
        ENVELOPE_CATEGORIES,
        CeleryExportQueue,
        ExportService,
        SqlExportDataSource,
        SqlExportRequestStore,
    )
    from ddi_ai.security.audit import AuditLog
    from ddi_ai.storage.files import get_storage

    need_export = getattr(state, "export_service", None) is None
    need_deletion = getattr(state, "deletion_service", None) is None
    if not (need_export or need_deletion):
        return
    kek = _strong(config.secrets.ddi_data_kek)
    if kek is None:
        raise RuntimeError("DDI_DATA_KEK is not set; privacy exports cannot be encrypted")
    maker = get_async_sessionmaker()
    envelope = await load_platform_envelope(maker, kek, ENVELOPE_CATEGORIES)
    audit_log = AuditLog()

    async def audit(entry: Any) -> None:
        async with maker() as session, session.begin():
            await audit_log.append(session, entry)

    if need_export:
        state.export_service = ExportService(
            SqlExportRequestStore(maker),
            SqlExportDataSource(maker),
            get_storage(),
            envelope,
            audit=audit,
            queue=CeleryExportQueue(),
            detector=anomaly_detector(state, config),
            app_name=config.app.name,
            product_name=org_product_name(lambda: state.branding_service),
        )
    if need_deletion:
        auth = getattr(state, "auth_service", None)
        if not isinstance(auth, AuthService):
            logger.warning("no auth service: account deletion answers 503")
            return
        state.deletion_service = DeletionService(
            SqlDeletionStore(maker, audit_log=audit_log),
            SqlAccountData(envelope, maker),
            security_event=auth.security_event,
            app_name=config.app.name,
            product_name=org_product_name(lambda: state.branding_service),
        )


async def _wire_assistant(state: Any, config: AppConfig) -> None:
    """Assistant services on ``app.state`` (paid-access task 14.9); values already set are kept.

    * ``assistant_service`` - KB (indexed into ``documents`` best-effort; searched lexically
      in memory, with no embedding call, when ``rag.enabled`` is false or the embedding key
      is missing, logged once at WARNING), SQL account
      summary, guard seeded with every configured secret value, Redis rate limiter,
      ``cost_usage`` caps (``app.state.cap_service`` when set) and the LLMClient adapter.
    * ``assistant_conversations`` - encrypted conversation log (``assistant`` data key),
      the read protocol for Admin routes.
    * ``support_handoff`` - Support_Handoff form store (``support`` data key).
    """
    import redis as redis_lib

    from ddi_ai.assistant.context import ContextBuilder, SqlAccountSource
    from ddi_ai.assistant.guard import AssistantGuard
    from ddi_ai.assistant.handoff import SUPPORT_CATEGORY, SqlSupportStore, SupportHandoff
    from ddi_ai.assistant.kb import index_knowledge_base, load_knowledge_base
    from ddi_ai.assistant.lexical_store import LexicalKBStore, lexical_fallback_reason
    from ddi_ai.assistant.service import (
        ASSISTANT_CATEGORY,
        AssistantService,
        ConversationLog,
        LLMClientAssistant,
        RateLimits,
        SqlConversationStore,
        assistant_secret_values,
        ip_blind_indexer,
    )
    from ddi_ai.billing.caps import CapLimits, CapService, SqlCostUsageStore
    from ddi_ai.db.session import get_async_sessionmaker
    from ddi_ai.rag.retriever import build_chunker, build_embedder
    from ddi_ai.rag.store import PgVectorRAGStore, make_reranker
    from ddi_ai.security.ratelimit import RedisRateLimiter

    if getattr(state, "assistant_service", None) is not None:
        return
    kek = _strong(config.secrets.ddi_data_kek)
    if kek is None:
        raise RuntimeError("DDI_DATA_KEK is not set; assistant conversations cannot be encrypted")
    index_key = _strong(config.secrets.ddi_index_key)
    if index_key is None:
        if config.profile == "prod":
            raise RuntimeError("DDI_INDEX_KEY is not set; anonymous assistant caps need it")
        logger.warning("no DDI_INDEX_KEY: anonymous assistant caps use an ephemeral key (profile %s)", config.profile)
        index_key = secrets.token_hex(32)

    maker = get_async_sessionmaker()
    envelope = await load_platform_envelope(maker, kek, (ASSISTANT_CATEGORY, SUPPORT_CATEGORY))
    kb = load_knowledge_base(config)
    store: Any
    degraded = lexical_fallback_reason(config)
    if degraded is not None:
        # No embedding call and no database: BM25 over the KB chunks in memory (bugfix C7, Req 2.30).
        store = LexicalKBStore.from_knowledge_base(kb, build_chunker(config))
        logger.warning(
            "assistant: Knowledge_Base search is lexical (%s); %d chunk(s) in memory, no embeddings",
            degraded, len(store),
        )
    else:
        store = PgVectorRAGStore(
            build_embedder(config),
            maker,
            reranker=make_reranker(config.rag.reranker, config.rag.cross_encoder_model),
            candidate_multiplier=config.rag.candidate_multiplier,
        )
        try:
            await index_knowledge_base(store, kb, build_chunker(config))
        except Exception as exc:  # noqa: BLE001 - search still works on what is already indexed
            logger.warning("Knowledge_Base indexing failed (%s); using the stored index", type(exc).__name__)

    accounts = SqlAccountSource(maker)
    caps = getattr(state, "cap_service", None)
    if caps is None:
        caps = CapService(SqlCostUsageStore(maker), lambda: CapLimits.from_config(config))
        state.cap_service = caps
    client = redis_lib.Redis.from_url(config.redis.url, socket_timeout=0.5, socket_connect_timeout=0.5)
    limiter = RedisRateLimiter(client)
    conversations = ConversationLog(SqlConversationStore(maker), envelope)
    state.assistant_service = AssistantService(
        guard=AssistantGuard.from_config(config, kb, secrets=assistant_secret_values(config)),
        context=ContextBuilder(store=store, kb=kb, credits=accounts, entitlements=accounts, courses=accounts),
        llm=LLMClientAssistant(config),
        limiter=limiter,
        caps=caps,
        conversations=conversations,
        ip_hasher=ip_blind_indexer(index_key),
        rate_limits=RateLimits.from_config(config),
        # Org-resolved Product_Name and Assistant_Name, read per message (Req 4.6, 4.7, 18.4).
        names=lambda: state.branding_service.org_names(),
    )
    if getattr(state, "assistant_conversations", None) is None:
        state.assistant_conversations = conversations
    if getattr(state, "support_handoff", None) is None and config.assistant.support.form_enabled:
        state.support_handoff = SupportHandoff(SqlSupportStore(maker), envelope, conversations, limiter=limiter)


async def _wire_branding(state: Any, config: AppConfig) -> None:
    """Branding_Service on ``app.state.branding_service`` (luim task 3.2); a preset value is kept.

    Built over :class:`~ddi_ai.branding.store.SqlBrandingStore` (Audit_Log entries in the
    write's transaction), the private file storage and the Default_Branding that
    ``create_app`` loaded (``app.state.default_branding``). Admin alerts go through
    ``app.state.alert_store`` when the Admin wiring set it. Once the platform database is
    wired, stored Org colours are checked against the current Default_Branding: fields that
    fail resolve from the Default_Branding, an error is logged and an ``admin_alerts`` row is
    raised (design "Error Handling", startup).
    """
    from ddi_ai.branding.service import BrandingService
    from ddi_ai.branding.store import SqlBrandingStore
    from ddi_ai.db.session import get_async_sessionmaker
    from ddi_ai.security.audit import AuditLog
    from ddi_ai.storage.files import get_storage

    service = getattr(state, "branding_service", None)
    if service is None:
        alerts = None
        alert_store = getattr(state, "alert_store", None)
        if alert_store is not None:
            from ddi_ai.security.alerts import AlertDispatcher

            alerts = AlertDispatcher(alert_store, app_name=config.app.name)
        service = BrandingService.from_config(
            config,
            SqlBrandingStore(get_async_sessionmaker(), audit_log=AuditLog()),
            default=getattr(state, "default_branding", None),
            storage=get_storage(),
            alerts=alerts,
        )
        state.branding_service = service
    if getattr(state, SQL_WIRED_STATE_ATTR, False):
        await service.check_default_compatibility()


RUN_HOURS_TTL_S = 60.0


class FirstRunHours:
    """``slug -> params.hours`` of the course's first run (the course card length fallback).

    Blocking (the Learning_Catalog calls it from a worker thread). The whole map is rebuilt
    from the run store at most once per ``ttl_s``; a failing store gives an empty map for that
    period, so cards omit the length instead of every request waiting on the store.
    """

    def __init__(self, state_manager: Any, *, ttl_s: float = RUN_HOURS_TTL_S, monotonic: Any = None) -> None:
        import threading
        import time

        self.state_manager = state_manager
        self.ttl_s = ttl_s
        self._monotonic = monotonic or time.monotonic
        self._lock = threading.Lock()
        self._loaded_at: float | None = None
        self._hours: dict[str, object] = {}

    def _build(self) -> dict[str, object]:
        from ddi_ai.api.routers.runs import course_slug_of

        first: dict[str, Any] = {}
        for run_id in self.state_manager.list_run_ids():
            loaded = self.state_manager.load(run_id)
            if loaded is None:
                continue
            run = loaded[0]
            slug = course_slug_of(run)
            if slug is None:
                continue
            current = first.get(slug)
            if current is None or run.created_at < current.created_at:
                first[slug] = run
        return {slug: run.params.get("hours") for slug, run in first.items()}

    def __call__(self, slug: str) -> object:
        with self._lock:
            now = self._monotonic()
            if self._loaded_at is None or now - self._loaded_at >= self.ttl_s:
                try:
                    self._hours = self._build()
                except Exception as exc:  # noqa: BLE001 - the card omits the length (Req 12.6)
                    logger.warning("run hours lookup failed (%s); course cards omit the length", type(exc).__name__)
                    self._hours = {}
                self._loaded_at = now
            return self._hours.get(slug)


async def _wire_learning(state: Any, config: AppConfig) -> None:
    """Learning_Service on ``app.state.learning_service`` (luim task 5.7); a preset value is kept.

    Built over :class:`~ddi_ai.learning.store.SqlLearningStore`, a
    :class:`~ddi_ai.learning.catalog.LearningCatalog` (the Catalogue service of
    ``/api/me/courses``, the private file storage, and the first run's ``params.hours`` as the
    card length fallback), the ``profile`` data key for Milestone_Text, the Branding_Service
    (Org-resolved names and ``milestone_default``) and the Display_Name store for
    Certificates. Without a Branding_Service the learning routes answer 503.
    """
    from ddi_ai.api.routers.catalogue import catalogue_service_from_state
    from ddi_ai.api.routers.me import display_name_store_from_state
    from ddi_ai.branding.service import BrandingService
    from ddi_ai.db.session import get_async_sessionmaker
    from ddi_ai.learning.catalog import LearningCatalog
    from ddi_ai.learning.service import PROFILE_CATEGORY, LearningService
    from ddi_ai.learning.store import SqlLearningStore
    from ddi_ai.orchestrator.state_manager import RedisStateManager
    from ddi_ai.storage.files import get_storage

    if getattr(state, "learning_service", None) is not None:
        return
    branding = getattr(state, "branding_service", None)
    if not isinstance(branding, BrandingService):
        raise RuntimeError("no branding service; learning records need the Org-resolved branding")
    kek = _strong(config.secrets.ddi_data_kek)
    if kek is None:
        raise RuntimeError("DDI_DATA_KEK is not set; milestone texts cannot be encrypted")
    maker = get_async_sessionmaker()
    envelope = await load_platform_envelope(maker, kek, (PROFILE_CATEGORY,))
    catalog = LearningCatalog(
        catalogue_service_from_state(state),
        get_storage(),
        run_hours=FirstRunHours(RedisStateManager(url=config.redis.url)),
    )
    state.learning_service = LearningService(
        SqlLearningStore(maker),
        catalog,
        envelope,
        branding=branding,
        display_names=display_name_store_from_state(state),
    )


async def startup(app: Any, config: AppConfig) -> None:
    """Lifespan startup: log redaction, platform services, bootstrap Admin (see module docstring)."""
    from ddi_ai.accounts.bootstrap import run_startup_bootstrap
    from ddi_ai.security.redactor import install_redacting_filter

    install_redacting_filter()  # again: the server may have added handlers since the app was built
    state = app.state
    envelope = None
    if uses_platform_sql(config) and getattr(state, "auth_service", None) is None:
        try:
            envelope = await _wire_auth(state, config)
        except Exception as exc:
            if config.profile == "prod":
                logger.error("auth wiring failed (%s); refusing to start", type(exc).__name__)
                raise
            logger.error(
                "auth wiring failed (%s): sign-in and account routes answer 503 until it works", type(exc).__name__
            )
    if uses_platform_sql(config):
        try:
            await _wire_branding(state, config)  # luim task 3.2
        except Exception as exc:
            if config.profile == "prod":
                logger.error("branding wiring failed (%s); refusing to start", type(exc).__name__)
                raise
            logger.error("branding wiring failed (%s): branding routes answer 503", type(exc).__name__)
    if uses_platform_sql(config):
        try:
            await _wire_learning(state, config)  # luim task 5.7
        except Exception as exc:
            if config.profile == "prod":
                logger.error("learning wiring failed (%s); refusing to start", type(exc).__name__)
                raise
            logger.error("learning wiring failed (%s): learning and search routes answer 503", type(exc).__name__)
    if uses_platform_sql(config):
        try:
            _wire_reauth(state, config)  # paid-access task 13.1
        except Exception as exc:
            if config.profile == "prod":
                logger.error("re-auth wiring failed (%s); refusing to start", type(exc).__name__)
                raise
            logger.error("re-auth wiring failed (%s): re-auth answers 503 until it works", type(exc).__name__)
    if uses_platform_sql(config):
        try:
            await _wire_privacy(state, config)  # paid-access task 13.7
        except Exception as exc:
            if config.profile == "prod":
                logger.error("privacy wiring failed (%s); refusing to start", type(exc).__name__)
                raise
            logger.error("privacy wiring failed (%s): export and deletion answer 503", type(exc).__name__)
    if uses_platform_sql(config):
        try:
            await _wire_billing(state, config)
        except Exception as exc:
            if config.profile == "prod":
                logger.error("billing wiring failed (%s); refusing to start", type(exc).__name__)
                raise
            logger.error("billing wiring failed (%s): billing routes answer 503 until it works", type(exc).__name__)
    if uses_platform_sql(config) and config.assistant.enabled:
        try:
            await _wire_assistant(state, config)  # paid-access task 14.9
        except Exception as exc:
            if config.profile == "prod":
                logger.error("assistant wiring failed (%s); refusing to start", type(exc).__name__)
                raise
            logger.error("assistant wiring failed (%s): assistant routes answer 503", type(exc).__name__)
    try:
        if envelope is not None:
            await run_startup_bootstrap(config, envelope=envelope)
        elif uses_platform_sql(config):
            await run_startup_bootstrap(config)
    except Exception as exc:  # noqa: BLE001 - bootstrap is optional; never stop the API for it
        logger.error("bootstrap admin failed (%s)", type(exc).__name__)


__all__ = [
    "ACCESS_AUDIT_STATE_ATTR",
    "SQL_WIRED_STATE_ATTR",
    "access_audit_sink",
    "anomaly_detector",
    "build_gate",
    "csrf_key_from_config",
    "dev_subject",
    "load_platform_envelope",
    "session_resolver",
    "startup",
    "uses_platform_sql",
]
