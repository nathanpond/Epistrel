"""Declared salience (#1108, ADR-233): under ``commitment.salience = declared`` the render
declares what it makes salient, ``salience_detection`` is a gated backstop, and a shadow sample
records what the declarations missed (``GET /admin/evals/salience-shadow``).

- the render schema's optional per-beat ``salient`` and render-level ``characters`` (only when
  declared; the complement keeps today's schema and prompt);
- ``render_salience``: declared spans located like model spans (an unlocated one dropped and
  counted), merged with ``rules_salient``; the backstop only on a beat with an open reference
  that declared nothing; ``rules`` and ``rules_and_model`` exactly as before (complements);
- a declared span recorded in the commit makes a ledger entry with no ``salience_detection``
  call;
- the shadow sample end to end through ``respond``, the job and the admin route.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from epistrel.core import clock
from epistrel.core.commit import salience_shadow as samples
from epistrel.core.events import Operation
from epistrel.core.profiles.story import ProfileOverridesPatch, set_overrides
from epistrel.core.readset import StructuredReadSet
from epistrel.core.turns.beats import DeclaredSalient
from epistrel.core.verify.normalize import ClaimSketch
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.commit.salience import (
    Beat,
    ask_declared,
    record_salience,
    render_salience,
)
from epistrel.orchestrator.jobs.types import ClaimedJob
from epistrel.orchestrator.models import prompts
from epistrel.orchestrator.models.provider_schema import (
    UNION_LIMIT,
    strict_wire_schema,
    union_parameters,
)
from epistrel.orchestrator.models.registry import (
    SALIENCE_DECLARED_VARIANT,
    SALIENCE_DETECTION,
    SalienceInputs,
    SceneContext,
)
from epistrel.orchestrator.structured.render import (
    SALIENCE_INSTRUCTION,
    SalientBeatDecl,
    render_schema,
)
from epistrel.orchestrator.verify import extraction
from tests import commit_support as c
from tests import perception_support as ps
from tests import structured_turn_support as structured
from tests import takeback_support
from tests.auth_support import auth_settings, bearer
from tests.respond_support import body, respond, respond_client
from tests.story_support import WRITE
from tests.summary_support import LEASE_S, worker
from tests.verify_support import stub_models

SCENE = SceneContext(present_entities=["Bobby", "Jenni"], last_beats=[])
KNOCK_TEXT = "Someone knocks at the door."
OPEN_KNOCK = ClaimSketch(subject_text="someone", relation_text="knocked_at", object_text="door")
DECLARED_KNOCK = DeclaredSalient(
    span="Someone knocks at the door", subject="someone", relation="knocked_at", object="the door"
)


def _beat(index: int, kind: str, text_: str, *declared: DeclaredSalient) -> Beat:
    return Beat(index, kind, text_, declared=declared)


def _calls(mal: Any) -> list[Any]:
    return [x for x in mal.stub.calls if x.purpose == SALIENCE_DETECTION.name]


# -- the render schema ---------------------------------------------------------------------------


def _schema(declare: bool, actor: str | None = "a") -> Any:
    return render_schema(
        actor_id=actor, player_id="p", cast_ids=["a", "p"], max_beats=6, declare_salience=declare
    )


def test_render_schema__declares_salience_only_when_asked() -> None:
    """Under ``declared`` the beat may carry ``salient: [{span, proposition_sketch}]`` (an
    observable beat's: the schema's ``think`` and ``latent`` alternatives have none) and the
    render ``characters``, mirroring ``SalienceResult``.

    Complement asserted: without ``declare_salience`` the schema is today's, and a beat that
    declares ``salient`` is refused as an unknown field, as it was."""
    declared = _schema(True)
    found = declared.model_validate(
        {
            "beats": [
                {
                    "kind": "do",
                    "text": KNOCK_TEXT,
                    "salient": [
                        {
                            "span": "Someone knocks",
                            "proposition_sketch": {"subject": "someone", "relation": "knocked"},
                        }
                    ],
                }
            ],
            "characters": ["the stranger"],
        }
    )
    assert isinstance(found.beats[0], SalientBeatDecl)
    assert [s.span for s in found.beats[0].salient] == ["Someone knocks"]
    assert found.declared_characters() == ["the stranger"]
    variants = declared.model_json_schema()["$defs"]["SalientBeatDecl"]["anyOf"]
    with_salient = {
        v["properties"]["kind"]["enum"][0] for v in variants if "salient" in v["properties"]
    }
    assert with_salient == {"say", "do", "narration"}
    assert "characters" in declared.model_json_schema()["properties"]

    plain = _schema(False)
    schema = json.dumps(plain.model_json_schema())
    assert '"salient"' not in schema
    assert "characters" not in plain.model_json_schema()["properties"]
    with pytest.raises(ValidationError):
        plain.model_validate({"beats": [{"kind": "do", "text": KNOCK_TEXT, "salient": []}]})
    assert (
        plain.model_validate({"beats": [{"kind": "do", "text": KNOCK_TEXT}]}).declared_characters()
        == []
    )


def test_render_schema__within_the_union_limit() -> None:
    """ADR-213: the render schema has no strict wire form today (it never goes strict on
    api.anthropic.com), declared or not; were it to have one, it must stay within 16 union-typed
    parameters. The new fields are optional (never required)."""
    for declare in (False, True):
        for actor in ("a", None):
            schema = _schema(declare, actor).model_json_schema()
            wire = strict_wire_schema(schema)
            assert wire is None or union_parameters(wire) <= UNION_LIMIT
    beat = _schema(True).model_json_schema()["$defs"]["SalientBeatDecl"]["anyOf"]
    assert all("salient" not in v["required"] for v in beat)
    assert "characters" not in _schema(True).model_json_schema().get("required", [])


def test_render_prompt__carries_the_instruction_only_when_declared() -> None:
    """The structured and narrator render prompts carry ``SALIENCE_INSTRUCTION`` when the
    inputs ask for it (``salience_instruction``), and not otherwise (complement: today's
    prompt). E-05's declared variant carries the same line verbatim."""
    from epistrel.orchestrator.models.registry import GENERATION, GenerationInputs, PlayerInput

    for variant in ("structured", "narrator"):
        for instruction in ("", SALIENCE_INSTRUCTION):
            inputs = GenerationInputs(
                player_input=PlayerInput(name="Cal", say="Hello."),
                salience_instruction=instruction,
            )
            system = prompts.render(GENERATION, inputs, variant)[0].content
            assert (SALIENCE_INSTRUCTION in system) is bool(instruction), (variant, instruction)
    eval_prompt = prompts.render(
        SALIENCE_DETECTION,
        SalienceInputs(beats=[{"index": 0, "kind": "do", "text": KNOCK_TEXT}]),
        SALIENCE_DECLARED_VARIANT,
    )
    assert SALIENCE_INSTRUCTION in eval_prompt[0].content
    assert (
        SALIENCE_INSTRUCTION
        not in prompts.render(
            SALIENCE_DETECTION, SalienceInputs(beats=[{"index": 0, "kind": "do", "text": "x"}])
        )[0].content
    )


