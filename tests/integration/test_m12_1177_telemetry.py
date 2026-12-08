"""#1177 (ADR-261's telemetry; NFR-PERF-9, FR-MULTI-11, FR-OBS-1, FR-MODEL-12): the streamed
first render's report and metrics. Codes and numbers only (invariant 3).

Under ``early_delivery = stream`` the turn report's ``multi.lead`` adds ``stream`` (how the
first render came: ``used``, ``fallback`` or ``unsupported``; null when it was not asked to
stream), ``first_beat_ms`` and ``ttft_ms`` (from the request's acceptance to its first complete
beat and its first token; null unless it streamed), beside #1174's ``mode`` and #1175/#1176's
stop codes and ``tail``. ``epistrel_turn_first_beat_seconds`` (no labels) observes the first
beat once per streamed turn, and ``epistrel_model_stream_total{outcome}`` counts the calls asked
to stream by how each came. The stub plays every turn, its render scripted as timed chunks.

- ``test_m12_1177_streamed``: a render whose first token comes after ``FIRST_TOKEN_S`` and whose
  first beat completes ``FIRST_BEAT_S`` later reports ``stream`` ``used``, ``ttft_ms`` at least
  the first delay, ``first_beat_ms`` at least the second after it and no later than the first
  delivery; the histogram observes it once and ``used`` counts the one streamed call. The
  complement under ``lead``: ``multi.lead`` has none of the new keys, the histogram observes
  nothing and no call is counted.
- ``test_m12_1177_fallback``: an endpoint that refuses ``stream`` reports ``fallback`` with no
  times, and is counted ``fallback``; on the next turn the refusal is remembered (the render is
  sent whole at once) and the turn reports and counts ``fallback`` again. The histogram observes
  neither.
- ``test_m12_1177_unsupported``: an adapter that cannot stream reports and counts
  ``unsupported``, with no times.
- ``test_m12_1177_counted_per_call``: the access layer counts one answered streamed call by how it
  came (``used``, ``fallback``, ``unsupported``); a cut stream is not counted (its call failed).
- Invariant 3 (in each): the histogram has no labels, the counter only ``outcome``, and no story
  sentence appears in ``multi.lead``.
- ``test_m12_1177_inn_streamed``: a defect P-12's dry run found, fixed. P-12's inn, its
  first renders streamed: a delivered lead's beats (and the
  input's) are verified once, by the lead's early check, before the lead commits; the whole
  render's check takes those verdicts as they are (``TurnCheck.adopted``) and verifies only the
  rest. Before the fix it verified them again after the commit, a lookup the lead's commit had
  changed (the time of day, an owner) answered differently, and the turn failed
  ``ReadSetInconsistent``. Played with salience not declared (``p12_harness.UNDECLARED``, a
  story override), so its renders stream. Asserted: every turn streams and completes, some
  deliver a streamed lead, and each turn's claim ids run 0, 1, ... with no claim verified twice.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.observability import stages
from epistrel.orchestrator.models import metrics as model_metrics
from epistrel.orchestrator.models.access import ModelAccessLayer
from epistrel.orchestrator.models.errors import ModelUnavailable
from epistrel.orchestrator.models.metrics import sample
from epistrel.orchestrator.structured import progressive
from tests import test_m12_1171_stream as stream_calls
from tests.auth_support import auth_settings
from tests.conftest import DUMMY_DSN
from tests.integration import test_m12_1164_lead as lead_suite
from tests.integration import test_m12_1174_stream as stream_suite
from tests.perf import test_p_12 as p12_harness
from tests.progressive_support import Probe, lead_codes
from tests.respond_support import body, respond, respond_client
from tests.structured_turn_support import beat, render, turn_report
from tests.test_structured_output import models

pytestmark = pytest.mark.integration

SMILE = lead_suite.SMILE
COUSIN = lead_suite.COUSIN
STREAM = stream_suite.STREAM
LEAD = stream_suite.LEAD
FIRST_BEAT = "epistrel_turn_first_beat_seconds"
STREAMS = "epistrel_model_stream_total"
FIRST_TOKEN_S = 0.15
FIRST_BEAT_S = 0.2
NEW_KEYS = ("stream", "first_beat_ms", "ttft_ms")


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@pytest.fixture(autouse=True)
async def _probed(engine: AsyncEngine) -> AsyncIterator[Probe]:
    """#1112's invariant on every turn here."""
    probe = Probe()
    with progressive.observe_settles(probe.observe):
        yield probe
    await probe.check(engine)


