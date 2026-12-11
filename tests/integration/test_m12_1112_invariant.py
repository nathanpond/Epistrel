"""#1112 (ADR-236; FR-MULTI-11, FR-RESP-1): under ``delivery = progressive`` a primary's beats
are final when it settles.

- ``test_m12_1112_invariant``: every structured scenario of the S-SEQUENTIAL suite
  (``tests/scenario/test_s_sequential.py``) and of I-12 (``tests/integration/test_i_12.py``) is
  replayed with every turn forced progressive (``tests.progressive_support.forced_progressive``) and
  must pass unchanged, and so is every scenario of the toward-another-character
  (``tests/integration/test_toward_other.py``, #979), scene and greeting (``test_m12_1060.py``) and
  licence and echo (``test_m12_1060_licensed.py``) tests (#1147: those claims hold under progressive
  delivery too, not only by construction); on every turn it commits, the beats each primary had at
  its settle are its beats in the committed turn, event for event. The scenarios whose turns are
  Lite or ``simultaneous``, or that play no turn (``NEVER_PROGRESSIVE``), settle nothing
  progressively (complement: a simultaneous turn always runs ``whole``).
- ``test_m12_1112_whole_is_unchanged``: the determinism comparator over a two-primary
  sequential replay (a contested key, a question and its answer, a regeneration): ``whole``
  (the default) replays identically and never settles a part progressively; complement: the
  same replay under ``progressive`` differs, so the comparator sees the setting.
- ``test_m12_1112_settings``: ``delivery`` reads, writes and resets through ``PATCH
  /settings``; ``progressive`` with ``simultaneous`` is 422 ``validation_error`` (``reason:
  delivery_mode_conflict``) whichever is written second, and a request overriding
  ``interaction_mode`` to ``simultaneous`` on a progressive story is 422 too; complement:
  ``whole`` with ``simultaneous`` and a ``sequential`` override are accepted.
- ``test_m12_1112_unpolished``: a progressive turn makes no polish call, its message is the
  deterministic assembly (``mode: deterministic``) and ``turn_report.multi`` lists its parts;
  complement: the same turn under ``whole`` is polished.
- ``test_m12_1112_settles_states_per_primary`` (#1213 item 6): a primary's State settlement
  runs at its settle, not only over the turn: Mira's vague first beat is repaired to a
  900-gold change, after which her second beat's 300 (checked before, when it fit) no longer
  fits; her settle narrates it as refused and commits only the 900, so the turn is 200. The
  turn-wide settlement never sees a progressive primary's beats (they are settled), so without
  the per-primary one the effect that does not fit reaches the commit (409). Complement: under
  ``whole`` the turn-wide settlement does the same, with the same beats and effects.
"""

from __future__ import annotations

import inspect
import json
import secrets
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.db import make_engine
from epistrel.orchestrator.structured import progressive
from epistrel.testing.determinism import Normalizer, differences, state
from tests import effect_support as es
from tests import multi_support as ms
from tests.auth_support import auth_settings
from tests.conformance.conftest import migrated_database
from tests.determinism.test_determinism import masked
from tests.fixtures.key_room import KeyRoom, key_room
from tests.idempotency_support import KEY
from tests.integration import test_i_12 as i_12
from tests.integration import test_m12_1060 as m12_1060
from tests.integration import test_m12_1060_licensed as m12_1060_licensed
from tests.integration import test_toward_other as toward_other
from tests.progressive_support import Probe, forced_progressive
from tests.respond_support import body, respond, respond_client
from tests.scenario import test_s_sequential as s_sequential
from tests.story_support import READ, WRITE, override
from tests.structured_turn_support import beat, claim, turn_report

pytestmark = pytest.mark.integration

FIXTURES = frozenset({"stub_settings", "engine", "drained_embedding_jobs", "caplog"})


def _scenarios() -> list[tuple[str, Callable[..., Any]]]:
    found: list[tuple[str, Callable[..., Any]]] = []
    for module in (s_sequential, i_12, toward_other, m12_1060, m12_1060_licensed):
        for name, fn in sorted(vars(module).items()):
            if not name.startswith("test_") or not inspect.iscoroutinefunction(fn):
                continue
            params = set(inspect.signature(fn).parameters)
            if "stub_settings" not in params or not params <= FIXTURES:
                continue
            found.append((name, fn))
    return found


SCENARIOS = _scenarios()

