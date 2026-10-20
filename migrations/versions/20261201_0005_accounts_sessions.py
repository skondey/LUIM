"""Accounts and sessions: users changes, Session/token/MFA/legal/preference/key tables (Req 12, 18).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-01 10:00:00.000000

* ``users.role`` becomes nullable. The role migration (Req 12.6, 12.7) keeps
  ``student`` / ``lecturer`` / ``admin`` and sets any other value to NULL; the
  ids of those accounts are printed. Re-running it changes nothing.
* New ``users`` columns for encrypted email / display name / Stripe customer
  id, MFA, the security epoch, deactivation and deletion state. Existing
  accounts were created by an Admin before self sign-up, so they are marked
  email-verified as of their creation time; new accounts start unverified.
* ``users.email`` (plaintext) is kept. ``ddi-ai security migrate-pii`` fills
  ``email_ct`` / ``email_hmac`` using the KEK, which Alembic never sees;
  migration 0011 drops ``email`` afterwards.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

from ddi_ai.accounts.role_migration import migrate_roles

# revision identifiers, used by Alembic.
revision: str = '0005'
down_revision: str | Sequence[str] | None = '0004'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLES_CHECK = "role IS NULL OR role IN ('admin', 'lecturer', 'student')"


def _migrate_roles() -> None:
    """Apply :func:`migrate_roles` to every account and print the orphaned ids."""
    if context.is_offline_mode():
        # No result sets in --sql mode: same rule as migrate_roles, as one statement.
        op.execute(
            "UPDATE users SET role = NULL "
            "WHERE role IS NOT NULL AND role NOT IN ('admin', 'lecturer', 'student')"
        )
        print('0005 role migration (offline): accounts left with no role are those with users.role IS NULL')
        return
    bind = op.get_bind()
    rows = [dict(r._mapping) for r in bind.execute(sa.text('SELECT id, role FROM users ORDER BY id'))]
    migrated, orphaned = migrate_roles(rows)
    changed = [{'id': new['id']} for old, new in zip(rows, migrated, strict=True) if old['role'] != new['role']]
    if changed:
        bind.execute(sa.text('UPDATE users SET role = NULL WHERE id = :id'), changed)
    if orphaned:
        print(f'0005 role migration: {len(orphaned)} account(s) now have no role (Req 12.7):')
        for user_id in orphaned:
            print(f'  {user_id}')
    else:
        print('0005 role migration: no accounts with an unknown role')


def upgrade() -> None:
    # --- users.role: nullable, unknown values -> NULL -------------------------
    op.drop_constraint(op.f('ck_users_role'), 'users', type_='check')
    op.alter_column('users', 'role', existing_type=sa.String(length=16), nullable=True,
                    existing_server_default='student')
    _migrate_roles()
    op.create_check_constraint(op.f('ck_users_role'), 'users', _ROLES_CHECK)

    # --- users: new columns ----------------------------------------------------
    op.add_column('users', sa.Column('email_ct', sa.LargeBinary(), nullable=True))
    op.add_column('users', sa.Column('email_hmac', sa.CHAR(length=64), nullable=True))
    op.add_column('users', sa.Column('display_name_ct', sa.LargeBinary(), nullable=True))
    op.add_column('users', sa.Column('email_verified_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('users', sa.Column('mfa_secret_ct', sa.LargeBinary(), nullable=True))
    op.add_column('users', sa.Column('mfa_enabled', sa.Boolean(), server_default=sa.text('false'), nullable=False))
    op.add_column('users', sa.Column('mfa_last_step', sa.BigInteger(), nullable=True))
    op.add_column('users', sa.Column('security_epoch', sa.Integer(), server_default='0', nullable=False))
    op.add_column('users', sa.Column('deactivated_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('users', sa.Column('deletion_state', sa.String(length=16), nullable=True))
    op.add_column('users', sa.Column('stripe_customer_ct', sa.LargeBinary(), nullable=True))
    op.create_unique_constraint(op.f('uq_users_email_hmac'), 'users', ['email_hmac'])
    op.create_check_constraint(
        op.f('ck_users_deletion_state'), 'users',
        "deletion_state IS NULL OR deletion_state IN ('pending', 'completed')",
    )
    # Pre-existing accounts were admin-provisioned: keep them usable (see docstring).
    op.execute('UPDATE users SET email_verified_at = created_at WHERE email_verified_at IS NULL')

    # --- auth_sessions / refresh_tokens -----------------------------------------
    op.create_table(
        'auth_sessions',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('family_id', sa.UUID(), nullable=False),
        sa.Column('kind', sa.String(length=16), server_default='full', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('last_used_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('absolute_expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoke_reason', sa.String(length=64), nullable=True),
        sa.Column('device', sa.String(length=80), nullable=True),
        sa.Column('approx_location', sa.String(length=120), nullable=True),
        sa.CheckConstraint("kind IN ('full', 'mfa_enrolment')", name=op.f('ck_auth_sessions_kind')),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'], name=op.f('fk_auth_sessions_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_auth_sessions')),
    )
    op.create_index(op.f('ix_auth_sessions_user_id'), 'auth_sessions', ['user_id'], unique=False)
    op.create_index(op.f('ix_auth_sessions_family_id'), 'auth_sessions', ['family_id'], unique=False)

    op.create_table(
        'refresh_tokens',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('session_id', sa.UUID(), nullable=False),
        sa.Column('token_hash', sa.CHAR(length=64), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(
            ['session_id'], ['auth_sessions.id'],
            name=op.f('fk_refresh_tokens_session_id_auth_sessions'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_refresh_tokens')),
        sa.UniqueConstraint('token_hash', name=op.f('uq_refresh_tokens_token_hash')),
    )
    op.create_index(op.f('ix_refresh_tokens_session_id'), 'refresh_tokens', ['session_id'], unique=False)

    # --- auth_tokens / mfa_recovery_codes / legal_acceptances -------------------
    op.create_table(
        'auth_tokens',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('token_hash', sa.CHAR(length=64), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('superseded_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("kind IN ('verify', 'reset')", name=op.f('ck_auth_tokens_kind')),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'], name=op.f('fk_auth_tokens_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_auth_tokens')),
        sa.UniqueConstraint('token_hash', name=op.f('uq_auth_tokens_token_hash')),
    )
    op.create_index(op.f('ix_auth_tokens_user_id'), 'auth_tokens', ['user_id'], unique=False)

    op.create_table(
        'mfa_recovery_codes',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('code_hash', sa.String(length=255), nullable=False),
        sa.Column('batch_id', sa.UUID(), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'], name=op.f('fk_mfa_recovery_codes_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_mfa_recovery_codes')),
    )
    op.create_index(op.f('ix_mfa_recovery_codes_user_id'), 'mfa_recovery_codes', ['user_id'], unique=False)

    op.create_table(
        'legal_acceptances',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('doc_type', sa.String(length=32), nullable=False),
        sa.Column('version', sa.String(length=64), nullable=False),
        sa.Column('accepted_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'], name=op.f('fk_legal_acceptances_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_legal_acceptances')),
    )
    op.create_index(op.f('ix_legal_acceptances_user_id'), 'legal_acceptances', ['user_id'], unique=False)

    # --- user_preferences ------------------------------------------------------
    op.create_table(
        'user_preferences',
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('playback_speed', sa.Numeric(precision=3, scale=2), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(
            'playback_speed IS NULL OR playback_speed IN (0.75, 1.00, 1.25)',
            name=op.f('ck_user_preferences_playback_speed'),
        ),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'], name=op.f('fk_user_preferences_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('user_id', name=op.f('pk_user_preferences')),
    )

    # --- key stores (values encrypted under the environment KEK) ----------------
    op.create_table(
        'jwt_keys',
        sa.Column('kid', sa.String(length=64), nullable=False),
        sa.Column('key_ct', sa.LargeBinary(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('retired_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('kid', name=op.f('pk_jwt_keys')),
    )
    op.create_table(
        'encryption_keys',
        sa.Column('category', sa.String(length=32), nullable=False),
        sa.Column('wrapped_dek', sa.LargeBinary(), nullable=False),
        sa.Column('kek_version', sa.Integer(), server_default='1', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('category', name=op.f('pk_encryption_keys')),
    )


def downgrade() -> None:
    op.drop_table('encryption_keys')
    op.drop_table('jwt_keys')
    op.drop_table('user_preferences')
    op.drop_index(op.f('ix_legal_acceptances_user_id'), table_name='legal_acceptances')
    op.drop_table('legal_acceptances')
    op.drop_index(op.f('ix_mfa_recovery_codes_user_id'), table_name='mfa_recovery_codes')
    op.drop_table('mfa_recovery_codes')
    op.drop_index(op.f('ix_auth_tokens_user_id'), table_name='auth_tokens')
    op.drop_table('auth_tokens')
    op.drop_index(op.f('ix_refresh_tokens_session_id'), table_name='refresh_tokens')
    op.drop_table('refresh_tokens')
    op.drop_index(op.f('ix_auth_sessions_family_id'), table_name='auth_sessions')
    op.drop_index(op.f('ix_auth_sessions_user_id'), table_name='auth_sessions')
    op.drop_table('auth_sessions')

    op.drop_constraint(op.f('ck_users_deletion_state'), 'users', type_='check')
    op.drop_constraint(op.f('uq_users_email_hmac'), 'users', type_='unique')
    for column in (
        'stripe_customer_ct', 'deletion_state', 'deactivated_at', 'security_epoch', 'mfa_last_step',
        'mfa_enabled', 'mfa_secret_ct', 'email_verified_at', 'display_name_ct', 'email_hmac', 'email_ct',
    ):
        op.drop_column('users', column)

    # 0003 requires a role. Accounts with no role get the least-privileged one and
    # are deactivated, so the downgrade grants no access they did not have.
    op.execute("UPDATE users SET role = 'student', is_active = false WHERE role IS NULL")
    op.drop_constraint(op.f('ck_users_role'), 'users', type_='check')
    op.alter_column('users', 'role', existing_type=sa.String(length=16), nullable=False,
                    existing_server_default='student')
    op.create_check_constraint(op.f('ck_users_role'), 'users', "role IN ('admin', 'lecturer', 'student')")