# -- the merge and the gate ----------------------------------------------------------------------


async def test_declared__located_and_merged_with_no_call() -> None:
    """Under ``declared`` a beat's declared span is located in its text (as a model quote is)
    and becomes a reference with its span, beside ``rules_salient``'s; the render's declared
    characters are its characters to model; a beat with an open reference that declared a span
    calls no backstop, so no ``salience_detection`` call is made at all."""
    mal = stub_models()
    beats = [_beat(2, "do", KNOCK_TEXT, DECLARED_KNOCK), _beat(3, "narration", "The kettle hums.")]
    found = await render_salience(
        beats,
        [(beats[0], OPEN_KNOCK)],
        SCENE,
        mode="declared",
        models=mal,
        budget=TurnBudget(max_calls=4),
        characters=["the stranger", "the stranger", " "],
    )
    assert _calls(mal) == []
    assert not found.called
    assert (found.declared, found.unlocated, found.backstop_beats) == (1, 0, 0)
    declared, rule = found.references
    assert declared[0].index == 2
    assert declared[2] == (0, len("Someone knocks at the door"))
    assert declared[1] == c.KNOCK
    assert rule == (beats[0], OPEN_KNOCK, None)
    assert found.characters == ("the stranger",)


async def test_declared__backstop_only_on_an_open_reference_that_declared_nothing() -> None:
    """The backstop (``salience_detection``) is called only for the beats with an open
    reference (``rules_salient``'s condition) that declared nothing, and carries only them; its
    spans merge with the declarations and the rules' references. A declared span not found in
    its beat is dropped and counted, and leaves its beat undeclared.

    Complement asserted: a render with no open reference and no declaration makes no call."""
    mal = stub_models()
    mal.stub.script(SALIENCE_DETECTION.name, [c.salience_answer((2, "Someone knocks", c.KNOCK))])
    lost = DeclaredSalient(span="a letter nobody reads", subject="x", relation="y")
    beats = [
        _beat(2, "narration", KNOCK_TEXT, lost),
        _beat(3, "narration", "The kettle hums."),
        _beat(4, "do", "Jenni lifts a teacup.", DeclaredSalient(span="teacup", relation="r")),
    ]
    found = await render_salience(
        beats,
        [(beats[0], OPEN_KNOCK)],
        SCENE,
        mode="declared",
        models=mal,
        budget=TurnBudget(max_calls=4),
    )
    (call,) = _calls(mal)
    asked = call.messages[-1].content
    assert KNOCK_TEXT in asked
    assert "kettle" not in asked
    assert "teacup" not in asked
    assert found.called
    assert (found.declared, found.unlocated, found.backstop_beats) == (1, 1, 1)
    assert [(b.index, span) for b, _, span in found.references] == [
        (4, (14, 20)),
        (2, (0, 14)),
        (2, None),
    ]

    quiet = stub_models()
    none = await render_salience(
        [_beat(3, "narration", "The kettle hums.")],
        [],
        SCENE,
        mode="declared",
        models=quiet,
        budget=TurnBudget(max_calls=4),
    )
    assert _calls(quiet) == []
    assert none.references == ()
    assert none.backstop_beats == 0