NEVER_PROGRESSIVE = frozenset(
    {
        "test_i_12__m12_copied_lines_lite",  # a Lite story: no structured turn
        "test_i_12__m12_copied_lines_simultaneous",  # simultaneous turns run whole
        "test_i_12__m12_copied_lines_simultaneous_middle",
        "test_no_present_set_without_an_anchor",  # #1147: reads the present set, plays no turn
        "test_directive_support_is_a_story_setting",  # #1147: the setting only, plays no turn
    }
)


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@pytest.mark.parametrize(("name", "scenario"), SCENARIOS, ids=[n for n, _ in SCENARIOS])
async def test_m12_1112_invariant(
    name: str,
    scenario: Callable[..., Any],
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    given: dict[str, Any] = {
        "stub_settings": stub_settings,
        "engine": engine,
        "drained_embedding_jobs": drained_embedding_jobs,
        "caplog": caplog,
    }
    wanted = inspect.signature(scenario).parameters
    with forced_progressive(monkeypatch) as probe:
        await scenario(**{k: v for k, v in given.items() if k in wanted})
    compared = await probe.check(engine)
    if name in NEVER_PROGRESSIVE:
        assert compared == 0, name
    else:
        assert compared, f"{name}: no progressive turn settled"


# -- whole is unchanged --------------------------------------------------------------------------

POCKETS = "Bobby slips the brass key into his pocket."
LOCKS = "Jenni takes the brass key and locks it in the desk drawer."
ATTEMPT = "Jenni reaches for the brass key, but it is already gone."


async def _replay(pg_url: str, delivery: str | None) -> tuple[list[Any], Any, Probe]:
    """The two-primary replay on a fresh database: its normalised answers, its state and what
    settled progressively."""
    with migrated_database(pg_url, f"epistrel_det_{secrets.token_hex(4)}") as url:
        settings = auth_settings(url, model_adapter="stub")
        db = make_engine(settings)
        probe = Probe()
        try:
            async with respond_client(settings, db) as (client, epistrel):
                stub = epistrel.models.stub
                normalize = Normalizer()
                room = await key_room(client, db)
                if delivery is not None:
                    await _patch(client, room.story_id, delivery=delivery)
                answers: list[Any] = []
                with progressive.observe_settles(probe.observe):
                    stub.reset()
                    _contest(stub)
                    answers.append(normalize(await _turn(client, room, "k-1", "What now?")))
                    stub.reset()
                    ms.renders_for(
                        stub,
                        "Bobby",
                        ms.render(
                            beat("think", "Bobby wonders about the ledger."),
                            beat("say", "Jenni, did you leave the lamp on?", intent="sincere"),
                        ),
                    )
                    ms.renders_for(
                        stub, "Jenni", ms.render(beat("say", "Yes, for Cal.", intent="sincere"))
                    )
                    answers.append(normalize(await _turn(client, room, "k-2", "The lamp?")))
                    again = await client.post(
                        f"/stories/{room.story_id}/regenerate",
                        json={},
                        headers={**WRITE, KEY: "k-3"},
                    )
                    assert again.status_code == 200, again.text
                    answers.append(normalize(again.json()))
                return answers, await state(db), probe
        finally:
            await db.dispose()


def _contest(stub: Any) -> None:
    ms.renders_for(
        stub,
        "Bobby",
        ms.render(beat("do", POCKETS, propositions=[claim("Bobby", "holds", "the brass key")])),
    )
    ms.renders_for(
        stub,
        "Jenni",
        ms.render(beat("do", LOCKS, propositions=[claim("Jenni", "holds", "the brass key")])),
    )
    stub.script("regeneration", [json.dumps({"text": ATTEMPT, "propositions": []})])


async def _turn(client: Any, room: KeyRoom, key: str, text: str, **fields: Any) -> Any:
    answer = await client.post(
        f"/stories/{room.story_id}/respond",
        json=body(room.cal, text, render_character_ids=[room.bobby, room.jenni], **fields),
        headers={**WRITE, KEY: key},
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


async def _patch(client: Any, story: str, **values: Any) -> Any:
    return await client.patch(f"/stories/{story}/settings", json=values, headers=WRITE)


async def test_m12_1112_whole_is_unchanged(pg_url: str) -> None:
    """See the module docstring."""
    first_answers, first_state, first = await _replay(pg_url, None)
    second_answers, second_state, second = await _replay(pg_url, "whole")
    assert differences(first_answers, second_answers) == []
    assert differences(masked(first_state), masked(second_state)) == []
    assert first.settled == 0
    assert second.settled == 0
    # Complement: progressive delivery is seen by the comparator, and it settles each primary.
    _, third_state, third = await _replay(pg_url, "progressive")
    assert differences(masked(first_state), masked(third_state)) != []
    assert third.settled == 6  # two primaries, three turns


# -- the setting -------------------------------------------------------------------------------


async def test_m12_1112_settings(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        room = await key_room(client, engine)
        story = room.story_id
        read = await client.get(f"/stories/{story}", headers=READ)
        assert read.json()["settings"]["delivery"] == "whole"
        assert (await _patch(client, story, delivery="streaming")).status_code == 422
        assert (await _patch(client, story, delivery="progressive")).status_code == 200
        read = await client.get(f"/stories/{story}", headers=READ)
        assert read.json()["settings"]["delivery"] == "progressive"
        refused = await _patch(client, story, interaction_mode="simultaneous")
        assert refused.status_code == 422, refused.text
        error = refused.json()["error"]
        assert error["code"] == "validation_error"
        assert error["details"]["reason"] == "delivery_mode_conflict"
        assert error["details"]["field"] == "body.delivery"
        # A request overriding the mode to simultaneous: 422, nothing rendered.
        stub.reset()
        refused = await respond(
            client,
            story,
            body(
                room.cal,
                "What now?",
                render_character_ids=[room.bobby, room.jenni],
                interaction_mode="simultaneous",
            ),
        )
        assert refused.status_code == 422, refused.text
        assert refused.json()["error"]["details"]["reason"] == "delivery_mode_conflict"
        assert refused.json()["error"]["details"]["field"] == "body.interaction_mode"
        assert not [c for c in stub.calls if c.purpose == "generation"]
        # Complement: a sequential override is accepted, and so is simultaneous under whole.
        stub.reset()
        _contest(stub)
        played = await respond(
            client,
            story,
            body(
                room.cal,
                "What now?",
                render_character_ids=[room.bobby, room.jenni],
                interaction_mode="sequential",
            ),
        )
        assert played.status_code == 200, played.text
        assert (await _patch(client, story, delivery=None)).status_code == 200
        assert (await _patch(client, story, interaction_mode="simultaneous")).status_code == 200
        # Written the other way round: simultaneous first, then progressive.
        refused = await _patch(client, story, delivery="progressive")
        assert refused.status_code == 422, refused.text
        assert refused.json()["error"]["details"]["reason"] == "delivery_mode_conflict"
        read = await client.get(f"/stories/{story}", headers=READ)
        assert read.json()["settings"]["delivery"] == "whole"


# -- no polish -----------------------------------------------------------------------------------

POLISHED = "Bobby pockets the key; Jenni finds it gone."


async def test_m12_1112_unpolished(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        found: dict[str, Any] = {}
        for delivery in ("whole", "progressive"):
            room = await key_room(client, engine)
            assert (await _patch(client, room.story_id, delivery=delivery)).status_code == 200
            stub.reset()
            _contest(stub)
            stub.script("generation", [])
            played = await respond(
                client,
                room.story_id,
                body(room.cal, "What now?", render_character_ids=[room.bobby, room.jenni]),
            )
            assert played.status_code == 200, played.text
            polish_calls = [c for c in stub.calls if c.response_schema == "ComposedMessage"]
            found[delivery] = (
                played.json(),
                await turn_report(engine, room.story_id),
                polish_calls,
                room,
            )
        answer, report, polish_calls, room = found["progressive"]
        assert polish_calls == []
        assert answer["message"]["mode"] == "deterministic"
        assert answer["message"]["text"] == f"*{POCKETS}*\n\n*{ATTEMPT}*"
        multi = report["multi"]
        assert multi["delivery"] == "progressive"
        assert [p["character_id"] for p in multi["parts"]] == [room.bobby, room.jenni]
        assert all(p["beats"] for p in multi["parts"])
        # Complement: under whole the same turn is offered to the polish, and reports no parts.
        _, whole_report, whole_polish, _ = found["whole"]
        assert len(whole_polish) == 1
        assert "delivery" not in whole_report["multi"]
        assert "parts" not in whole_report["multi"]


VAGUE = "Mira wraps the cloak and takes most of his gold for it."
BOOTS = "Mira hands over the boots and takes 300 gold for them."
CLOAK = "Mira takes 900 gold for the cloak."


def _gold(cal: str, delta: int) -> dict[str, Any]:
    return {"kind": "change", "state": "gold", "scope_key": cal, "delta": delta, "reason": "a sale"}


async def test_m12_1112_settles_states_per_primary(
    stub_settings: Settings,
    engine: AsyncEngine,
    states_delivered: None,
    drained_embedding_jobs: None,
) -> None:
    """See the module docstring."""
    found: dict[str, tuple[Any, ...]] = {}
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        for delivery in ("progressive", "whole"):
            story, ids = await es.shop(client, engine, es.gold(), gold_of_player=1000)
            cal = ids["Cal"]
            await override(client, story, {"budgets": {"model_calls": 20}})
            assert (await _patch(client, story, delivery=delivery)).status_code == 200
            stub.reset()
            ms.renders_for(
                stub,
                "Mira",
                es.render(beat("do", VAGUE), beat("do", BOOTS, effects=[_gold(cal, -300)])),
            )
            es.narrator(stub, es.render(beat("narration", "Rain taps the shutters.")))
            concrete = json.dumps({"text": CLOAK, "effects": [_gold(cal, -900)]})
            stub.script("regeneration", [concrete])
            played = await respond(client, story, body(cal, None, do="takes the cloak"))
            assert played.status_code == 200, played.text
            answer = played.json()
            found[delivery] = (
                [b["text"] for b in answer["beats"]],
                [(e["state"], e["old_value"], e["new_value"]) for e in answer["state_effects"]],
                await es.gold_of(engine, story, cal),
            )
    texts, effects, gold = found["progressive"]
    assert CLOAK in texts
    assert BOOTS not in texts  # narrated as refused: not enough gold left
    assert effects == [("gold", 1000, 100)]
    assert gold == 100
    # Complement: under whole the turn-wide settlement settles the same.
    assert found["whole"] == (texts, effects, gold)
