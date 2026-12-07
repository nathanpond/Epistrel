"""#1163 (FR-VERIFY-13,14, FR-MULTI-11; groundwork for #1164, NFR-PERF-9): a render's check runs
in two phases with no change in behaviour.

Phase A normalizes the declared claims and steps and runs detection layers (a) and (b) over every
group (``ClaimDetector.detect``); phase B runs layer (c), the extraction backstop, over the beats
phase A chose (``ClaimDetector.extract``), then verifies every beat in beat order. ``render`` is
still ``detect`` then ``extract``.

Equivalence: each turn below is played on the stub and its signature (``_signature``: the beats,
each verdict's kind, disposition and claim number, the model calls' purposes in order,
``budget.used_by_kind`` and ``turn_report.detection`` with its ids and shapes masked) is the one
recorded with the code before the split (``origin/milestone/m12-round30`` at ca6bbe64):

- ``clean``: one render of a gesture with nothing flagged (``extraction_mode = gated``);
- ``flagged``: the same gesture, then a line whose uncovered mention flags it, with the stub's
  extraction answer scripted on it;
- ``reaction``: a primary's render narrating a reactive character's nod (#176);
- ``repaired``: a later claim contradicting a minted tray's holder, repaired (#151);
- ``progressive``: a three-primary turn under ``delivery = progressive`` (#1113).

The unit tests call ``detect`` and ``extract`` directly: ``detect`` makes no model call and
names the beats layer (c) will read; ``extract`` makes the one call; ``render`` is the two.
And ``TurnCheck.prefix_ok`` (#1164's seam) refuses a prefix with a beat extraction reads.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.readset import StructuredReadSet
from epistrel.core.resolution.entities import NARRATOR
from epistrel.core.verify.detect import DetectBeat
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.models.stub import StubAdapter
from epistrel.orchestrator.structured import pipeline
from epistrel.orchestrator.verify import extraction
from epistrel.orchestrator.verify.extraction import ClaimDetector, DetectionConfig
from epistrel.testing.determinism import Normalizer
from tests import detection_support as ds
from tests import multi_support as ms
from tests import perception_support as ps
from tests import reactive_support as rs
from tests import testimony_support as ts
from tests import verify_support as vs
from tests.auth_support import auth_settings
from tests.detection_support import claims_answer
from tests.profile_support import store_overrides
from tests.respond_support import body, respond, respond_client
from tests.story_support import WRITE
from tests.structured_turn_support import beat, render, structured_story, turn_report

pytestmark = pytest.mark.integration

SMILE = "Maren smiles at the window."
COUSIN = "Linda is my cousin."
TRAY = "Maren holds the tray."
SHRUG = "Maren shrugs at the tray."
NOD = "Bobby nods slowly."
WAIT = "I think we wait."
BOBBY = "Bobby taps the brass key against the desk."
JENNI = "Jenni says the lamp has been on all night."
DOT = "Dot says hello to everyone."


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


def extracted(span: str, subject: str, predicate: str, obj: str | None, **more: Any) -> Any:
    return {
        "beat": 0,
        "span": span,
        "subject": subject,
        "predicate": predicate,
        "object": obj,
        "time": None,
        "polarity": "affirmed",
        "confidence": 1.0,
        **more,
    }


@dataclass
class Played:
    """One turn's answer, its ``turn_report`` and the stub's calls' purposes, in order."""

    response: dict[str, Any]
    report: dict[str, Any]
    purposes: list[str]


async def _play(
    client: Any, engine: AsyncEngine, stub: StubAdapter, story: str, **req: Any
) -> Played:
    answer = await respond(client, story, body(**req))
    assert answer.status_code == 200, answer.text
    return Played(answer.json(), await turn_report(engine, story), [c.purpose for c in stub.calls])


async def _gated(client: Any, engine: AsyncEngine) -> tuple[str, dict[str, str]]:
    story, ids = await structured_story(client, "Wren", "Maren", "Linda")
    await store_overrides(engine, story, {"verification": {"extraction_mode": "gated"}})
    return story, ids


async def clean(client: Any, engine: AsyncEngine, stub: StubAdapter) -> Played:
    story, ids = await _gated(client, engine)
    stub.reset()
    stub.script("generation", [render(beat("do", SMILE))])
    return await _play(client, engine, stub, story, actor=ids["Wren"], say="Hm?")


async def flagged(client: Any, engine: AsyncEngine, stub: StubAdapter) -> Played:
    story, ids = await _gated(client, engine)
    stub.reset()
    stub.script("generation", [render(beat("do", SMILE), beat("say", COUSIN, intent="sincere"))])
    stub.script(
        "extraction_backstop",
        [claims_answer(extracted("Linda is my cousin", "Linda", "cousin_of", "Maren"))],
    )
    return await _play(client, engine, stub, story, actor=ids["Wren"], say="Well?")


