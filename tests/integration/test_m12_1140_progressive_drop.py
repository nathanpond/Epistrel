"""#1140 (ADR-243, amending ADR-236; FR-REPAIR-5(b), FR-EXT-16, FR-RESP-1): under ``delivery:
progressive`` the drop rule holds across stages, and nothing delivered is retracted.

Ada and Bo are the primaries, the narrator renders the player's ``do`` with the first one, and
Bo's knock owes a follow-up render.

- ``test_m12_1140_held_until_follow_up``: the narrator's narration fails and ends as its safe
  fallback line, in Ada's part. Ada's part is held: no speaker stage commits before the
  follow-up has rendered. The follow-up narrates a real line, the fallback line is dropped
  (``speaker_has_line``, the narrator's), and then Ada's and Bo's stages commit in order,
  Ada's without the fallback line. The committed turn, the stream's parts and the response
  hold only the real lines; each part as it committed is its beats in the committed turn
  (``tests.progressive_support.Probe``). Complement (``whole``): the same turn under ``whole``
  commits the same beats.
- ``test_m12_1140_lone_fallback``: complement: no follow-up, so the narrator has no other line.
  The held parts commit when the turn has rendered everything, and the fallback line is
  delivered in Ada's part and committed.
- ``test_m12_1140_no_fallback_is_not_held``: complement: with no fallback line Ada's stage
  commits before Bo renders and Bo's before the follow-up renders, as before ADR-243.
- ``test_m12_1140_rebase_after_a_held_stage`` (ADR-239's rebase): as in the first test, but a
  read-set conflict at Bo's stage commit regenerates from Bo's stage, and Bo now says a line
  (no follow-up). Ada's stage committed without the dropped fallback line, and the state the
  turn restarts from is Ada's as it committed (``pipeline.without_dropped``), so the fallback
  line is not committed after all inside Ada's delivered part: Ada is rendered once, Bo twice,
  and the turn holds Ada's and Bo's lines only.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core import delivery
from epistrel.core.concurrency import Regenerate, RevalidationState
from epistrel.core.concurrency import decide as original_decide
from epistrel.core.events.operation import Operation
from epistrel.orchestrator.structured import pipeline, progressive
from tests import commit_support
from tests import effect_support as es
from tests import multi_support as ms
from tests.auth_support import auth_settings
from tests.event_support import rows
from tests.integration import test_i_12 as i_12
from tests.progressive_support import Probe
from tests.respond_support import body, respond, respond_client
from tests.story_support import READ, WRITE
from tests.structured_turn_support import beat, claim

pytestmark = pytest.mark.integration

EVENING = "Evening."
BO_SAYS = "Quiet night."
SETTLE = "## Settle now"
SPEAKER = "speaker"


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


async def _story(client: Any, engine: AsyncEngine, delivery_: str) -> tuple[str, dict[str, str]]:
    story, ids = await i_12._knock_story(client, engine, "per_character")
    patched = await client.patch(
        f"/stories/{story}/settings", json={"delivery": delivery_}, headers=WRITE
    )
    assert patched.status_code == 200, patched.text
    return story, ids


def _script(stub: Any, *, failing: bool, knock: bool) -> None:
    """The narrator narrates (a failing beat when ``failing``), Ada says ``EVENING``, and Bo
    knocks (owing a follow-up that narrates ``MAILMAN``) or says ``BO_SAYS``."""
    stub.reset()
    # The first match wins: the follow-up's prompt also holds the narrator's marker.
    stub.when(
        SETTLE,
        es.render(
            beat("narration", i_12.MAILMAN, propositions=[claim("mailman", "knocked_at", "door")])
        ),
        purpose="generation",
    )
    if failing:
        i_12._failing_narration(stub)
    else:
        es.narrator(stub, es.render(beat("narration", "Rain taps the window.")))
    ms.renders_for(stub, "Ada", ms.render(beat("say", EVENING, intent="sincere")))
    bo = beat("do", i_12.KNOCK_TEXT) if knock else beat("say", BO_SAYS, intent="sincere")
    ms.renders_for(stub, "Bo", ms.render(bo))
    if knock:
        stub.when(
            i_12.KNOCK_TEXT,
            commit_support.salience_answer((4, i_12.KNOCK_TEXT, commit_support.KNOCK)),
            purpose="salience_detection",
        )


def _renders_so_far(stub: Any) -> dict[str, int]:
    """How many follow-up and Bo renders the stub has answered."""
    prompts = [
        "\n".join(m.content for m in c.messages) for c in stub.calls if c.purpose == "generation"
    ]
    return {
        "follow_up": sum(1 for p in prompts if SETTLE in p),
        "bo": sum(1 for p in prompts if "## You are Bo\n" in p),
    }


@contextmanager
def _speaker_commits(monkeypatch: pytest.MonkeyPatch, stub: Any) -> Iterator[list[Any]]:
    """Each speaker stage's commit, in order: its part and what had rendered by then."""
    found: list[Any] = []
    original = Operation.commit

    async def commit(self: Operation, decide: Any = None) -> None:
        speakers = [e for e in self._stages if e.get("stage") == SPEAKER]
        await original(self, decide)
        found.extend((int(e["part"]), _renders_so_far(stub)) for e in speakers)

    monkeypatch.setattr(Operation, "commit", commit)
    yield found


