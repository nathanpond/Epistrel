"""#1175 (ADR-261 decision 1; NFR-PERF-9, FR-MULTI-11, FR-VERIFY-13, FR-EXT-16): a flagged
first beat is extracted on its own while the render streams.

Under ``early_delivery = stream`` a first beat the extraction reads (a ``say`` or ``do`` of the
speaker, the render's first beat, alone) has its ``extraction_backstop`` run at once, on that
beat alone, from one extraction slot reserved for it then, while the rest of the render is still
to come (``TurnCheck.extract_ahead``). Its claims are verified and settled as ADR-258's lead's
are, and the beat commits as the first speaker stage when clean. The render's other flagged beats
are extracted after it ends, as today; the first beat is never extracted twice (its claims, as
the early call found them, are the whole render's check's), and claim ids stay in beat order. The
stub plays every turn, its render scripted as chunks; ``_render_end`` (#1174's) records whether
the render had ended when each early stage committed and when each extraction started.

- ``test_m12_1175_extracted_early``: under ``stream`` a flagged first beat's extraction starts
  before the render's last chunk, and the beat is committed before the render ends; the tail's
  flagged beat is extracted after the render. Two extraction calls in all (``used_by_kind``),
  each beat read once, its claims in beat order. The complement under ``lead``: one extraction,
  after the render, over both beats, and no early stage (``stop`` ``extraction``).
- ``test_m12_1175_contradicted``: the complement: a first beat whose extracted claim canon
  contradicts is not delivered early (``stop`` ``violation``); it goes to repair at the render's
  end and its repaired line is the turn's only speaker stage.
- ``test_m12_1175_budget``: a request whose call budget cannot fund the reserved call behaves
  as ``lead`` (``stop`` ``budget``): one extraction, after the render, and no early stage.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.orchestrator.structured import progressive
from tests.auth_support import auth_settings
from tests.detection_support import claims_answer
from tests.integration import test_m12_1163_two_phase as two_phase
from tests.integration import test_m12_1164_lead as lead_suite
from tests.integration import test_m12_1174_stream as stream_suite
from tests.progressive_support import Probe, lead_codes
from tests.respond_support import body, respond, respond_client
from tests.structured_turn_support import age_fact, beat, render, turn_report

pytestmark = pytest.mark.integration

COUSIN = lead_suite.COUSIN
SMILE = lead_suite.SMILE
WREN = "Wren is my cousin too."
LINES = (COUSIN, SMILE, WREN)
"""The render's beats, in order (the first, the tail's do, the tail's flagged say)."""
STREAM = stream_suite.STREAM
LEAD = stream_suite.LEAD
COUSIN_CLAIM = claims_answer(
    two_phase.extracted("Linda is my cousin", "Maren", "occupation", "baker")
)
"""A claim about the speaker herself: novel and hers to tell (clean)."""
WREN_CLAIM = claims_answer(two_phase.extracted("Wren is my cousin", "Maren", "hobby", "sailing"))
BOTH = claims_answer(
    two_phase.extracted("Linda is my cousin", "Maren", "occupation", "baker"),
    two_phase.extracted("Wren is my cousin", "Maren", "hobby", "sailing", beat=1),
)
"""Both claims in one answer: the request under ``lead`` shows both flagged beats."""
AGED = claims_answer(two_phase.extracted("Linda is my cousin", "Maren", "age", "70"))
"""An extraction answer canon contradicts (Maren is 64 here)."""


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


@contextmanager
def _watched(monkeypatch: pytest.MonkeyPatch, stub: Any) -> Iterator[dict[str, Any]]:
    """#1174's ``_render_end``, plus ``extractions``: for each ``extraction_backstop`` call, in
    order, whether the render had ended when it started and which of ``LINES`` it was shown."""
    with stream_suite._render_end(monkeypatch, stub) as seen:
        seen["extractions"] = []
        complete = stub.complete

        async def whole(purpose: str, messages: Any, params: Any, schema: Any = None) -> Any:
            if purpose == "extraction_backstop":
                joined = " ".join(str(m.content) for m in messages)
                shown = tuple(n for n, line in enumerate(LINES) if line in joined)
                seen["extractions"].append((seen["ended"], shown))
            return await complete(purpose, messages, params, schema)

        monkeypatch.setattr(stub, "complete", whole)
        yield seen


def _claims(report: dict[str, Any]) -> list[tuple[int, int, str]]:
    """The turn's claims as (claim number, beat, layer): the verdicts' claim ids (in order)
    beside the detection's claims, which are in the same order."""
    numbers = [int(v["claim_id"].rsplit(":", 1)[1]) for v in report["verify"]["verdicts"]]
    found = report["detection"]["claims"]
    assert len(numbers) == len(found)
    return [(n, c["span"][0], c["layer"]) for n, c in zip(numbers, found, strict=True)]