async def reaction(client: Any, engine: AsyncEngine, stub: StubAdapter) -> Played:
    b = await rs.bar(client, engine, item=ts.PARCEL)
    stub.reset()
    ms.renders_for(
        stub,
        "Jenni",
        rs.render(beat("say", WAIT, intent="sincere"), reactions=[rs.reaction(b["Bobby"], NOD)]),
    )
    played = await _play(
        client,
        engine,
        stub,
        b.story_id,
        actor=b["Cal"],
        say="Jenni, what now?",
        render_character_ids=[b["Jenni"]],
    )
    narrated = await rs.narrated(engine, b.story_id)
    assert [(n.character_id, n.text) for n in narrated] == [(b["Bobby"], NOD)]
    return played


async def repaired(client: Any, engine: AsyncEngine, stub: StubAdapter) -> Played:
    story, ids = await structured_story(client, "Wren", "Maren")
    stub.reset()
    stub.script("generation", [render(beat("do", TRAY))])
    stub.script(
        "extraction_backstop",
        [claims_answer(extracted("holds the tray", "Maren", "holds", "the_tray"))],
    )
    await _play(client, engine, stub, story, actor=ids["Wren"], say="And then?")
    stub.reset()
    stub.script("generation", [render(beat("do", SHRUG))])
    stub.script(
        "extraction_backstop",
        [
            claims_answer(
                extracted("shrugs at the tray", "Maren", "holds", "the tray", polarity="negated")
            )
        ],
    )
    played = await _play(client, engine, stub, story, actor=ids["Wren"], say="So?")
    assert played.report["repairs"]
    return played


async def progressive(client: Any, engine: AsyncEngine, stub: StubAdapter) -> Played:
    story, ids = await structured_story(client, "Cal", "Bobby", "Jenni", "Dot")
    await ms.per_character(engine, story)
    study = await ps.place_entity(engine, story, "study")
    for name in ("Cal", "Bobby", "Jenni", "Dot"):
        await ps.put(engine, story, ids[name], study)
    patched = await client.patch(
        f"/stories/{story}/settings", json={"delivery": "progressive"}, headers=WRITE
    )
    assert patched.status_code == 200, patched.text
    stub.reset()
    ms.renders_for(stub, "Bobby", ms.render(beat("do", BOBBY)))
    ms.renders_for(stub, "Jenni", ms.render(beat("say", JENNI, intent="sincere")))
    ms.renders_for(stub, "Dot", ms.render(beat("say", DOT, intent="sincere")))
    return await _play(
        client,
        engine,
        stub,
        story,
        actor=ids["Cal"],
        say="Who is here?",
        render_character_ids=[ids["Bobby"], ids["Jenni"], ids["Dot"]],
    )


Scenario = Callable[[Any, AsyncEngine, StubAdapter], Awaitable[Played]]
SCENARIOS: dict[str, Scenario] = {
    "clean": clean,
    "flagged": flagged,
    "reaction": reaction,
    "repaired": repaired,
    "progressive": progressive,
}

_SHAPE = re.compile(r"^[0-9a-f]{32}$")
_REGENERATION = re.compile(r"\[stub regeneration [0-9a-f]+\]")
RECORDED = Path(__file__).parents[1] / "fixtures" / "m12_1163_two_phase.json"
"""Each scenario's signature, recorded with the code before the split (synthetic text only)."""


def _masked(value: Any) -> Any:
    """``value`` with its ids numbered by first appearance (``Normalizer``) and its claim shapes
    (digests of ids) masked."""
    found = Normalizer()(value)
    return json.loads(
        json.dumps(found),
        object_hook=lambda d: {
            k: ("«shape»" if isinstance(v, str) and _SHAPE.match(v) else v) for k, v in d.items()
        },
    )


def _signature(played: Played) -> dict[str, Any]:
    """What the split must not change (see the module docstring). A stub regeneration's line
    (a digest of its prompt) is masked: the repair is in ``purposes`` and ``used_by_kind``; so
    is the extraction shadow sample (``detection.shadow``), a draw seeded from the operation id
    (``shadow_sampled``), which differs from run to run."""
    report = played.report
    detection = {**report["detection"], "shadow": None}
    return {
        "beats": [
            [b["beat"], b["kind"], _REGENERATION.sub("«regeneration»", b["text"])]
            for b in played.response["beats"]
        ],
        "verdicts": [
            [int(v["claim_id"].rsplit(":", 1)[1]), v["kind"], v["disposition"]]
            for v in report["verify"]["verdicts"]
        ],
        "purposes": played.purposes,
        "used_by_kind": report["budget"]["used_by_kind"],
        "detection": _masked(detection),
    }


def _recorded(name: str) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(RECORDED.read_text())[name]
    return found


async def _played(settings: Settings, engine: AsyncEngine, name: str) -> dict[str, Any]:
    async with respond_client(settings, engine) as (client, epistrel):
        return _signature(await SCENARIOS[name](client, engine, epistrel.models.stub))


@pytest.mark.parametrize("name", list(SCENARIOS))
async def test_m12_1163_equivalent(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None, name: str
) -> None:
    """Each turn's signature is the one recorded before the split (see the module docstring)."""
    assert await _played(stub_settings, engine, name) == _recorded(name)