async def _committed(engine: AsyncEngine, story: str) -> list[str]:
    found = await rows(
        engine,
        "SELECT payload->>'text' AS text FROM events WHERE story_id = :s "
        "AND type LIKE 'beat_%' AND beat > 1 ORDER BY beat",
        s=story,
    )
    return [r.text for r in found]


async def _turn_op(engine: AsyncEngine, story: str) -> Any:
    (op,) = await rows(
        engine,
        "SELECT operation_id, stage_log FROM operations WHERE story_id = :s AND kind = 'turn'",
        s=story,
    )
    return op


async def _speaker_log(engine: AsyncEngine, story: str) -> list[tuple[str, int]]:
    op = await _turn_op(engine, story)
    return [(e["character_id"], e["last_beat"]) for e in op.stage_log if e["stage"] == SPEAKER]


async def _stream(client: Any, operation_id: str) -> list[list[str]]:
    """The texts of each ``speaker_delivered`` part of a finished turn's stream."""
    answer = await client.get(f"/operations/{operation_id}/stream", headers=READ)
    assert answer.status_code == 200, answer.text
    parts: list[list[str]] = []
    for block in answer.text.split("\n\n"):
        lines = dict(
            line.partition(": ")[::2] for line in block.splitlines() if line and line[0] != ":"
        )
        if lines.get("event") == delivery.SPEAKER_DELIVERED:
            parts.append([b["text"] for b in json.loads(lines["data"])["beats"]])
    return parts


def _turn(ids: dict[str, str]) -> dict[str, Any]:
    return body(ids["Wren"], None, do="looks around", render_character_ids=[ids["Ada"], ids["Bo"]])


