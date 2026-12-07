"""entities: ``minted``, the marker of an object a turn introduced (#1160, ADR-255)

FR-VERIFY-16: a small object a turn minted (``core.verify.introduce``) lapses by importance:
it drops out of the turn's name index once its story-time window passes or its scene ends
(``core.resolution.lapse``). Lapse is derived when it is read; only the marker is stored.

Upgrade adds ``entities.minted boolean NOT NULL DEFAULT false``. Every existing row reads
``false``: an object minted before this revision is not told apart from one an author or a
scenario created, so it never lapses (the safe reading: it keeps binding, as it did).

Downgrade drops the column.

Revision ID: 0157
Revises: 0156
Create Date: 2026-12-07

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0157"
down_revision: str | None = "0156"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "entities",
        sa.Column("minted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )


def downgrade() -> None:
    op.drop_column("entities", "minted")