@pytest.mark.parametrize("name", list(SCENARIOS))
async def test_m12_1163_lead_verified_first(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    """#1164's seam: every check verifies its longest settled prefix (``prefix_ok``) between
    the phases (``verify_to``), then finishes. No stub turn here makes a model call while it
    verifies, so the signature is still the recorded one; ``verify_to`` refuses a prefix
    holding a beat layer (c) reads (``flagged``: beat 3) and changes nothing when it does."""
    leads: list[tuple[int, int]] = []

    async def leading(
        db: AsyncEngine, models: Any, story_id: str, read: Any, rendered: Any, **kwargs: Any
    ) -> pipeline.Checked:
        async with pipeline.turn_check(db, models, story_id, read, rendered, **kwargs) as check:
            numbers = sorted({b.index for group in check.groups for b in group})
            lead = 0
            for number in numbers:
                if not check.prefix_ok(number):
                    with pytest.raises(ValueError, match="phase A"):
                        await check.verify_to(number)
                    break
                lead = number
            if lead:
                await check.verify_to(lead)
                assert check.verified_through == lead
                assert {c.claim.beat for c in check.checked} <= set(range(1, lead + 1))
            leads.append((lead, numbers[-1] if numbers else 0))
            return await check.finish()

    monkeypatch.setattr(pipeline, "check_turn", leading)
    assert await _played(stub_settings, engine, name) == _recorded(name)
    assert any(lead for lead, _ in leads)
    if name == "flagged":
        assert (2, 3) in leads  # the input and the gesture; the flagged line waits


def _beats(speaker: str) -> list[DetectBeat]:
    return [
        DetectBeat(1, "say", "Marcus is my cousin.", speaker),
        DetectBeat(2, "narration", "Linda smiles at the fire.", NARRATOR),
    ]


async def _detector(
    engine: AsyncEngine, story_id: str, beats: Sequence[DetectBeat], **config: Any
) -> tuple[ClaimDetector, Any]:
    async with engine.connect() as conn:
        found = replace(await DetectionConfig.load(conn, story_id), **config)
        env = await extraction.load_env(
            conn,
            story_id,
            StructuredReadSet(),
            position=(2, 0),
            speakers=[b.speaker for b in beats],
            config=found,
        )
    models = vs.stub_models()
    return ClaimDetector(found, env, models=models, budget=TurnBudget()), models


async def test_m12_1163_detect_then_extract(engine: AsyncEngine) -> None:
    """``detect`` runs layers (a) and (b) with no model call and names the beats layer (c) will
    read (``gated``: the line whose uncovered mention flags it); ``extract`` makes the one call
    over them and merges its claims; ``render`` on a second detector is the same outcome."""
    t = await ds.tavern_story(engine, mode="gated")
    beats = _beats(t.linda)
    detector, models = await _detector(engine, t.story_id, beats)
    answer = claims_answer(extracted("Marcus is my cousin", "Marcus", "cousin_of", "Linda"))
    models.stub.script("extraction_backstop", [answer])
    detected = detector.detect(beats, (2, 0))
    assert models.stub.calls == []
    assert (detected.on, detected.chosen, detected.extracts) == (True, (1,), True)
    assert [b.beat for b in detected.detection.beats] == [1, 2]
    outcome = await detector.extract(detected, operation_id="op-1163")
    assert [c.purpose for c in models.stub.calls] == ["extraction_backstop"]
    assert outcome.called
    assert outcome.extraction == {1: "ran", 2: "skipped"}
    assert "extraction" in {c.layer for c in outcome.claims}
    assert detector.outcomes == [outcome]

    again, models = await _detector(engine, t.story_id, beats)
    models.stub.script("extraction_backstop", [answer])
    rendered = await again.render(beats, (2, 0), operation_id="op-1163")
    assert rendered == outcome


async def test_m12_1163_detect_chooses_by_mode(engine: AsyncEngine) -> None:
    """``always`` chooses every beat; a level without extraction chooses none (``on`` false),
    and its ``extract`` makes no call and records ``off``; ``gated`` with nothing flagged
    chooses none and makes no call (``skipped``)."""
    t = await ds.tavern_story(engine)
    beats = _beats(t.linda)
    always, _ = await _detector(engine, t.story_id, beats)
    assert always.detect(beats, (2, 0)).chosen == (1, 2)
    declared, models = await _detector(engine, t.story_id, beats, level="declared")
    found = declared.detect(beats, (2, 0))
    assert (found.on, found.chosen, found.extracts) == (False, (), False)
    outcome = await declared.extract(found, operation_id="op-1163")
    assert (outcome.extraction, outcome.called) == ({1: "off", 2: "off"}, False)
    quiet = [DetectBeat(2, "narration", "Linda smiles at the fire.", NARRATOR)]
    gated, models = await _detector(engine, t.story_id, quiet, extraction_mode="gated")
    found = gated.detect(quiet, (2, 0))
    assert (found.on, found.chosen) == (True, ())
    outcome = await gated.extract(found, operation_id="op-1163")
    assert (outcome.extraction, outcome.called) == ({2: "skipped"}, False)
    assert models.stub.calls == []
