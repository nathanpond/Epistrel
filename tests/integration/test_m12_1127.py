"""A character's own ``do`` at a fixture of the place it stands in is not a move (#1127,
ADR-234; FR-VERIFY-3, FR-VERIFY-8, FR-PROP-10).

E-06 on hosted ``claude-haiku-5-5`` (run ``19e99fcfd4ca``): about half of the regenerations came
from one false positive. "Maren wipes down the counter with a rag" while canon has ``Maren
located_at the common room``: the render declared nothing, the extraction backstop named
``Maren located_at the counter``, "the counter" was minted as a new place (#479), the
functional-key rule found two places no containment fact relates (``uncertain(world_knowledge)``)
and the entailment model answered ``contradicted``, so the beat was regenerated.

Now such a claim takes ``pass`` with no entailment call: the beat commits as rendered, the claim
is recorded ``uncertain`` / ``world_knowledge`` / ``pass``, and nothing is canonized (Maren is
still in the common room, and "the counter" is not created).

Complements: being at a different *known* place with no move stated still escalates (and,
contradicted, is regenerated), or is contradicted with no call when containment facts separate
the two places; another character's position at a fixture is checked as before. (A stated move,
"Maren goes up to her room", is #518's ``fluent_change`` and is unchanged.)
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.propositions.vocabulary import LOCATED_AT
from tests import perception_support as ps
from tests.auth_support import auth_settings
from tests.detection_support import claims_answer
from tests.escalation_support import entailment
from tests.event_support import rows
from tests.respond_support import body, respond, respond_client
from tests.structured_turn_support import beat, render, structured_story, turn_report

pytestmark = pytest.mark.integration

COUNTER = "Maren wipes down the counter with a rag."
UPSTAIRS = "Maren folds the linen in her room."
REWRITE = "Maren nods."


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


def extracted(span: str, subject: str, obj: str) -> dict[str, Any]:
    return {
        "beat": 0,
        "span": span,
        "subject": subject,
        "predicate": "located_at",
        "object": obj,
        "time": None,
        "polarity": "affirmed",
        "confidence": 0.6,
    }


async def _placed(client: Any, engine: AsyncEngine) -> tuple[str, dict[str, str], str]:
    """A Wren/Maren story with both placed in the common room (the author's canon); the story,
    the character ids and the common room's id."""
    story, ids = await structured_story(client, "Wren", "Maren")
    room = await ps.place_entity(engine, story, "the common room")
    for who in ids.values():
        await ps.put(engine, story, who, room)
    return story, ids, room


async def _turn(
    client: Any,
    stub: Any,
    story: str,
    player: str,
    rendered: dict[str, Any],
    *claims: dict[str, Any],
    verdict: str = "contradicted",
) -> dict[str, Any]:
    """One turn whose render is ``rendered`` (a ``do`` beat), whose extraction answers
    ``claims`` and whose entailment call, if one is made, answers ``verdict``."""
    stub.reset()
    stub.script("generation", [render(rendered)])
    stub.script("extraction_backstop", [claims_answer(*claims)])
    stub.script("entailment", [entailment(verdict)] * 4)
    stub.script("regeneration", [render_rewrite()] * 4)
    response = await respond(client, story, body(player, "What news?"))
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def render_rewrite() -> str:
    return json.dumps({"text": REWRITE, "propositions": []})


def _calls(stub: Any, purpose: str) -> list[Any]:
    return [c for c in stub.calls if c.purpose == purpose]


def _located(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [v for v in report["verify"]["verdicts"] if v.get("reason") == "world_knowledge"]


async def _placements(engine: AsyncEngine, story: str, who: str) -> list[Any]:
    return await rows(
        engine,
        "SELECT e.canonical_name FROM facts f JOIN propositions p ON p.id = f.proposition_id "
        "JOIN entities e ON e.id = p.object_id WHERE f.story_id = :s AND f.subject_id = :w "
        "AND f.predicate_id = :p AND f.tx_to IS NULL",
        s=story,
        w=who,
        p=LOCATED_AT,
    )


async def _named(engine: AsyncEngine, story: str, name: str) -> list[Any]:
    return await rows(
        engine,
        "SELECT id FROM entities WHERE story_id = :s AND lower(canonical_name) = :n",
        s=story,
        n=name,
    )


@pytest.mark.parametrize("fixture", ["the counter", "window", "the_bar"])
async def test_a_fixture_of_the_room_is_not_a_move(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None, fixture: str
) -> None:
    """The E-06 trace's claims (the render declared nothing; the extraction backstop named the
    fixture): no entailment call, no regeneration, released as rendered, recorded ``pass``,
    nothing canonized; Maren's placement is still the common room and no fixture place is
    created."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids, _ = await _placed(client, engine)
        played = await _turn(
            client,
            stub,
            story,
            ids["Wren"],
            beat("do", COUNTER),
            extracted("Maren wipes down the counter", "Maren", fixture),
        )
        assert _calls(stub, "entailment") == []
        assert _calls(stub, "regeneration") == []
        assert played["message"]["text"] == f"*{COUNTER}*"
        report = await turn_report(engine, story)
        assert "repairs" not in report
        (verdict,) = _located(report)
        assert (verdict["kind"], verdict["disposition"]) == ("uncertain", "pass")
        assert report["uncertain_claims"] == []
        assert report["commit"]["canonized"] == 0
        assert [r.canonical_name for r in await _placements(engine, story, ids["Maren"])] == [
            "the common room"
        ]
        assert await _named(engine, story, fixture.replace("_", " ")) == []


async def test_a_move_to_another_known_place_is_still_caught(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """Complement: "her room" is a place the story holds, with no containment fact, so the
    claim still escalates; the model's ``contradicted`` regenerates the beat."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids, _ = await _placed(client, engine)
        await ps.place_entity(engine, story, "her room")
        played = await _turn(
            client,
            stub,
            story,
            ids["Wren"],
            beat("do", UPSTAIRS),
            extracted("folds the linen in her room", "Maren", "her room"),
        )
        assert _calls(stub, "entailment")
        assert _calls(stub, "regeneration")
        assert played["message"]["text"] != f"*{UPSTAIRS}*"
        report = await turn_report(engine, story)
        assert report["repairs"]
        assert [r.canonical_name for r in await _placements(engine, story, ids["Maren"])] == [
            "the common room"
        ]


async def test_a_move_between_contained_places_is_contradicted_with_no_call(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """Complement: both rooms are inside the inn and neither contains the other, so #140's
    functional-key rule contradicts the claim itself: no entailment call, regenerated."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids, room = await _placed(client, engine)
        inn = await ps.place_entity(engine, story, "the inn")
        upstairs = await ps.place_entity(engine, story, "her room")
        await ps.inside(engine, story, room, inn)
        await ps.inside(engine, story, upstairs, inn)
        played = await _turn(
            client,
            stub,
            story,
            ids["Wren"],
            beat("do", UPSTAIRS),
            extracted("folds the linen in her room", "Maren", "her room"),
        )
        assert _calls(stub, "entailment") == []
        assert played["message"]["text"] != f"*{UPSTAIRS}*"
        report = await turn_report(engine, story)
        kinds = [(v["kind"], v.get("rule")) for v in report["verify"]["verdicts"]]
        assert ("contradicted", "functional_key") in kinds, kinds
        assert report["repairs"]


async def test_another_characters_place_at_a_fixture_is_checked_as_before(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """Complement: Maren's render placing Wren (the player's character) at a fixture is not
    Maren's own position, so it is not passed: it is checked and repaired as before."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids, _ = await _placed(client, engine)
        text = "Wren settles into the armchair by the window."
        played = await _turn(
            client,
            stub,
            story,
            ids["Wren"],
            beat("do", text),
            extracted("settles into the armchair by the window", "Wren", "the armchair"),
        )
        report = await turn_report(engine, story)
        assert not any(v.get("disposition") == "pass" for v in report["verify"]["verdicts"])
        assert report["repairs"]
        assert played["message"]["text"] != f"*{text}*"


async def test_a_say_at_a_fixture_is_checked_as_before(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """#1211 (#1127, ADR-234): the fixture rule is scoped to a ``do`` beat. Maren *saying*
    "I'm over by the counter." with an extracted ``Maren located_at the counter`` is not
    position texture: the claim is not passed, the entailment model's ``contradicted`` stands
    and the beat is regenerated."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids, _ = await _placed(client, engine)
        text = "I'm over by the counter."
        played = await _turn(
            client,
            stub,
            story,
            ids["Wren"],
            beat("say", text),
            extracted("I'm over by the counter", "Maren", "the counter"),
        )
        report = await turn_report(engine, story)
        located = _located(report)
        assert located, report["verify"]["verdicts"]
        assert not any(v.get("disposition") == "pass" for v in located), located
        assert any(v["kind"] == "contradicted" for v in report["verify"]["verdicts"]), report[
            "verify"
        ]["verdicts"]
        assert _calls(stub, "entailment")
        assert _calls(stub, "regeneration")
        assert report["repairs"]
        assert text not in played["message"]["text"]
        assert [r.canonical_name for r in await _placements(engine, story, ids["Maren"])] == [
            "the common room"
        ]


def test_only_a_world_knowledge_uncertainty_is_position_texture() -> None:
    """#1229 item 2 (ADR-275): ``_within_place`` takes only an ``uncertain(world_knowledge)``
    verdict. An ``uncertain(unresolved_time)`` ``located_at`` of the speaker at a minted place,
    on a ``do`` beat, is not position texture: it is escalated as before, never passed with no
    entailment call. Fails when the reason clause is dropped."""
    from types import SimpleNamespace

    from epistrel.core.ids import new_ulid
    from epistrel.core.verify.permission import Asserter
    from epistrel.core.verify.rules import Verdict, VerdictKind, VerdictReason
    from epistrel.orchestrator.verify.verifier import Verifier
    from tests.novelty_support import claim as proposition

    maren, counter = new_ulid(), new_ulid()
    claim = proposition(maren, LOCATED_AT, counter)
    holder = SimpleNamespace(introductions=SimpleNamespace(minted=frozenset({counter})))
    speaker = Asserter("character", maren)

    def within(reason: VerdictReason) -> bool:
        verdict = Verdict(VerdictKind.UNCERTAIN, reason)
        return Verifier._within_place(holder, claim, verdict, speaker, "do")  # type: ignore[arg-type]

    assert within(VerdictReason.WORLD_KNOWLEDGE)
    assert not within(VerdictReason.UNRESOLVED_TIME)
