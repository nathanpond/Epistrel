"""#1109 (ADR-235): the Interactive preset as seeded in a database.

- ``test_interactive_is_seeded_as_a_preset``: at head, ``GET /engine-profiles/{id}`` reads the
  Interactive preset (system-owned, a preset, version 1, ``INTERACTIVE_SETTINGS``), it lists
  under ``?preset=true``, and a story assigned it runs gated extraction and declared salience
  in its effective configuration. Complement: Full, read the same way, keeps ``always`` and
  ``rules_and_model``.
- ``test_the_migration_seeds_and_removes_it``: ``0156`` inserts the row and its version with no
  ``config_changes`` row and no ``config_revision`` move; the downgrade deletes both, and the
  upgrade after it seeds them again.
"""

from __future__ import annotations

from typing import Any

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.db import make_sync_engine
from epistrel.core.seeds import profiles as seeds
from epistrel.testing.profiles import full, interactive
from tests.auth_support import auth_settings
from tests.conftest import alembic_config
from tests.profile_support import PROFILES
from tests.respond_support import new_story, respond_client
from tests.story_support import READ, WRITE

pytestmark = pytest.mark.integration


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


async def test_interactive_is_seeded_as_a_preset(
    stub_settings: Settings, engine: AsyncEngine
) -> None:
    async with respond_client(stub_settings, engine) as (client, _):
        read = (await client.get(f"{PROFILES}/{interactive()}", headers=READ)).json()
        assert (read["name"], read["preset"], read["owner_principal"], read["version"]) == (
            seeds.INTERACTIVE_NAME,
            True,
            "system",
            1,
        )
        assert read["settings"] == seeds.interactive_settings()
        listed = (await client.get(PROFILES, params={"preset": "true"}, headers=READ)).json()
        assert interactive() in {item["id"] for item in listed["items"]}

        story, _ = await new_story(client)
        assigned = await client.put(
            f"/stories/{story}/engine-profile",
            json={"profile_id": interactive(), "ignore_warnings": True},
            headers=WRITE,
        )
        assert assigned.status_code == 200, assigned.text
        found = await client.get(f"/stories/{story}/effective-config", headers=READ)
        assert found.status_code == 200, found.text
        settings: dict[str, Any] = found.json()["effective"]
        assert found.json()["profile"]["id"] == interactive()
        assert settings["verification"]["extraction_mode"] == "gated"
        assert settings["commitment"]["salience"] == "declared"

        other = (await client.get(f"{PROFILES}/{full()}", headers=READ)).json()
        assert other["settings"]["verification"]["extraction_mode"] == "always"
        assert other["settings"]["commitment"]["salience"] == "rules_and_model"


def test_the_migration_seeds_and_removes_it(scratch_database: str) -> None:
    cfg = alembic_config(scratch_database)
    command.upgrade(cfg, "0155")
    engine = make_sync_engine(scratch_database)

    def scalar(sql: str) -> object:
        with engine.connect() as conn:
            return conn.scalar(text(sql), {"p": seeds.INTERACTIVE_PRESET_ID})

    try:
        revision = scalar("SELECT config_revision FROM deployment_state")
        changes = scalar("SELECT count(*) FROM config_changes")
        assert scalar("SELECT count(*) FROM engine_profiles WHERE id = :p") == 0
        command.upgrade(cfg, "0156")
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT name, preset, owner_principal, current_version FROM engine_profiles "
                    "WHERE id = :p"
                ),
                {"p": seeds.INTERACTIVE_PRESET_ID},
            ).one()
        assert tuple(row) == (seeds.INTERACTIVE_NAME, True, seeds.SEED_PRINCIPAL, 1)
        stored = scalar("SELECT settings FROM engine_profile_versions WHERE profile_id = :p")
        assert stored == seeds.interactive_settings()
        assert scalar("SELECT config_revision FROM deployment_state") == revision
        assert scalar("SELECT count(*) FROM config_changes") == changes

        command.downgrade(cfg, "0155")
        assert scalar("SELECT count(*) FROM engine_profiles WHERE id = :p") == 0
        assert scalar("SELECT count(*) FROM engine_profile_versions WHERE profile_id = :p") == 0
        command.upgrade(cfg, "0156")
        assert scalar("SELECT count(*) FROM engine_profiles WHERE id = :p") == 1
    finally:
        engine.dispose()
