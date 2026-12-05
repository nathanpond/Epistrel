"""#1110 (ADR-232; FR-MULTI-6,9,10): addressed primary selection and ``max_primaries``, played
through ``respond`` on the stub adapter in the bar (``tests.reactive_support``: Cal the player;
Bobby, Jenni, Ada, Sam and Dale present, default-``reactive``).

- ``test_an_addressed_turn_renders_only_whom_it_addresses``: under ``primary_selection =
  addressed`` the request names Bobby, Jenni and Ada and Cal says "Jenni, what do you think?":
  exactly one render (Jenni's), no director call; Bobby and Ada are ``reactive`` and Jenni's
  render narrates Bobby's reaction (``narrated_by`` Jenni); ``turn_report.multi`` records
  ``selected`` and ``demoted``. Complement: the same turn under the default renders all three.
- ``test_max_primaries_caps_the_renders``: ``max_primaries = 2`` renders the first two named.
- ``test_the_settings_are_validated``: ``PATCH /stories/{id}/settings`` takes both settings,
  refuses an unknown value or an out-of-range cap (422), and ``null`` resets them.
- ``test_requested_is_byte_identical``: the complement under the determinism comparator
  (NFR-DETERM-1): a three-primary turn on two fresh databases, one with the settings left at
  their defaults and one with ``primary_selection = requested`` written explicitly, gives
  identical answers and identical Engine Core state (the settings row and its config change
  aside), and ``turn_report.multi`` has neither new key. Complement: ``addressed`` on a third
  database differs, so the comparator sees the selection.
"""

from __future__ import annotations

import json
import re
import secrets
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.db import make_engine
from epistrel.testing.determinism import Normalizer, differences, state
from tests import multi_support as ms
from tests import reactive_support as rs
from tests import testimony_support as ts
from tests.auth_support import auth_settings
from tests.conformance.conftest import migrated_database
from tests.determinism.test_determinism import masked
from tests.respond_support import body, respond, respond_client
from tests.story_support import READ, WRITE
from tests.structured_turn_support import beat, turn_report

pytestmark = pytest.mark.integration

ASK = "Jenni, what do you think?"
NOD = "Bobby nods slowly."


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


async def _settings(client: Any, story: str, **values: Any) -> None:
    answer = await client.patch(f"/stories/{story}/settings", json=values, headers=WRITE)
    assert answer.status_code == 200, answer.text


def _script(stub: Any, b: rs.Bar) -> None:
    """Each named character's render; Jenni's narrates Bobby's nod."""
    stub.reset()
    ms.renders_for(
        stub,
        "Jenni",
        rs.render(
            beat("say", "I think we wait.", intent="sincere"),
            reactions=[rs.reaction(b["Bobby"], NOD)],
        ),
    )
    ms.renders_for(stub, "Bobby", rs.render(beat("say", "Fine by me.", intent="sincere")))
    ms.renders_for(stub, "Ada", rs.render(beat("say", "Me too.", intent="sincere")))


async def _play(client: Any, b: rs.Bar, *named: str, say: str = ASK) -> dict[str, Any]:
    answer = await respond(
        client, b.story_id, body(b["Cal"], say, render_character_ids=[b[n] for n in named])
    )
    assert answer.status_code == 200, answer.text
    played: dict[str, Any] = answer.json()
    return played


def _director_calls(stub: Any) -> int:
    return sum(1 for c in stub.calls if c.response_schema == "DirectorOrder")