def _reply() -> str:
    return render(beat("do", SMILE), beat("say", COUSIN, intent="sincere"))


def _timed_chunks(reply: str) -> list[tuple[str, float]]:
    """``reply`` in four chunks: a first token after ``FIRST_TOKEN_S``, the rest of the first
    beat ``FIRST_BEAT_S`` later, then the remainder."""
    head, rest, last = stream_suite._chunks(reply)
    return [(head[:8], FIRST_TOKEN_S), (head[8:], FIRST_BEAT_S), (rest, 0.0), (last, 0.0)]


def _counts() -> dict[str, float]:
    return {o: sample(STREAMS, outcome=o) for o in model_metrics.STREAM_OUTCOMES}


def _first_beats() -> tuple[float, float]:
    return sample(f"{FIRST_BEAT}_count"), sample(f"{FIRST_BEAT}_sum")


def _content_free(lead: dict[str, Any]) -> None:
    """Invariant 3: the report, the histogram and the counter carry no story text."""
    text = json.dumps(lead)
    assert SMILE not in text, lead
    assert COUSIN not in text, lead
    assert stages.TURN_FIRST_BEAT._labelnames == ()
    assert model_metrics.MODEL_STREAMS._labelnames == ("outcome",)


async def _played(
    settings: Settings, engine: AsyncEngine, values: dict[str, Any], *, turns: int = 1, how: Any
) -> list[dict[str, Any]]:
    """``turns`` turns of ``_reply()`` under ``values``, the stub set up by ``how(stub)`` before
    each: per turn, ``multi.lead`` and the time to first delivery."""
    found: list[dict[str, Any]] = []
    async with respond_client(settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **values)
        for _ in range(turns):
            stub.reset()
            how(stub, epistrel.models)
            stub.script("extraction_backstop", [lead_suite.COUSIN_CLAIM])
            answer = await respond(client, story, body(ids["Wren"], "Well?"))
            assert answer.status_code == 200, answer.text
            report = await turn_report(engine, story)
            found.append(
                {"lead": report["multi"]["lead"], "first": report["time_to_first_delivery_ms"]}
            )
    return found


def _streamed(stub: Any, models: Any) -> None:
    stub.script_stream("generation", _timed_chunks(_reply()))


def _whole(stub: Any, models: Any) -> None:
    stub.script("generation", [_reply()])


