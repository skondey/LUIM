"""Billing: purchases, subscriptions, entitlements, Credit_Ledger, webhooks, catalogue, metering (Req 8-11, 13.1).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-01 10:20:00.000000

* ``credit_ledger`` is append-only (Req 11.9, 13.1). A trigger rejects UPDATE
  and TRUNCATE, allows DELETE only while ``ddi.ledger_erase = on`` (account
  deletion; also covers the ON DELETE CASCADE from ``users``), and on INSERT
  checks that ``reservation_id`` names a ``reserve`` row of the same user.
  ``amount <> 0``; only ``adjust`` may be negative.
* ``purchases.user_id`` is ON DELETE RESTRICT: payment records are moved to
  ``pseudonym_financial`` (migration 0008) before an account row is deleted.
* ``billing_review.event_id`` is ON DELETE RESTRICT so the webhook-id retention
  purge cannot drop an event that is still listed for Admin review.

Like ``ddi.audit_purge``, any role can set ``ddi.ledger_erase``; it guards
against accidental changes and is not an access boundary.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0007'
down_revision: str | Sequence[str] | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CREDIT_LEDGER_GUARD = """
CREATE FUNCTION credit_ledger_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    r_user uuid;
    r_kind varchar;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.reservation_id IS NOT NULL THEN
            SELECT l.user_id, l.kind INTO r_user, r_kind FROM credit_ledger AS l WHERE l.id = NEW.reservation_id;
            IF r_kind IS DISTINCT FROM 'reserve' OR r_user IS DISTINCT FROM NEW.user_id THEN
                RAISE EXCEPTION 'credit_ledger: reservation_id % is not a reservation of this user', NEW.reservation_id
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP = 'DELETE' AND current_setting('ddi.ledger_erase', true) = 'on' THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'credit_ledger is append-only: % rejected', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$
"""


def _created_at() -> sa.Column:
    return sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False)


def _updated_at() -> sa.Column:
    return sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False)


def _uuid_pk() -> sa.Column:
    return sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False)


def _user_fk(table: str, ondelete: str = 'CASCADE') -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ['user_id'], ['users.id'], name=op.f(f'fk_{table}_user_id_users'), ondelete=ondelete,
    )


def upgrade() -> None:
    # --- purchases / subscriptions ----------------------------------------------
    op.create_table(
        'purchases',
        _uuid_pk(),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('plan_id', sa.String(length=255), nullable=False),
        sa.Column('plan_type', sa.String(length=16), nullable=False),
        sa.Column('amount', sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column('currency', sa.CHAR(length=3), nullable=False),
        sa.Column('checkout_session_id', sa.String(length=255), nullable=True),
        sa.Column('customer_ct', sa.LargeBinary(), nullable=True),
        sa.Column('subscription_ct', sa.LargeBinary(), nullable=True),
        sa.Column('status', sa.String(length=16), server_default='pending', nullable=False),
        sa.Column('credits_granted', sa.Integer(), server_default='0', nullable=False),
        _created_at(),
        _updated_at(),
        sa.CheckConstraint(
            "plan_type IN ('course', 'subscription', 'credit_pack')", name=op.f('ck_purchases_plan_type'),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'paid', 'failed', 'expired', 'cancelled', 'refunded', 'disputed')",
            name=op.f('ck_purchases_status'),
        ),
        sa.CheckConstraint('amount > 0', name=op.f('ck_purchases_amount_positive')),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f('ck_purchases_currency_iso4217')),
        sa.CheckConstraint('credits_granted >= 0', name=op.f('ck_purchases_credits_granted_non_negative')),
        _user_fk('purchases', ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_purchases')),
        sa.UniqueConstraint('checkout_session_id', name=op.f('uq_purchases_checkout_session_id')),
    )
    op.create_index(op.f('ix_purchases_user_id'), 'purchases', ['user_id'], unique=False)

    op.create_table(
        'subscriptions',
        _uuid_pk(),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('stripe_sub_hmac', sa.CHAR(length=64), nullable=False),
        sa.Column('plan_id', sa.String(length=255), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('current_period_end', sa.DateTime(timezone=True), nullable=True),
        sa.Column('cancel_at_period_end', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('last_event_created', sa.DateTime(timezone=True), nullable=False),
        _created_at(),
        _updated_at(),
        _user_fk('subscriptions'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_subscriptions')),
        sa.UniqueConstraint('stripe_sub_hmac', name=op.f('uq_subscriptions_stripe_sub_hmac')),
    )
    op.create_index(op.f('ix_subscriptions_user_id'), 'subscriptions', ['user_id'], unique=False)

    # --- entitlements ------------------------------------------------------------
    op.create_table(
        'entitlements',
        _uuid_pk(),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('scope_kind', sa.String(length=32), nullable=False),
        sa.Column('scope_ref', sa.String(length=255), nullable=True),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('source_ref', sa.UUID(), nullable=True),
        sa.Column('status', sa.String(length=16), server_default='active', nullable=False),
        sa.Column('valid_from', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('valid_until', sa.DateTime(timezone=True), nullable=True),
        _created_at(),
        _updated_at(),
        sa.CheckConstraint(
            "scope_kind IN ('course', 'all_catalogue', 'program_builder')", name=op.f('ck_entitlements_scope_kind'),
        ),
        sa.CheckConstraint(
            "source IN ('purchase', 'subscription', 'admin_grant')", name=op.f('ck_entitlements_source'),
        ),
        sa.CheckConstraint("status IN ('active', 'expired', 'revoked')", name=op.f('ck_entitlements_status')),
        sa.CheckConstraint("(scope_kind = 'course') = (scope_ref IS NOT NULL)", name=op.f('ck_entitlements_scope_ref')),
        sa.CheckConstraint(
            "source = 'admin_grant' OR source_ref IS NOT NULL", name=op.f('ck_entitlements_source_ref'),
        ),
        sa.CheckConstraint(
            'valid_until IS NULL OR valid_until > valid_from', name=op.f('ck_entitlements_validity_window'),
        ),
        _user_fk('entitlements'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_entitlements')),
    )
    op.create_index('ix_entitlements_user_id_status', 'entitlements', ['user_id', 'status'], unique=False)

    # --- credit_accounts / credit_ledger ------------------------------------------
    op.create_table(
        'credit_accounts',
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('available', sa.BigInteger(), server_default='0', nullable=False),
        _updated_at(),
        _user_fk('credit_accounts'),
        sa.PrimaryKeyConstraint('user_id', name=op.f('pk_credit_accounts')),
    )

    op.create_table(
        'credit_ledger',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('amount', sa.BigInteger(), nullable=False),
        sa.Column('reservation_id', sa.BigInteger(), nullable=True),
        sa.Column('purchase_id', sa.UUID(), nullable=True),
        sa.Column('run_id', sa.UUID(), nullable=True),
        sa.Column('actor_id', sa.String(length=64), nullable=False),
        sa.Column('reason', sa.String(length=500), nullable=True),
        _created_at(),
        sa.CheckConstraint(
            "kind IN ('grant', 'reserve', 'debit', 'release', 'reversal', 'adjust')",
            name=op.f('ck_credit_ledger_kind'),
        ),
        sa.CheckConstraint('amount <> 0', name=op.f('ck_credit_ledger_amount_non_zero')),
        sa.CheckConstraint("kind = 'adjust' OR amount > 0", name=op.f('ck_credit_ledger_amount_sign')),
        sa.CheckConstraint(
            "(kind IN ('debit', 'release')) = (reservation_id IS NOT NULL)",
            name=op.f('ck_credit_ledger_reservation_link'),
        ),
        sa.CheckConstraint("kind <> 'adjust' OR reason IS NOT NULL", name=op.f('ck_credit_ledger_adjust_reason')),
        sa.ForeignKeyConstraint(
            ['reservation_id'], ['credit_ledger.id'], name=op.f('fk_credit_ledger_reservation_id_credit_ledger'),
        ),
        _user_fk('credit_ledger'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_credit_ledger')),
    )
    op.create_index(op.f('ix_credit_ledger_user_id'), 'credit_ledger', ['user_id'], unique=False)
    op.create_index(op.f('ix_credit_ledger_reservation_id'), 'credit_ledger', ['reservation_id'], unique=False)
    op.create_index(op.f('ix_credit_ledger_purchase_id'), 'credit_ledger', ['purchase_id'], unique=False)

    op.execute(_CREDIT_LEDGER_GUARD)
    op.execute(
        'CREATE TRIGGER credit_ledger_guard BEFORE INSERT OR UPDATE OR DELETE ON credit_ledger '
        'FOR EACH ROW EXECUTE FUNCTION credit_ledger_guard()'
    )
    op.execute(
        'CREATE TRIGGER credit_ledger_no_truncate BEFORE TRUNCATE ON credit_ledger '
        'FOR EACH STATEMENT EXECUTE FUNCTION credit_ledger_guard()'
    )

    # --- webhook_events / billing_review -------------------------------------------
    op.create_table(
        'webhook_events',
        sa.Column('event_id', sa.String(length=255), nullable=False),
        sa.Column('type', sa.String(length=128), nullable=False),
        sa.Column('created', sa.DateTime(timezone=True), nullable=False),
        sa.Column('received_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('payload_ct', sa.LargeBinary(), nullable=False),
        sa.Column('processed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.CheckConstraint('attempts >= 0', name=op.f('ck_webhook_events_attempts_non_negative')),
        sa.PrimaryKeyConstraint('event_id', name=op.f('pk_webhook_events')),
    )
    op.create_index(op.f('ix_webhook_events_processed_at'), 'webhook_events', ['processed_at'], unique=False)

    op.create_table(
        'billing_review',
        _uuid_pk(),
        sa.Column('event_id', sa.String(length=255), nullable=False),
        sa.Column('unmatched_ref', sa.String(length=255), nullable=False),
        _created_at(),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ['event_id'], ['webhook_events.event_id'],
            name=op.f('fk_billing_review_event_id_webhook_events'), ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_billing_review')),
        sa.UniqueConstraint('event_id', name=op.f('uq_billing_review_event_id')),
    )

    # --- course_listings / program_runs_billing / cost_usage ------------------------
    op.create_table(
        'course_listings',
        sa.Column('slug', sa.String(length=255), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('owner_user_id', sa.UUID(), nullable=True),
        sa.Column('for_sale', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('preview_lessons', postgresql.JSONB(astext_type=sa.Text()),
                  server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('updated_by', sa.String(length=64), nullable=True),
        _updated_at(),
        sa.CheckConstraint("kind IN ('catalogue', 'custom')", name=op.f('ck_course_listings_kind')),
        sa.CheckConstraint("(kind = 'custom') = (owner_user_id IS NOT NULL)", name=op.f('ck_course_listings_owner')),
        sa.CheckConstraint("kind = 'catalogue' OR NOT for_sale", name=op.f('ck_course_listings_custom_not_for_sale')),
        sa.ForeignKeyConstraint(
            ['owner_user_id'], ['users.id'], name=op.f('fk_course_listings_owner_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('slug', name=op.f('pk_course_listings')),
    )
    op.create_index(op.f('ix_course_listings_owner_user_id'), 'course_listings', ['owner_user_id'], unique=False)

    op.create_table(
        'program_runs_billing',
        sa.Column('run_id', sa.UUID(), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('reservation_ids', postgresql.ARRAY(sa.BigInteger()),
                  server_default=sa.text("'{}'::bigint[]"), nullable=False),
        sa.Column('estimate_usd', sa.Numeric(precision=12, scale=6), nullable=False),
        sa.Column('actual_usd', sa.Numeric(precision=12, scale=6), server_default=sa.text('0'), nullable=False),
        sa.Column('state', sa.String(length=16), server_default='reserved', nullable=False),
        sa.Column('paused_at', sa.DateTime(timezone=True), nullable=True),
        _created_at(),
        _updated_at(),
        sa.CheckConstraint(
            "state IN ('reserved', 'paused', 'settled')", name=op.f('ck_program_runs_billing_state'),
        ),
        sa.CheckConstraint('estimate_usd >= 0', name=op.f('ck_program_runs_billing_estimate_non_negative')),
        sa.CheckConstraint('actual_usd >= 0', name=op.f('ck_program_runs_billing_actual_non_negative')),
        sa.ForeignKeyConstraint(
            ['run_id'], ['generation_runs.id'],
            name=op.f('fk_program_runs_billing_run_id_generation_runs'), ondelete='CASCADE',
        ),
        _user_fk('program_runs_billing'),
        sa.PrimaryKeyConstraint('run_id', name=op.f('pk_program_runs_billing')),
    )
    op.create_index(op.f('ix_program_runs_billing_user_id'), 'program_runs_billing', ['user_id'], unique=False)

    op.create_table(
        'cost_usage',
        sa.Column('scope', sa.String(length=16), nullable=False),
        sa.Column('scope_id', sa.String(length=128), nullable=False),
        sa.Column('period', sa.String(length=10), nullable=False),
        sa.Column('usd', sa.Numeric(precision=14, scale=6), server_default=sa.text('0'), nullable=False),
        sa.Column('alerted_80', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('alerted_100', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        _updated_at(),
        sa.CheckConstraint(
            "scope IN ('gen_user', 'gen_platform', 'asst_user', 'asst_ip', 'asst_platform')",
            name=op.f('ck_cost_usage_scope'),
        ),
        sa.CheckConstraint(
            "period ~ '^[0-9]{4}-[0-9]{2}(-[0-9]{2})?$'", name=op.f('ck_cost_usage_period_format'),
        ),
        sa.CheckConstraint('usd >= 0', name=op.f('ck_cost_usage_usd_non_negative')),
        sa.PrimaryKeyConstraint('scope', 'scope_id', 'period', name=op.f('pk_cost_usage')),
    )


def downgrade() -> None:
    op.drop_table('cost_usage')
    op.drop_index(op.f('ix_program_runs_billing_user_id'), table_name='program_runs_billing')
    op.drop_table('program_runs_billing')
    op.drop_index(op.f('ix_course_listings_owner_user_id'), table_name='course_listings')
    op.drop_table('course_listings')
    op.drop_table('billing_review')
    op.drop_index(op.f('ix_webhook_events_processed_at'), table_name='webhook_events')
    op.drop_table('webhook_events')
    # Dropping the table drops its triggers.
    op.drop_index(op.f('ix_credit_ledger_purchase_id'), table_name='credit_ledger')
    op.drop_index(op.f('ix_credit_ledger_reservation_id'), table_name='credit_ledger')
    op.drop_index(op.f('ix_credit_ledger_user_id'), table_name='credit_ledger')
    op.drop_table('credit_ledger')
    op.execute('DROP FUNCTION IF EXISTS credit_ledger_guard()')
    op.drop_table('credit_accounts')
    op.drop_index('ix_entitlements_user_id_status', table_name='entitlements')
    op.drop_table('entitlements')
    op.drop_index(op.f('ix_subscriptions_user_id'), table_name='subscriptions')
    op.drop_table('subscriptions')
    op.drop_index(op.f('ix_purchases_user_id'), table_name='purchases')
    op.drop_table('purchases')
