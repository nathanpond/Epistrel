"""the Interactive preset (#1109, ADR-235)

A new system-owned preset at version 1 (``INTERACTIVE_PRESET_ID``): Full's settings with
``verification.extraction_mode = gated`` and ``commitment.salience = declared``
(``epistrel.core.seeds.profiles.INTERACTIVE_SETTINGS``). It is inserted as ``0110`` inserted
Standard and Max: no ``config_changes`` row, ``config_revision`` unchanged, and no story moves to
it. ``profile_defaults`` is unchanged: both settings are already delivered and named.

Downgrade is refused while Interactive has a version past 1 or a story runs on it; otherwise it
deletes the preset.

Revision ID: 0156
Revises: 0155
Create Date: 2026-12-05

"""

from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from epistrel.core.seeds.profiles import (
    INTERACTIVE_NAME,
    INTERACTIVE_PRESET_ID,
    SEED_PRINCIPAL,
    interactive_settings,
)

revision: str = "0156"
down_revision: str | None = "0155"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "INSERT INTO engine_profiles "
            "(id, name, owner_principal, preset, current_version, created_at, updated_at) "
            "VALUES (:p, :n, :o, true, 1, transaction_timestamp(), transaction_timestamp())"
        ),
        {"p": INTERACTIVE_PRESET_ID, "n": INTERACTIVE_NAME, "o": SEED_PRINCIPAL},
    )
    bind.execute(
        sa.text(
            "INSERT INTO engine_profile_versions "
            "(profile_id, version, settings, created_by, created_at) "
            "VALUES (:p, 1, CAST(:s AS jsonb), :by, transaction_timestamp())"
        ),
        {"p": INTERACTIVE_PRESET_ID, "s": json.dumps(interactive_settings()), "by": SEED_PRINCIPAL},
    )


def downgrade() -> None:
    bind = op.get_bind()
    edited = bind.execute(
        sa.text("SELECT count(*) FROM engine_profiles WHERE id = :p AND current_version > 1"),
        {"p": INTERACTIVE_PRESET_ID},
    ).scalar_one()
    used = bind.execute(
        sa.text("SELECT count(*) FROM stories WHERE engine_profile_id = :p"),
        {"p": INTERACTIVE_PRESET_ID},
    ).scalar_one()
    if edited or used:
        raise RuntimeError(
            f"{INTERACTIVE_NAME} was edited or is used by {used} stories: move them off before "
            "downgrading"
        )
    bind.execute(
        sa.text("DELETE FROM engine_profile_versions WHERE profile_id = :p"),
        {"p": INTERACTIVE_PRESET_ID},
    )
    bind.execute(sa.text("DELETE FROM engine_profiles WHERE id = :p"), {"p": INTERACTIVE_PRESET_ID})