async def test_m12_1177_streamed(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """NFR-PERF-9, FR-MULTI-11, FR-OBS-1: see the module docstring."""
    counts, beats = _counts(), _first_beats()
    [played] = await _played(stub_settings, engine, STREAM, how=_streamed)
    lead = played["lead"]
    assert lead_codes(lead) == {
        "delivered": True,
        "beats": 1,
        "stop": "none",
        "mode": "stream",
        "stream": "used",
    }
    # From the request's acceptance: the first token after its delay, the first beat after the
    # next one, and the first delivery (the lead's commit) after the first beat.
    assert lead["ttft_ms"] >= FIRST_TOKEN_S * 1000 - 1, lead
    assert lead["first_beat_ms"] - lead["ttft_ms"] >= FIRST_BEAT_S * 1000 - 2, lead
    assert lead["first_beat_ms"] <= played["first"], played
    count, total = _first_beats()
    assert count == beats[0] + 1
    assert round((total - beats[1]) * 1000) == pytest.approx(lead["first_beat_ms"], abs=1)
    assert _counts() == {**counts, "used": counts["used"] + 1}
    _content_free(lead)

    # The complement: under ``lead`` no new key, no first beat observed, no call counted.
    counts, beats = _counts(), _first_beats()
    [played] = await _played(stub_settings, engine, LEAD, how=_whole)
    assert played["lead"] == {"delivered": True, "beats": 1, "stop": "extraction"}
    assert not set(NEW_KEYS) & set(played["lead"])
    assert _first_beats() == beats
    assert _counts() == counts


async def test_m12_1177_fallback(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """NFR-PERF-9, FR-MULTI-11, FR-MODEL-12: see the module docstring."""
    counts, beats = _counts(), _first_beats()

    def refused(stub: Any, models: Any) -> None:
        stub.refuse_streaming("generation")
        _whole(stub, models)

    played = await _played(stub_settings, engine, STREAM, turns=2, how=refused)
    for each in played:
        assert each["lead"] == {
            "delivered": True,
            "beats": 1,
            "stop": "extraction",
            "mode": "lead",
            "stream": "fallback",
            "first_beat_ms": None,
            "ttft_ms": None,
        }
        _content_free(each["lead"])
    # The first turn's call found the refusal; the second's render was sent whole at once.
    assert _counts() == {**counts, "fallback": counts["fallback"] + 2}
    assert _first_beats() == beats


async def test_m12_1177_unsupported(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NFR-PERF-9, FR-MULTI-11, FR-MODEL-12: see the module docstring."""
    counts, beats = _counts(), _first_beats()

    def cannot(stub: Any, models: Any) -> None:
        async def unsupported(purpose: str) -> str:
            return "unsupported"

        monkeypatch.setattr(models, "stream_mode", unsupported)
        _whole(stub, models)

    [played] = await _played(stub_settings, engine, STREAM, how=cannot)
    assert played["lead"] == {
        "delivered": True,
        "beats": 1,
        "stop": "extraction",
        "mode": "lead",
        "stream": "unsupported",
        "first_beat_ms": None,
        "ttft_ms": None,
    }
    assert _counts() == {**counts, "unsupported": counts["unsupported"] + 1}
    assert _first_beats() == beats
    _content_free(played["lead"])


async def test_m12_1177_counted_per_call() -> None:
    """FR-MODEL-12, FR-OBS-1: see the module docstring."""
    line = stream_calls.LINE
    counts = _counts()
    mal = models()
    mal.stub.script("generation", [line])
    await stream_calls.drain(stream_calls.generation(mal))
    assert _counts() == {**counts, "used": counts["used"] + 1}

    counts = _counts()
    mal.stub.refuse_streaming("generation")
    mal.stub.script("generation", [line])
    await stream_calls.drain(stream_calls.generation(mal))
    assert _counts() == {**counts, "fallback": counts["fallback"] + 1}

    counts = _counts()
    adapter = stream_calls._WholeOnly()
    whole = ModelAccessLayer(auth_settings(DUMMY_DSN, model_adapter="stub"), adapter=adapter)
    adapter.stub.script("generation", [line])
    await stream_calls.drain(stream_calls.generation(whole))
    assert _counts() == {**counts, "unsupported": counts["unsupported"] + 1}

    # The complement: a cut stream's call failed, so it is not counted.
    counts = _counts()
    cut = models()
    cut.stub.stream_chunk_chars = 4
    cut.stub.script("generation", [line])
    cut.stub.fault("generation", "stream_cut")
    seen: list[str] = []
    with pytest.raises(ModelUnavailable):
        await stream_calls.collect(stream_calls.generation(cut), seen)
    assert seen
    assert _counts() == counts


async def test_m12_1177_inn_streamed(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """NFR-PERF-9, FR-MULTI-11, FR-VERIFY-13: see the module docstring."""
    _, seasons = await p12_harness._dry_run(
        stub_settings,
        engine,
        progressive.STREAM,
        keys=("inn",),
        overrides=p12_harness.UNDECLARED,
        label="inn",
    )
    season = seasons["inn"]
    assert season.first_ms, season.problems
    assert not season.problems, season.problems
    assert set(season.streams) == {"used"}, season.streams
    assert progressive.DELIVERED in season.leads, season.leads
    for trace in season.traces:
        verdicts = trace.report["verify"]["verdicts"]
        numbers = [int(v["claim_id"].rsplit(":", 1)[1]) for v in verdicts]
        assert numbers == list(range(len(numbers))), numbers
