"""#1092 (FR-MULTI-9,11, FR-GUARD-6, FR-MODEL-6,7, NFR-QUAL-5; invariant 3): a steered council
opener never fails the whole turn on a render's structure, and a render that never validates is
recorded where it can be read after the fact.

The shape of SocialGambit's ``HostDirections`` opener: Wren (the player), the host Jasper and
the contestants Flynn and Malik, under per-character renders. An ephemeral steer is pending
("Jasper opens tribal council … asks Flynn how the last few days have been. Flynn answers."),
Jasper is the turn's actor (a ``say`` and a ``do``) and ``render_character_ids`` is [Jasper,
Flynn].

- ``test_the_host_answering_for_flynn__dropped``: the steer asks for Flynn's answer, and Jasper's
  render writes it as a ``say`` attributed to Flynn on every attempt. The first attempt is
  refused with the dedicated correction (``render.FOREIGN_ACTOR_CORRECTION``), the second has the
  foreign beat dropped while Jasper's own line stands: 200, ``foreign_beat_dropped``, Flynn's
  own render speaks, the dropped line is in no beat. Complement: a beat naming Jasper by name
  (not id) is his own and passes with no degradation.
- ``test_a_primary_that_never_validates__degrades``: Jasper's render never validates (only a
  ``think``, every attempt). The turn is 200: Jasper releases his safe fallback line, Flynn's
  render stands, the turn reports ``safe_fallback`` (cause ``invalid_structure``) and
  ``render_invalid_structure``, and ``turn_report.structure_failures`` names the render, the
  reason, the attempts and the content-free structural code; one WARNING line carries the same,
  never a scripted text, the steer or a name. Complement: a valid opener has none of these.
- ``test_a_single_primary_render__still_fails_and_is_recorded``: with one primary the turn still
  fails 503 ``invalid_structure`` (#157, E-07), and the failed operation's
  ``turn_report.failure`` and a WARNING line record the structural codes, content-free; a
  cut-off answer is recorded as ``finish_reason: length``, not as a parse error.
- ``test_an_unafforded_primary__falls_back_on_the_budget``: the call budget cannot afford
  Flynn's render at all (refused before its first attempt). The turn is 200: Jasper's render
  stands, Flynn releases his safe fallback with cause ``call_budget``, and no
  ``render_invalid_structure`` or ``structure_failures`` is recorded (no answer was judged).
  Complement: Flynn's render failing on its structure still records both. With one primary the
  unafforded render fails 503 with ``details.reason = budget_exhausted``, not
  ``invalid_structure``, and records no structural failure.
"""

from __future__ import annotations

import contextvars
import json
import logging
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.structured import pipeline
from epistrel.orchestrator.structured.render import render_beats as real_render
from tests import effect_support as es
from tests import multi_support as ms
from tests import rewrite_support as rs
from tests.auth_support import auth_settings
from tests.event_support import scalar
from tests.respond_support import body, played, respond, respond_client
from tests.story_support import WRITE
from tests.structured_turn_support import beat, render, structured_story, turn_report

pytestmark = pytest.mark.integration

STEER = (
    "Jasper opens tribal council with Ada, Flynn, Malik, Rosa, Tom and Una and asks Flynn how"
    " the last few days have been. Flynn answers."
)
WELCOME = "Welcome to tribal council."
PLACE = "Jasper takes a place by the fire."
OPENS = "Tonight we vote. Flynn, how have the last few days been?"
FOREIGN = "Rough, honestly. I barely slept."
FLYNN = "Long days. Longer nights."
MUSES = "Who will crack first tonight?"
CORRECTION = (
    "A character's render returns only that character's own beats: another character's line,"
    " action or thought is that character's own render (leave actor_character_id out)."
)
"""``render.FOREIGN_ACTOR_CORRECTION`` (spelled out, so the test runs against the pre-fix
code)."""
NO_ACTION = "beats: a character's render has a say or a do beat"
NAMES = ("Jasper", "Flynn", "Malik", "Wren")


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