async def test_m12_1140_held_until_follow_up(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    real = [EVENING, i_12.KNOCK_TEXT, i_12.MAILMAN]
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _story(client, engine, "progressive")
        _script(stub, failing=True, knock=True)
        probe = Probe()
        with (
            _speaker_commits(monkeypatch, stub) as commits,
            progressive.observe_settles(probe.observe),
        ):
            answer = await respond(client, story, _turn(ids))
        assert answer.status_code == 200, answer.text
        played = answer.json()
        # Held: neither stage committed before the follow-up rendered; then both, in order.
        assert commits == [(0, {"follow_up": 1, "bo": 1}), (1, {"follow_up": 1, "bo": 1})]
        assert await _committed(engine, story) == real
        assert await _speaker_log(engine, story) == [(ids["Ada"], 3), (ids["Bo"], 4)]
        assert i_12._texts(played) == real
        assert i_12.NARRATOR_FALLBACK not in played["message"]["text"]
        (entry,) = [d for d in i_12._repair_details(played) if d["step"] == "repair_dropped"]
        assert (entry["beat"], entry["cause"], entry["character_id"]) == (
            2,
            "speaker_has_line",
            None,
        )
        operation_id = (await _turn_op(engine, story)).operation_id
        assert await _stream(client, operation_id) == [
            [EVENING],
            [i_12.KNOCK_TEXT],
            [i_12.MAILMAN],
        ]
        assert [[b.beat for b in p.beats] for p in probe.parts[operation_id]] == [
            [3],
            [4],
        ]
        assert await probe.check(engine) == 2

        # Complement: the same turn under ``whole`` commits the same beats.
        story, ids = await _story(client, engine, "whole")
        _script(stub, failing=True, knock=True)
        answer = await respond(client, story, _turn(ids))
        assert answer.status_code == 200, answer.text
        assert await _committed(engine, story) == real


async def test_m12_1140_lone_fallback(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _story(client, engine, "progressive")
        _script(stub, failing=True, knock=False)
        with _speaker_commits(monkeypatch, stub) as commits:
            answer = await respond(client, story, _turn(ids))
        assert answer.status_code == 200, answer.text
        played = answer.json()
        assert [part for part, _ in commits] == [0, 1]
        assert commits[0][1]["bo"] == 1  # Ada's stage waited for Bo's render
        kept = [i_12.NARRATOR_FALLBACK, EVENING, BO_SAYS]
        assert await _committed(engine, story) == kept
        assert i_12._texts(played) == kept
        assert "safe_fallback" in played["degradation"]
        assert "repair_dropped" not in played["degradation"]
        assert await _stream(client, (await _turn_op(engine, story)).operation_id) == [
            [i_12.NARRATOR_FALLBACK, EVENING],
            [BO_SAYS],
        ]


async def test_m12_1140_no_fallback_is_not_held(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _story(client, engine, "progressive")
        _script(stub, failing=False, knock=True)
        with _speaker_commits(monkeypatch, stub) as commits:
            answer = await respond(client, story, _turn(ids))
        assert answer.status_code == 200, answer.text
        assert commits == [(0, {"follow_up": 0, "bo": 0}), (1, {"follow_up": 0, "bo": 1})]
        assert await _committed(engine, story) == [
            "Rain taps the window.",
            EVENING,
            i_12.KNOCK_TEXT,
            i_12.MAILMAN,
        ]


async def test_m12_1140_rebase_after_a_held_stage(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    calls: list[RevalidationState] = []
    stub: Any = None

    def touched_at_bos_stage(state: RevalidationState) -> Any:
        calls.append(state)
        if len(calls) == 2:  # Bo's stage, right after Ada's in the same release
            # The regenerated Bo says a line instead of knocking: no follow-up this time.
            stub._when.insert(
                0,
                (
                    ("## You are Bo\n",),
                    ms.render(beat("say", BO_SAYS, intent="sincere")),
                    "generation",
                ),
            )
            return Regenerate(reason="read_set_touched", touched=("canon",))
        return original_decide(state)

    monkeypatch.setattr(pipeline, "revalidation_decide", touched_at_bos_stage)
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _story(client, engine, "progressive")
        _script(stub, failing=True, knock=True)
        probe = Probe()
        with progressive.observe_settles(probe.observe):
            answer = await respond(client, story, _turn(ids))
        assert answer.status_code == 200, answer.text
        assert len(ms.render_prompts(stub, "Ada")) == 1  # committed: never re-rendered
        assert len(ms.render_prompts(stub, "Bo")) == 2  # regenerated from its stage
        assert await _committed(engine, story) == [EVENING, BO_SAYS]
        assert await _speaker_log(engine, story) == [(ids["Ada"], 3), (ids["Bo"], 4)]
        assert i_12.NARRATOR_FALLBACK not in answer.json()["message"]["text"]
        assert await probe.check(engine) == 2
