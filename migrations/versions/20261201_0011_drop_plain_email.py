"""Drop plaintext users.email once every row has email_ct.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-01 11:00:00.000000

BEFORE UPGRADING PAST 0010: run ``ddi-ai security migrate-pii`` (task 3.9),
which fills ``users.email_ct`` / ``email_hmac`` with the KEK (Alembic never
sees it), and verify that no ``users`` row still has ``email_ct IS NULL``.
This revision checks that itself and refuses (raises, nothing changed) while
any such row exists. It then drops ``users.email`` and its unique constraint
``uq_users_email`` (Req 16.2, 16.3).

Application code must stop reading the plaintext column before this revision
is applied. At the time of writing these paths still use it:

* ``ddi_ai/db/tables.py`` - ``User.email`` (NOT NULL, unique) is still mapped,
  so any ``select(User)`` fails once the column is gone.
* ``ddi_ai/api/auth.py`` - ``SqlUserStore`` (``get_by_email`` filters on
  ``User.email``; ``create`` inserts it; ``_record`` reads ``row.email``).
* ``ddi_ai/accounts/service.py`` - ``SqlAccountStore`` selects
  ``users.c.email`` as ``legacy_email`` and uses it in the duplicate-sign-up
  lookup.
* ``ddi_ai/security/migrate_pii.py`` (task 3.9) reads it as its source; it is
  only needed before this revision.

Downgrade re-adds ``users.email`` as a nullable VARCHAR(320) with its unique
constraint, but the column stays empty: plaintext addresses are not
restorable from Alembic. Recover them by decrypting ``email_ct`` with the KEK
or from a backup taken before the upgrade.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0011'
down_revision: str | Sequence[str] | None = '0010'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A DO block (instead of a Python-side query) keeps the guard in offline (--sql) output too.
    op.execute(
        """
        DO $$
        DECLARE
            pending bigint;
        BEGIN
            SELECT count(*) INTO pending FROM users WHERE email_ct IS NULL;
            IF pending > 0 THEN
                RAISE EXCEPTION 'refusing to drop users.email: % users rows have email_ct IS NULL; run ddi-ai security migrate-pii, verify, then upgrade again',
                    pending;
            END IF;
        END
        $$;
        """
    )
    op.execute('ALTER TABLE users DROP CONSTRAINT IF EXISTS uq_users_email')
    op.drop_column('users', 'email')


def downgrade() -> None:
    # Data is NOT restored (see docstring): the column comes back empty and nullable.
    op.add_column('users', sa.Column('email', sa.String(length=320), nullable=True))
    op.create_unique_constraint(op.f('uq_users_email'), 'users', ['email'])