async def test_declared__declarations_stand_when_the_backstop_is_unfunded() -> None:
    """Salience stays optional work: a backstop the budget cannot pay for is
    ``salience_skipped``, and the render's declarations still stand.

    Complement asserted: under ``rules_and_model`` an unfunded call leaves every beat texture,
    the rules' references included (today's behaviour)."""
    mal = stub_models()
    beats = [
        _beat(2, "do", KNOCK_TEXT, DECLARED_KNOCK),
        _beat(3, "narration", "Someone whistles outside."),
    ]
    claims = [(beats[1], ClaimSketch(subject_text="someone", relation_text="whistled"))]
    found = await render_salience(
        beats, claims, SCENE, mode="declared", models=mal, budget=TurnBudget(max_calls=0)
    )
    assert found.degradation == ("salience_skipped",)
    assert [b.index for b, _, _ in found.references] == [2, 3]
    unfunded = await render_salience(
        beats, claims, SCENE, mode="rules_and_model", models=mal, budget=TurnBudget(max_calls=0)
    )
    assert unfunded.degradation == ("salience_skipped",)
    assert unfunded.references == ()


async def test_rules_and_model__declarations_ignored() -> None:
    """Complement: under ``rules_and_model`` a declared span is ignored and the model is called
    as today, its spans and the rules' merged; under ``rules`` nothing is called and only the
    rules' references count."""
    mal = stub_models()
    mal.stub.script(SALIENCE_DETECTION.name, [c.salience_answer((2, "at the door", c.KNOCK))])
    beats = [_beat(2, "do", KNOCK_TEXT, DECLARED_KNOCK)]
    found = await render_salience(
        beats,
        [(beats[0], OPEN_KNOCK)],
        SCENE,
        mode="rules_and_model",
        models=mal,
        budget=TurnBudget(max_calls=4),
    )
    assert len(_calls(mal)) == 1
    assert [span for _, _, span in found.references] == [(15, 26), None]
    assert (found.declared, found.backstop_beats) == (0, 0)

    rules = stub_models()
    only = await render_salience(beats, [(beats[0], OPEN_KNOCK)], SCENE, mode="rules", models=rules)
    assert _calls(rules) == []
    assert [span for _, _, span in only.references] == [None]


async def test_ask_declared__the_eval_variant_locates_as_production() -> None:
    """E-05's declared variant asks ``salience_detection``'s ``declared`` template for the
    render's declaration and locates it exactly as ``declared_salience`` does: a span on a beat
    the request did not carry, or not found in its beat, is unlocated."""
    mal = stub_models()
    answer = {
        "beats": [
            {"beat": 0, "salient": [{"span": "knocks", "proposition_sketch": {"relation": "k"}}]},
            {"beat": 7, "salient": [{"span": "x", "proposition_sketch": {}}]},
            {"beat": 0, "salient": [{"span": "nowhere", "proposition_sketch": {}}]},
        ],
        "characters": ["the stranger"],
    }
    mal.stub.script(SALIENCE_DETECTION.name, [json.dumps(answer)])
    found = await ask_declared(
        [Beat(0, "do", KNOCK_TEXT)], SCENE, models=mal, budget=TurnBudget(max_calls=4)
    )
    (call,) = _calls(mal)
    assert SALIENCE_INSTRUCTION in call.messages[0].content
    assert found.called
    assert [(s.span.beat, s.span.start, s.span.end) for s in found.salient] == [(0, 8, 14)]
    assert sorted(q.span for q in found.unlocated) == ["nowhere", "x"]
    assert found.characters == ("the stranger",)