async def _council(
    client: Any,
    stub: Any,
    engine: AsyncEngine,
    jasper: str | Callable[[dict[str, str]], str],
    *,
    flynn: bool = True,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """The story, its ids and the opener's payload, with Jasper's render answering ``jasper``
    (or what it makes of the ids; ``flynn``: Flynn renders too, under per-character
    renders)."""
    story, ids = await structured_story(client, "Wren", "Jasper", "Flynn", "Malik")
    if flynn:
        await ms.per_character(engine, story)
    queued = await client.post(
        f"/stories/{story}/directives",
        params=rs.OMNISCIENT,
        json={"text": STEER, "kind": "ephemeral"},
        headers=WRITE,
    )
    assert queued.status_code == 200, queued.text
    stub.reset()
    es.narrator(stub, render(beat("narration", "Torches flare.")))
    ms.renders_for(stub, "Jasper", jasper if isinstance(jasper, str) else jasper(ids))
    ms.renders_for(stub, "Flynn", render(beat("say", FLYNN)))
    renders = [ids["Jasper"], ids["Flynn"]] if flynn else [ids["Jasper"]]
    payload = body(ids["Jasper"], WELCOME, do=PLACE, render_character_ids=renders)
    return story, ids, payload


def _texts(result: dict[str, Any]) -> list[str]:
    return [b["text"] for b in result["beats"]]


def _logged(caplog: pytest.LogCaptureFixture) -> str:
    return (
        "\n".join(str(r.msg) if not r.args else r.getMessage() for r in caplog.records)
        + "\n"
        + caplog.text
    )


def _content_free(logged: str) -> None:
    for text in (STEER, WELCOME, PLACE, OPENS, FOREIGN, FLYNN, MUSES, *NAMES):
        assert text not in logged, text


async def test_the_host_answering_for_flynn__dropped(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        try:
            story, _, payload = await _council(
                client,
                stub,
                engine,
                lambda ids: render(
                    beat("say", OPENS), beat("say", FOREIGN, actor_character_id=ids["Flynn"])
                ),
            )
            result = await played(client, story, payload)
            texts = _texts(result)
            assert OPENS in texts
            assert FLYNN in texts
            assert not any(FOREIGN in t for t in texts)
            assert "foreign_beat_dropped" in result["degradation"]
            assert "render_invalid_structure" not in result["degradation"]
            jasper = ms.render_prompts(stub, "Jasper")
            assert sum(CORRECTION in p for p in jasper) == 1, "the correction is sent once"

            # Complement: Jasper's own beat naming him by name is his, with nothing dropped.
            stub.reset()
            es.narrator(stub, render(beat("narration", "Torches flare.")))
            ms.renders_for(stub, "Jasper", render(beat("say", OPENS, actor_character_id="Jasper")))
            ms.renders_for(stub, "Flynn", render(beat("say", FLYNN)))
            again = await played(client, story, payload)
            assert OPENS in _texts(again)
            assert again["degradation"] == []
            assert not any(CORRECTION in p for p in ms.render_prompts(stub, "Jasper"))
        finally:
            await ms.forget(engine)


async def test_a_primary_that_never_validates__degrades(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        try:
            story, ids, payload = await _council(client, stub, engine, render(beat("think", MUSES)))
            with caplog.at_level(logging.WARNING):
                result = await played(client, story, payload)
            texts = _texts(result)
            assert FLYNN in texts
            assert not any(MUSES in t for t in texts)
            spoken = [b for b in result["beats"] if b["kind"] == "beat_say"]
            assert len(spoken) == 2, spoken
            assert "safe_fallback" in result["degradation"]
            assert "render_invalid_structure" in result["degradation"]
            causes = {d["step"]: d["cause"] for d in result["degradation_details"]}
            assert causes["safe_fallback"] == "invalid_structure"
            assert causes["render_invalid_structure"] == "structure"
            report = await turn_report(engine, story)
            assert report["structure_failures"] == [
                {
                    "render": ids["Jasper"],
                    "reason": "invalid_structure",
                    "attempts": 3,
                    "structural_errors": [NO_ACTION],
                }
            ]
            logged = _logged(caplog)
            assert NO_ACTION in logged
            assert ids["Jasper"] in logged
            _content_free(logged)
            assert MUSES not in json.dumps(report["structure_failures"])

            # Complement: a valid opener renders with no fallback and no failure recorded.
            stub.reset()
            es.narrator(stub, render(beat("narration", "Torches flare.")))
            ms.renders_for(stub, "Jasper", render(beat("say", OPENS)))
            ms.renders_for(stub, "Flynn", render(beat("say", FLYNN)))
            fine = await played(client, story, payload)
            assert OPENS in _texts(fine)
            assert FLYNN in _texts(fine)
            assert fine["degradation"] == []
            assert "structure_failures" not in await turn_report(engine, story)
        finally:
            await ms.forget(engine)


async def test_a_single_primary_render__still_fails_and_is_recorded(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids, payload = await _council(
            client, stub, engine, render(beat("think", MUSES)), flynn=False
        )
        with caplog.at_level(logging.WARNING):
            response = await respond(client, story, payload)
        assert response.status_code == 503, response.text
        assert response.json()["error"]["details"]["reason"] == "invalid_structure"
        failed = await scalar(
            engine,
            "SELECT turn_report FROM operations WHERE story_id = :s AND kind = 'turn' "
            "AND status = 'failed' ORDER BY started_at DESC LIMIT 1",
            s=story,
        )
        assert failed == {
            "failure": {
                "render": ids["Jasper"],
                "reason": "invalid_structure",
                "attempts": 3,
                "structural_errors": [NO_ACTION],
            }
        }
        logged = _logged(caplog)
        assert NO_ACTION in logged
        _content_free(logged)

        # A cut-off answer (a ``length`` finish) is named as such, not as a parse error.
        stub.reset()
        ms.renders_for(stub, "Jasper", render(beat("say", OPENS)))
        stub.fault("generation", "length")
        cut = await respond(client, story, payload)
        assert cut.status_code == 503, cut.text
        assert cut.json()["error"]["details"]["structural_errors"] == ["finish_reason: length"]
        recorded = await scalar(
            engine,
            "SELECT turn_report FROM operations WHERE story_id = :s AND kind = 'turn' "
            "AND status = 'failed' ORDER BY started_at DESC LIMIT 1",
            s=story,
        )
        assert recorded["failure"]["structural_errors"] == ["finish_reason: length"]


_UNAFFORDED: contextvars.ContextVar[bool] = contextvars.ContextVar("unafforded", default=False)


def _unafford(monkeypatch: pytest.MonkeyPatch, character_id: str) -> None:
    """The call budget refuses ``character_id``'s render before its first attempt (the real
    ``render_beats`` runs; only its budget check answers no)."""
    real_affordable = TurnBudget.affordable

    async def render_beats(*args: Any, **kwargs: Any) -> Any:
        schema = args[2]
        token = _UNAFFORDED.set(getattr(schema, "actor_id", None) == character_id)
        try:
            return await real_render(*args, **kwargs)
        finally:
            _UNAFFORDED.reset(token)

    def affordable(self: TurnBudget, purpose: str | None, *, first: bool) -> bool:
        if _UNAFFORDED.get() and purpose == "generation":
            return False
        return real_affordable(self, purpose, first=first)

    monkeypatch.setattr(pipeline, "render_beats", render_beats)
    monkeypatch.setattr(TurnBudget, "affordable", affordable)


async def test_an_unafforded_primary__falls_back_on_the_budget(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        try:
            story, ids, payload = await _council(client, stub, engine, render(beat("say", OPENS)))
            with pytest.MonkeyPatch.context() as mp:
                _unafford(mp, ids["Flynn"])
                with caplog.at_level(logging.WARNING):
                    result = await played(client, story, payload)
            texts = _texts(result)
            assert OPENS in texts
            assert FLYNN not in texts
            assert ms.render_prompts(stub, "Flynn") == [], "Flynn's render was never sent"
            spoken = [b for b in result["beats"] if b["kind"] == "beat_say"]
            assert len(spoken) == 2, spoken  # Jasper's line and Flynn's fallback
            assert "safe_fallback" in result["degradation"]
            assert "render_invalid_structure" not in result["degradation"]
            causes = {d["step"]: d["cause"] for d in result["degradation_details"]}
            assert causes["safe_fallback"] == "call_budget"
            assert "structure_failures" not in await turn_report(engine, story)
            logged = _logged(caplog)
            assert "invalid_structure" not in logged
            _content_free(logged)

            # Complement: Flynn's render failing on its structure is still recorded as such.
            stub.reset()
            es.narrator(stub, render(beat("narration", "Torches flare.")))
            ms.renders_for(stub, "Jasper", render(beat("say", OPENS)))
            ms.renders_for(stub, "Flynn", render(beat("think", MUSES)))
            broken = await played(client, story, payload)
            assert "render_invalid_structure" in broken["degradation"]
            causes = {d["step"]: d["cause"] for d in broken["degradation_details"]}
            assert causes["safe_fallback"] == "invalid_structure"
            report = await turn_report(engine, story)
            assert [f["render"] for f in report["structure_failures"]] == [ids["Flynn"]]
        finally:
            await ms.forget(engine)

    # One primary: the unafforded render still fails the turn, with the honest reason.
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids, payload = await _council(
            client, stub, engine, render(beat("say", OPENS)), flynn=False
        )
        with pytest.MonkeyPatch.context() as mp:
            _unafford(mp, ids["Jasper"])
            response = await respond(client, story, payload)
        assert response.status_code == 503, response.text
        error = response.json()["error"]
        assert error["code"] == "model_unavailable"
        assert error["details"]["reason"] == "budget_exhausted"
        assert "structural_errors" not in error["details"]
        failed = await scalar(
            engine,
            "SELECT turn_report FROM operations WHERE story_id = :s AND kind = 'turn' "
            "AND status = 'failed' ORDER BY started_at DESC LIMIT 1",
            s=story,
        )
        assert not (failed or {}).get("failure"), failed