async def test_an_addressed_turn_renders_only_whom_it_addresses(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        b = await rs.bar(client, engine, item=ts.PARCEL)
        await _settings(client, b.story_id, primary_selection="addressed")
        _script(stub, b)
        played = await _play(client, b, "Bobby", "Jenni", "Ada")
        assert rs.character_renders(stub) == ["Jenni"]
        assert _director_calls(stub) == 0
        assert played["roles"][b["Jenni"]] == {"role": "primary", "source": "default"}
        for name in ("Bobby", "Ada"):
            assert played["roles"][b[name]]["role"] == "reactive"
        multi = (await turn_report(engine, b.story_id))["multi"]
        assert multi["order"] == [b["Jenni"]]
        assert multi["selected"] == [b["Jenni"]]
        assert multi["demoted"] == [b["Bobby"], b["Ada"]]
        narrated = await rs.narrated(engine, b.story_id)
        assert [(n.character_id, n.narrated_by, n.text) for n in narrated] == [
            (b["Bobby"], b["Jenni"], NOD)
        ]

        # Complement: the default renders every named character, and reports no selection.
        b2 = await rs.bar(client, engine, item=ts.PARCEL)
        _script(stub, b2)
        await _play(client, b2, "Bobby", "Jenni", "Ada")
        assert rs.character_renders(stub) == ["Bobby", "Jenni", "Ada"]
        plain = (await turn_report(engine, b2.story_id))["multi"]
        assert "selected" not in plain
        assert "demoted" not in plain


async def test_max_primaries_caps_the_renders(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        b = await rs.bar(client, engine, item=ts.PARCEL)
        await _settings(client, b.story_id, max_primaries=2)
        _script(stub, b)
        await _play(client, b, "Bobby", "Jenni", "Ada", say="Well?")
        assert rs.character_renders(stub) == ["Bobby", "Jenni"]
        multi = (await turn_report(engine, b.story_id))["multi"]
        assert multi["selected"] == [b["Bobby"], b["Jenni"]]
        assert multi["demoted"] == [b["Ada"]]


async def test_the_settings_are_validated(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    async with respond_client(stub_settings, engine) as (client, _):
        b = await rs.bar(client, engine)
        read = await client.get(f"/stories/{b.story_id}", headers=READ)
        assert read.json()["settings"]["primary_selection"] == "requested"
        assert read.json()["settings"]["max_primaries"] is None
        for bad in (
            {"primary_selection": "everyone"},
            {"max_primaries": 0},
            {"max_primaries": 7},
            {"max_primaries": "two"},
        ):
            answer = await client.patch(f"/stories/{b.story_id}/settings", json=bad, headers=WRITE)
            assert answer.status_code == 422, (bad, answer.text)
        await _settings(client, b.story_id, primary_selection="addressed", max_primaries=3)
        read = await client.get(f"/stories/{b.story_id}", headers=READ)
        assert read.json()["settings"]["primary_selection"] == "addressed"
        assert read.json()["settings"]["max_primaries"] == 3
        await _settings(client, b.story_id, primary_selection=None, max_primaries=None)
        read = await client.get(f"/stories/{b.story_id}", headers=READ)
        assert read.json()["settings"]["primary_selection"] == "requested"
        assert read.json()["settings"]["max_primaries"] is None


async def _replay(pg_url: str, written: dict[str, Any] | None) -> tuple[list[Any], Any, Any]:
    """One three-primary turn on a fresh database, with ``written`` PATCHed first (``None``:
    the settings untouched): the normalised answer, the state and ``turn_report.multi``."""
    with migrated_database(pg_url, f"epistrel_det_{secrets.token_hex(4)}") as url:
        settings = auth_settings(url, model_adapter="stub")
        db = make_engine(settings)
        try:
            async with respond_client(settings, db) as (client, epistrel):
                stub = epistrel.models.stub
                b = await rs.bar(client, db, item=ts.PARCEL)
                if written is not None:
                    await _settings(client, b.story_id, **written)
                _script(stub, b)
                played = await _play(client, b, "Bobby", "Jenni", "Ada")
                multi = (await turn_report(db, b.story_id))["multi"]
                return [Normalizer()(played)], await state(db), multi
        finally:
            await db.dispose()


SETTINGS_TABLES = ("stories", "config_changes")
"""What writing a setting changes by itself: the stored settings and their config change."""


STUB_REQUEST = re.compile(r"stub-[0-9a-f]{24}")
"""The stub's request id, a digest of a prompt that holds the run's ids (mapped away like an
id, since the comparator maps ids)."""


def _scrubbed(value: Any) -> Any:
    return json.loads(STUB_REQUEST.sub("stub-«request»", json.dumps(value, default=str)))


def _turn_state(found: Any) -> dict[str, list[str]]:
    return {k: _scrubbed(v) for k, v in masked(found).items() if k not in SETTINGS_TABLES}


async def test_requested_is_byte_identical(pg_url: str) -> None:
    """See the module docstring (the complement under the determinism comparator)."""
    default_answers, default_state, default_multi = await _replay(pg_url, None)
    requested_answers, requested_state, requested_multi = await _replay(
        pg_url, {"primary_selection": "requested", "max_primaries": None}
    )
    assert differences(_scrubbed(default_answers), _scrubbed(requested_answers)) == []
    assert differences(_turn_state(default_state), _turn_state(requested_state)) == []
    assert differences(Normalizer()(default_multi), Normalizer()(requested_multi)) == []
    assert "selected" not in requested_multi
    assert "demoted" not in requested_multi
    assert len(requested_multi["order"]) == 3

    addressed_answers, addressed_state, _ = await _replay(
        pg_url, {"primary_selection": "addressed"}
    )
    assert differences(_scrubbed(default_answers), _scrubbed(addressed_answers)) != []
    assert differences(_turn_state(default_state), _turn_state(addressed_state)) != []