# -- the commit ----------------------------------------------------------------------------------


@pytest.mark.integration
async def test_declared__a_declared_span_makes_the_ledger_entry(engine: AsyncEngine) -> None:
    """A render's declared span under ``declared``, recorded in the turn's commit, introduces
    the thunk and its ledger entry (FR-COMMIT-3,7 unchanged), and no ``salience_detection`` call
    was made."""
    k = await c.knock_story(engine)
    mal = stub_models()
    beat = c.beat(2, "narration", KNOCK_TEXT)
    beat = Beat(beat.index, beat.kind, beat.text, declared=(DECLARED_KNOCK,))
    found = await render_salience(
        [beat], [], SCENE, mode="declared", models=mal, budget=TurnBudget(max_calls=4)
    )
    assert _calls(mal) == []

    async def step(conn: AsyncConnection, op: Operation) -> Any:
        return await record_salience(
            conn,
            op,
            list(found.references),
            read_set=StructuredReadSet(),
            position=(op.narrative_turn or 0, 0),
        )

    report = await c.in_turn(engine, k.story_id, step)
    assert [r.outcome for r in report.recorded] == ["entry"]
    assert len(await c.rows(engine, "promissory_ledger", k.story_id)) == 1


# -- the shadow sample ---------------------------------------------------------------------------


def test_shadow__missed_spans() -> None:
    """A model span is missed when no span the turn took is on its beat sharing at least half
    of the shorter span (E-05's hit)."""
    taken = [(2, 0, 26)]
    assert samples.missed([(2, 0, 14), (2, 28, 50), (3, 0, 26)], taken) == [(2, 28, 50), (3, 0, 26)]
    assert samples.spans_of([[2, 0, 26], ["x"], [1, 2], [True, 0, 1]]) == [(2, 0, 26)]


_CLAIM = text(
    "UPDATE jobs SET status = 'running', lease_until = :lease, attempt = attempt + 1, "
    "worker_id = 'w:test:0', updated_at = :now "
    "WHERE id = (SELECT id FROM jobs WHERE kind = 'salience_shadow' AND story_id = :s "
    "AND status = 'queued' AND due_at <= :now ORDER BY due_at, id LIMIT 1 "
    "FOR UPDATE SKIP LOCKED) RETURNING *"
)


async def _run_shadow_jobs(engine: AsyncEngine, models: Any, story_id: str) -> list[Any]:
    extraction.bind(models)
    outcomes: list[Any] = []
    try:
        for _ in range(5):
            now = clock.now()
            async with engine.begin() as conn:
                row = (
                    await conn.execute(
                        _CLAIM,
                        {"s": story_id, "now": now, "lease": now + timedelta(seconds=LEASE_S)},
                    )
                ).one_or_none()
            if row is None:
                break
            job = ClaimedJob(
                id=row.id,
                kind=row.kind,
                story_id=row.story_id,
                payload=dict(row.payload or {}),
                attempt=int(row.attempt),
                failures=int(row.failures),
                due_at=row.due_at,
                lease_until=row.lease_until,
                worker_id=row.worker_id,
                coalesce_key=row.coalesce_key,
            )
            outcomes.append(await worker(engine).execute(job))
    finally:
        extraction.bind(None)
    return outcomes


async def _declared(engine: AsyncEngine, story_id: str) -> None:
    settings = {"commitment": {"enabled": True, "salience": "declared"}}
    takeback_support.overridden(story_id, settings)
    await set_overrides(
        engine,
        story_id,
        ProfileOverridesPatch(settings=settings, ignore_warnings=True),
        principal="p-author",
        facts=ps.NO_FACTS,
    )


