"""Voice encryption: voice_profiles.embedding_ct BYTEA; conditionally drop plaintext embedding.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-01 10:50:00.000000

* ``voice_profiles.embedding_ct`` holds the speaker embedding as AES-256-GCM
  ciphertext under the ``voice`` data key, AAD ``voice_profiles.embedding_ct.<id>``
  (Req 16.3). Similarity is computed in-app after decryption.
* Alembic never sees the KEK, so this revision does not encrypt anything. The
  data is filled by ``ddi-ai security migrate-pii`` (task 3.9).
* The plaintext ``embedding`` column is dropped only when it is safe: at least
  one row already has ``embedding_ct`` and no row still has a plaintext
  embedding without ciphertext. Rows with ``embedding IS NULL`` (e.g. revoked
  profiles) have nothing to migrate and do not block the drop. Otherwise the
  column is kept and a NOTICE is raised. Because ``embedding_ct`` is added in
  this same revision, a first upgrade normally keeps ``embedding``; the
  application (``ddi_ai.storage.voice_repository``) still uses it until the
  Voice_Engine switches to ciphertext (task 3.10). Drop it in a follow-up
  revision after running and verifying ``migrate-pii``.

Downgrade re-adds ``embedding vector(256)`` (nullable, empty) if it was dropped
and drops ``embedding_ct``. Ciphertext is lost on downgrade; run it only on a
database whose embeddings can be re-enrolled or restored from backup.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0010'
down_revision: str | Sequence[str] | None = '0009'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SPEAKER_EMBEDDING_DIM = 256  # matches ddi_ai.db.tables.SPEAKER_EMBEDDING_DIM and migration 0001


def upgrade() -> None:
    op.add_column('voice_profiles', sa.Column('embedding_ct', sa.LargeBinary(), nullable=True))

    op.execute(
        """
        DO $$
        DECLARE
            pending bigint;
            encrypted bigint;
        BEGIN
            SELECT count(*) FILTER (WHERE embedding IS NOT NULL AND embedding_ct IS NULL),
                   count(*) FILTER (WHERE embedding_ct IS NOT NULL)
              INTO pending, encrypted
              FROM voice_profiles;
            IF pending = 0 AND encrypted > 0 THEN
                ALTER TABLE voice_profiles DROP COLUMN embedding;
                RAISE NOTICE 'voice_profiles.embedding dropped: all % stored embeddings have embedding_ct',
                    encrypted;
            ELSE
                RAISE NOTICE 'voice_profiles.embedding kept: % plaintext rows lack embedding_ct, % encrypted; run ddi-ai security migrate-pii, then drop it in a later revision',
                    pending, encrypted;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        f'ALTER TABLE voice_profiles ADD COLUMN IF NOT EXISTS embedding vector({SPEAKER_EMBEDDING_DIM})'
    )
    op.drop_column('voice_profiles', 'embedding_ct')