async def _played(
    settings: Settings,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    values: dict[str, Any],
    first: dict[str, Any],
    extractions: list[Any],
    *,
    aged: bool = False,
    **request: Any,
) -> dict[str, Any]:
    async with respond_client(settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **values)
        if aged:
            await age_fact(engine, story, ids["Maren"], 64)
        stub.reset()
        reply = render(first, beat("do", SMILE), beat("say", WREN, intent="sincere"))
        stub.script_stream("generation", stream_suite._chunks(reply))
        stub.script("extraction_backstop", extractions)
        with _watched(monkeypatch, stub) as seen:
            answer = await respond(client, story, body(ids["Wren"], "Well?", **request))
        assert answer.status_code == 200, answer.text
        report = await turn_report(engine, story)
        op = await lead_suite._turn_op(engine, story)
        items = await lead_suite._history(client, story, op.narrative_turn)
        return {
            "seen": seen,
            "report": report,
            "lead": report["multi"]["lead"],
            "stages": [s.get("continues") for s in lead_suite._speakers(op)],
            "texts": lead_suite._texts(items),
        }


async def test_m12_1175_extracted_early(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NFR-PERF-9, FR-MULTI-11, FR-VERIFY-13: see the module docstring."""
    first = beat("say", COUSIN, intent="sincere")
    streamed = await _played(
        stub_settings, engine, monkeypatch, STREAM, first, [COUSIN_CLAIM, WREN_CLAIM]
    )
    seen = streamed["seen"]
    # The first beat's extraction started before the last chunk, on that beat alone, and the
    # beat committed before the render ended; the tail's came after the render.
    assert seen["streamed"] is True
    assert seen["extractions"] == [(False, (0,)), (True, (2,))]
    assert seen["at_lead"] is False
    assert lead_codes(streamed["lead"]) == {
        "delivered": True,
        "beats": 1,
        "stop": "none",
        "mode": "stream",
        "stream": "used",
    }
    assert streamed["stages"] == [None, True]
    assert streamed["report"]["budget"]["used_by_kind"]["extraction"] == 2
    # Each flagged beat read once, its claims numbered in beat order.
    claims = _claims(streamed["report"])
    assert claims == [(0, 2, "extraction"), (1, 4, "extraction")]
    detection = {b["beat"]: b["extraction"] for b in streamed["report"]["detection"]["beats"]}
    assert detection[2] == "ran"
    assert detection[4] == "ran"
    # The complement: under ``lead`` one extraction after the render reads both beats.
    lead = await _played(stub_settings, engine, monkeypatch, LEAD, first, [BOTH])
    assert lead["seen"]["extractions"] == [(True, (0, 2))]
    assert lead["lead"] == {"delivered": False, "beats": 0, "stop": "extraction"}
    assert lead["stages"] == [None]
    assert lead["report"]["budget"]["used_by_kind"]["extraction"] == 1
    assert _claims(lead["report"]) == claims


async def test_m12_1175_contradicted(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-VERIFY-13, FR-REPAIR-5, NFR-PERF-9, FR-MULTI-11: see the module docstring."""
    first = beat("say", COUSIN, intent="sincere")
    played = await _played(
        stub_settings, engine, monkeypatch, STREAM, first, [AGED, WREN_CLAIM], aged=True
    )
    seen = played["seen"]
    assert seen["extractions"][0] == (False, (0,))  # extracted early, on its own
    assert seen["at_lead"] in (True, None)  # nothing committed while the render streamed
    assert lead_codes(played["lead"]) == {
        "delivered": False,
        "beats": 0,
        "stop": "violation",
        "mode": "stream",
        "stream": "used",
    }
    assert played["stages"] == [None]
    assert COUSIN not in played["texts"]
    assert played["report"]["budget"]["used_by_kind"]["extraction"] == 2


async def test_m12_1175_budget(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NFR-PERF-9, NFR-PERF-6, FR-MULTI-11: see the module docstring."""
    first = beat("say", COUSIN, intent="sincere")
    played = await _played(
        stub_settings,
        engine,
        monkeypatch,
        STREAM,
        first,
        [COUSIN_CLAIM],
        budget={"max_calls": BUDGET_CAP},
    )
    assert played["seen"]["streamed"] is True
    assert played["seen"]["extractions"] == [(True, (0, 2))]
    assert lead_codes(played["lead"]) == {
        "delivered": False,
        "beats": 0,
        "stop": "budget",
        "mode": "stream",
        "stream": "used",
    }
    assert played["stages"] == [None]


BUDGET_CAP = 3
"""The render and its one planned extraction, and nothing to reserve a second call from."""