@pytest.mark.integration
async def test_declared__turn_shadow_sample_and_report(
    pg_url: str, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """End to end under ``declared`` with every turn sampled: the render's prompt carries the
    salience instruction and its declared span becomes the turn's ledger entry with no
    ``salience_detection`` call; the turn report counts the declaration and marks the sample
    pending. The ``salience_shadow`` job then runs the model salience over the turn's beats,
    which finds the declared span and one more: the sample records one missed span, and
    ``GET /admin/evals/salience-shadow`` sums it (it needs the service credential).

    Complement asserted: at a sample rate of 0 the next turn enqueues no job and its report
    carries no ``shadow``."""
    settings = auth_settings(pg_url, model_adapter="stub")
    letter = "A letter lies on the mat."
    text_ = f"{KNOCK_TEXT} {letter}"
    async with respond_client(settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        k = await c.knock_story(engine)
        await _declared(engine, k.story_id)
        start = (await client.get("/admin/settings", headers=bearer())).json()
        rate = start["salience_shadow_sample_rate"]
        assert rate == 0.1  # the default
        put = await client.put(
            "/admin/settings", json={"salience_shadow_sample_rate": 1.0}, headers=WRITE
        )
        assert put.status_code == 200, put.text
        try:
            stub.reset()
            declared = {
                "span": "Someone knocks at the door",
                "proposition_sketch": c.KNOCK.model_dump(mode="json"),
            }
            stub.script(
                "generation",
                [
                    structured.render(structured.beat("do", text_, salient=[declared])),
                    structured.render(
                        structured.beat(
                            "narration",
                            "The mailman knocked at the door.",
                            propositions=[structured.claim("mailman", "knocked_at", "door")],
                        )
                    ),
                ],
            )
            response = await respond(
                client,
                k.story_id,
                body(k.cal, "Did you hear that?", render_character_ids=[k.bobby]),
            )
            assert response.status_code == 200, response.text
            assert not [x for x in stub.calls if x.purpose == SALIENCE_DETECTION.name]
            first_render = next(x for x in stub.calls if x.purpose == "generation")
            assert SALIENCE_INSTRUCTION in first_render.messages[0].content
            commit_report = (await structured.turn_report(engine, k.story_id))["commit"]
            # The declared reference was owed and the follow-up render settled it (#150).
            assert (commit_report["follow_up"]["owed"], commit_report["follow_up"]["path"]) == (
                1,
                "follow_up",
            )
            report = commit_report["salience"]
            assert [(r["beat"], r["outcome"]) for r in report["recorded"]] == [(2, "settled")]
            assert report["declared"]["declared"] == 1
            assert report["declared"]["backstop_calls"] == 0
            assert report["shadow"] == "pending"
            assert report["spans"] == [[2, 0, len("Someone knocks at the door")]]

            stub.script(
                SALIENCE_DETECTION.name,
                [
                    # The narrator's render first (the follow-up's narration): nothing.
                    c.salience_answer(),
                    c.salience_answer(
                        (2, "Someone knocks at the door", c.KNOCK),
                        (2, letter, c.WHY),
                    ),
                ],
            )
            assert len(await _run_shadow_jobs(engine, epistrel.models, k.story_id)) == 1
            sampled = (await structured.turn_report(engine, k.story_id))["commit"]["salience"]
            assert sampled["shadow"] == "sampled"
            assert (sampled["shadow_model"], sampled["shadow_missed"]) == (2, 1)
            start = text_.index(letter)
            assert sampled["shadow_missed_spans"] == [[2, start, start + len(letter)]]

            path = "/admin/evals/salience-shadow"
            answer = await client.get(path, params={"story_id": k.story_id}, headers=bearer())
            assert answer.status_code == 200, answer.text
            got = answer.json()
            assert (got["samples"], got["model_salient"], got["missed"]) == (1, 2, 1)
            assert got["miss_rate"] == 0.5
            assert (got["declared_turns"], got["declared"]) == (1, 1)
            assert set(got) >= {"from", "to"}
            assert (await client.get(path, params={"story_id": k.story_id})).status_code == 401

            # -- complement: rate 0, no sample
            put = await client.put(
                "/admin/settings", json={"salience_shadow_sample_rate": 0.0}, headers=WRITE
            )
            assert put.status_code == 200, put.text
            stub.reset()
            stub.script(
                "generation",
                [structured.render(structured.beat("do", "Bobby shrugs.", salient=[]))],
            )
            again = await respond(
                client, k.story_id, body(k.cal, "Well?", render_character_ids=[k.bobby])
            )
            assert again.status_code == 200, again.text
            later = (await structured.turn_report(engine, k.story_id))["commit"]["salience"]
            assert "shadow" not in later
            assert later["declared"]["declared"] == 0
            assert await _run_shadow_jobs(engine, epistrel.models, k.story_id) == []
        finally:
            await client.put(
                "/admin/settings", json={"salience_shadow_sample_rate": rate}, headers=WRITE
            )
