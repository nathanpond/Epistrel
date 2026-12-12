"""#1174 (ADR-261; NFR-PERF-9, FR-MULTI-11, FR-EXT-16, FR-RESP-1, FR-TURN-8, FR-GUARD-9): the
streamed lead.

Under ``delivery = progressive`` and ``early_delivery = stream`` the first primary's render
streams to the engine, and its lead is decided beat by beat as the render arrives: each complete
beat is validated, stopped by the lead rule and ADR-261's waits, and once the run holds a
``say`` or ``do`` of the speaker it is gated by the deterministic output policies, checked as
ADR-258's lead is, and committed as the first speaker stage while the render streams. The rest
of the render commits as the second stage (``continues``). The stub plays every turn, its
render scripted as chunks (``StubAdapter.script_stream``); ``_render_end`` records whether the
lead's stage had committed when the render's last chunk was sent.

- ``test_m12_1174_before_last_chunk``: a clean first beat is committed before the stub sends the
  render's last chunk; under ``lead`` (the complement) it is committed only after the render
  ended. Both turns commit the same stages and beats.
- ``test_m12_1174_secret_leak``: a first beat the deterministic output policy rejects delivers
  nothing while the render streams; the regenerated render is delivered, and the rejected line
  never.
- ``test_m12_1174_waits``: a ``do`` with an inner-state cue and a ``say`` naming a person the
  cast does not resolve wait for the render's end (the rule that stopped each is observed); a
  plain ``say`` streams.
- ``test_m12_1174_earlier_thoughts``: S-SELFJUSTIFY's misinformed Bobby says "Florida", then
  thinks of the misinforming line, citing it. Under ``stream`` his claim reads only the
  thoughts before it, so its licence is not ``cited``; under ``lead`` the later thought cites
  it (the verdict the later thought would have changed).
- ``test_m12_1174_assisted_policy_is_lead`` and ``test_m12_1174_refused_stream_is_lead``: a
  model-assisted output policy, or an endpoint that refuses ``stream``, makes the turn behave
  as ``lead`` (``multi.lead.mode`` ``lead``): the lead commits after the render ended, with
  ``lead``'s stages, beats and stop.
- ``test_m12_1174_rebase_at_tail`` and ``test_m12_1174_rebase_at_lead``: ADR-258's rebases
  with a streamed lead: a ``Regenerate`` at the second stage's commit keeps the lead as the
  primary's whole part (``lead_tail_dropped``); one at the lead's commit, inside the stream,
  restarts the turn.
- ``test_m12_1174_tail_repaired``: after a streamed lead, a later beat contradicting canon is
  repaired with the lead a fixed overlay (FR-REPAIR-5); part 1 stays what was delivered.
- ``test_m12_1174_invariant``: #1112's invariant suite replayed under ``stream``; #1112's
  invariant holds on every turn. Their first renders stream, and since #1175 a flagged first
  beat is extracted on its own (19 of the 24 scenarios), so nine scenarios deliver a streamed
  lead. Every scenario passes its own assertions, as under ``lead``, except those in
  ``STREAM_DIFFERS``, whose assertions fail for the documented reason (decision 1's extra
  extraction call): each of those plays its turn with the outcome ``stream`` gives it asserted
  instead (the copied line dropped, not regenerated). Every other test here checks the
  invariant on its own turns (``_probed``).

The documented differences from ``lead`` (ADR-261's consequences, as #1174 applies them): a
delivered streamed lead ends at its first ``say`` or ``do`` (``multi.lead.stop`` ``none``,
``mode`` ``stream``), so a run ``lead`` would extend is split later; a claim of the streamed
render reads only its speaker's earlier thoughts; and after a delivery a failing tail is repaired
or dropped where ``lead`` could regenerate the render (#1176, ``test_m12_1176_tail.py``).

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

import inspect
import json
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.events.operation import Operation
from epistrel.orchestrator.models.metrics import sample
from epistrel.orchestrator.structured import pipeline, progressive
from tests import multi_support as ms
from tests import reactive_support as rs
from tests.auth_support import auth_settings
from tests.idempotency_support import KEY
from tests.integration import test_i_12 as i_12
from tests.integration import test_m12_1112_invariant as invariant
from tests.integration import test_m12_1164_lead as lead_suite
from tests.progressive_support import Probe, forced_progressive, lead_codes
from tests.respond_support import body, respond, respond_client
from tests.scenario import test_s_selfjustify as selfjustify
from tests.structured_turn_support import age_fact, beat, claim, render, turn_report

pytestmark = pytest.mark.integration

SMILE = lead_suite.SMILE
COUSIN = lead_suite.COUSIN
SEVENTY = lead_suite.SEVENTY
THOUGHT = lead_suite.THOUGHT
WAVE = lead_suite.WAVE
MARCUS = lead_suite.MARCUS
GREETING = "Good evening to you both."
STRANGER = "I met Tobias by the pier."
"""A say naming a person the cast does not resolve (mid-sentence: ``unknown_name``)."""
SECRET = "moonstone"
LEAK = "The moonstone sleeps under the well."
PLAIN = "Nothing worth telling tonight."
STREAM = {"delivery": "progressive", "early_delivery": "stream"}
LEAD = {"delivery": "progressive", "early_delivery": "lead"}
LEAD_TOTAL = lead_suite.LEAD_TOTAL
SPEAKER = "speaker"


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@pytest.fixture(autouse=True)
async def _probed(engine: AsyncEngine) -> AsyncIterator[Probe]:
    """#1112's invariant on every turn here: each part (a streamed lead and the rest after it
    each one) is, as it settled, its beats in the committed turn."""
    probe = Probe()
    with progressive.observe_settles(probe.observe):
        yield probe
    await probe.check(engine)


def _chunks(reply: str) -> list[str]:
    """``reply`` (a ``render``) in three chunks: through its first beat's closing brace, then
    all but its last character, then the closing brace: the first beat is complete two chunks
    before the render's end."""
    first = json.dumps(json.loads(reply)["beats"][0])
    cut = reply.index(first) + len(first)
    return [reply[:cut], reply[cut:-1], reply[-1]]


@contextmanager
def _render_end(monkeypatch: pytest.MonkeyPatch, stub: Any) -> Iterator[dict[str, Any]]:
    """Watch the first ``generation`` reply: ``ended`` once it was sent whole (``complete``) or
    its last chunk was (``complete_stream``; a chunk is known to be the last when the stub's
    result follows it), ``streamed`` how it came, and ``at_lead`` whether it had ended when
    speaker stage 1 first committed."""
    seen: dict[str, Any] = {"ended": False, "streamed": None, "at_lead": None}
    complete, complete_stream = stub.complete, stub.complete_stream

    def done(streamed: bool) -> None:
        if seen["streamed"] is None:
            seen["streamed"] = streamed
            seen["ended"] = True

    async def whole(purpose: str, messages: Any, params: Any, schema: Any = None) -> Any:
        result = await complete(purpose, messages, params, schema)
        if purpose == "generation":
            done(False)
        return result

    async def streamed(
        purpose: str, messages: Any, params: Any, schema: Any = None
    ) -> AsyncIterator[Any]:
        held: str | None = None
        items = complete_stream(purpose, messages, params, schema)
        while True:
            try:
                item = await anext(items)
            except StopAsyncIteration:
                return
            except Exception:
                if held is not None:
                    yield held  # a cut stream: the chunks before it were sent
                raise
            if purpose != "generation":
                yield item
            elif isinstance(item, str):
                if held is not None:
                    yield held
                held = item
            else:
                if held is not None:
                    done(True)
                    yield held
                    held = None
                yield item

    original = Operation.commit

    async def commit(self: Operation, decide: Any = None) -> None:
        await original(self, decide)
        parts = [int(e["part"]) for e in self._stages if e.get("stage") == SPEAKER]
        if seen["at_lead"] is None and 0 in parts:
            seen["at_lead"] = seen["ended"]

    monkeypatch.setattr(stub, "complete", whole)
    monkeypatch.setattr(stub, "complete_stream", streamed)
    monkeypatch.setattr(Operation, "commit", commit)
    yield seen


async def _stages(engine: AsyncEngine, story: str) -> list[tuple[str, bool | None, int]]:
    op = await lead_suite._turn_op(engine, story)
    return [
        (s["character_id"], s.get("continues"), s["last_beat"]) for s in lead_suite._speakers(op)
    ]


# -- the lead commits before the render ends ----------------------------------------------------


async def _timed(
    settings: Settings, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, values: dict[str, Any]
) -> dict[str, Any]:
    """A clean ``do`` then a line the extraction reads, the render in three chunks, under
    ``values``: when the lead committed, the stages, the beats and ``multi.lead``."""
    async with respond_client(settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **values)
        stub.reset()
        reply = render(beat("do", SMILE), beat("say", COUSIN, intent="sincere"))
        stub.script_stream("generation", _chunks(reply))
        stub.script("extraction_backstop", [lead_suite.COUSIN_CLAIM])
        with _render_end(monkeypatch, stub) as seen:
            answer = await respond(client, story, body(ids["Wren"], "Well?"))
        assert answer.status_code == 200, answer.text
        report = await turn_report(engine, story)
        return {
            "seen": seen,
            "stages": [(c == ids["Maren"], k, n) for c, k, n in await _stages(engine, story)],
            "beats": [(b["beat"], b["kind"], b.get("text")) for b in answer.json()["beats"]],
            "lead": report["multi"]["lead"],
            "first_delivery": report["time_to_first_delivery_ms"],
        }


async def test_m12_1174_before_last_chunk(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NFR-PERF-9, FR-MULTI-11, FR-EXT-16: see the module docstring."""
    delivered = sample(LEAD_TOTAL, outcome="delivered")
    streamed = await _timed(stub_settings, engine, monkeypatch, STREAM)
    assert streamed["seen"] == {"ended": True, "streamed": True, "at_lead": False}
    assert lead_codes(streamed["lead"]) == {
        "delivered": True,
        "beats": 1,
        "stop": "none",
        "mode": "stream",
        "stream": "used",
    }
    assert streamed["stages"] == [(True, None, 2), (True, True, 3)]
    assert streamed["first_delivery"] is not None
    # The complement: under ``lead`` the render is one call, and the lead waits for its end.
    lead = await _timed(stub_settings, engine, monkeypatch, LEAD)
    assert lead["seen"] == {"ended": True, "streamed": False, "at_lead": True}
    assert lead["lead"] == {"delivered": True, "beats": 1, "stop": "extraction"}
    assert lead["stages"] == streamed["stages"]
    assert lead["beats"] == streamed["beats"]
    assert sample(LEAD_TOTAL, outcome="delivered") == delivered + 2


# -- what the stream does not deliver ------------------------------------------------------------


async def test_m12_1174_secret_leak(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-GUARD-2, FR-GUARD-9, NFR-PERF-9, FR-MULTI-11: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **STREAM)
        policy = {
            "name": "No moonstone",
            "applies_to": ["text_output"],
            "rule": {"type": "wordlist", "words": [SECRET]},
            "message": "Keep the stone unnamed.",
        }
        await lead_suite._patch_ok(client, story, {"policies": [policy]})
        stub.reset()
        leaked = render(beat("say", LEAK, intent="sincere"), beat("do", SMILE))
        stub.script_stream("generation", _chunks(leaked))
        stub.script("generation", [render(beat("say", PLAIN, intent="sincere"), beat("do", SMILE))])
        stub.script("extraction_backstop", [lead_suite.NO_CLAIMS] * 2)
        with _render_end(monkeypatch, stub) as seen:
            answer = await respond(client, story, body(ids["Wren"], "Well?"))
        assert answer.status_code == 200, answer.text
        # Nothing was committed while the leaking render streamed.
        assert seen == {"ended": True, "streamed": True, "at_lead": True}
        renders = [c.streamed for c in stub.calls if c.purpose == "generation"]
        assert renders == [True, False]  # the regeneration is today's call
        op = await lead_suite._turn_op(engine, story)
        texts = lead_suite._texts(await lead_suite._history(client, story, op.narrative_turn))
        assert PLAIN in texts
        assert not any(SECRET in t for t in texts)
        assert not any(SECRET in json.dumps(b) for b in answer.json()["beats"])
        report = await turn_report(engine, story)
        assert report["multi"]["lead"]["mode"] == "stream"


@pytest.mark.parametrize("case", ["cue", "unknown_name", "plain_say"])
async def test_m12_1174_waits(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    """NFR-PERF-9, FR-MULTI-11, FR-VERIFY-14: see the module docstring."""
    waited: list[str] = []
    stream_waits, unknown_names = progressive.stream_waits, pipeline.TurnCheck.unknown_names

    def waits(found: Any) -> bool:
        answer = stream_waits(found)
        if answer:
            waited.append("cue" if found.kind != "say" else "step")
        return answer

    def unknown(self: pipeline.TurnCheck, last_beat: int) -> set[int]:
        found = unknown_names(self, last_beat)
        if found:
            waited.append("unknown_name")
        return found

    monkeypatch.setattr(progressive, "stream_waits", waits)
    monkeypatch.setattr(pipeline.TurnCheck, "unknown_names", unknown)
    first = {
        "cue": beat("do", THOUGHT),
        "unknown_name": beat("say", STRANGER, intent="sincere"),
        "plain_say": beat("say", GREETING, intent="sincere"),
    }[case]
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **STREAM)
        stub.reset()
        stub.script_stream("generation", _chunks(render(first, beat("do", SMILE))))
        stub.script("extraction_backstop", [lead_suite.NO_CLAIMS] * 2)
        with _render_end(monkeypatch, stub) as seen:
            answer = await respond(client, story, body(ids["Wren"], "Well?"))
        assert answer.status_code == 200, answer.text
        assert seen["streamed"] is True
        report = await turn_report(engine, story)
        assert report["multi"]["lead"]["mode"] == "stream"
        if case == "plain_say":
            assert waited == []
            assert seen["at_lead"] is False  # committed while the render streamed
            assert lead_codes(report["multi"]["lead"]) == {
                "delivered": True,
                "beats": 1,
                "stop": "none",
                "mode": "stream",
                "stream": "used",
            }
        else:
            assert waited == [case]
            # It waited: anything delivered early came after the render's end.
            assert seen["at_lead"] in (True, None)


# -- earlier thoughts only -----------------------------------------------------------------------


async def _cited(settings: Settings, engine: AsyncEngine, value: str) -> dict[str, Any]:
    """S-SELFJUSTIFY (c), the salient witness: Bobby says "Florida", then a ``think`` citing the
    misinforming say, under ``early_delivery = value``: his claim's speech verdict."""
    async with respond_client(settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        edu = await selfjustify._story(client, engine)
        said = await selfjustify._misinform(engine, edu, eager=True)
        await lead_suite._patch_ok(
            client, edu.story_id, {"delivery": "progressive", "early_delivery": value}
        )
        stub.reset()
        stub.script(
            "generation",
            [
                render(
                    beat(
                        "say",
                        selfjustify.FLORIDA_LINE,
                        intent="sincere",
                        propositions=[selfjustify._degree("Florida")],
                    ),
                    beat("think", selfjustify.REMEMBER, cites=[said]),
                )
            ],
        )
        response = await respond(client, edu.story_id, body(edu.cal, "Where did you study?"))
        assert response.status_code == 200, response.text
        found = await selfjustify._speech(engine, edu.story_id)
        report = await turn_report(engine, edu.story_id)
        return {"speech": found, "said": said, "lead": report["multi"]["lead"]}


async def test_m12_1174_earlier_thoughts(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """FR-TURN-8, FR-VERIFY-10, FR-MULTI-11: see the module docstring."""
    streamed = await _cited(stub_settings, engine, "stream")
    lead = await _cited(stub_settings, engine, "lead")
    for found in (streamed, lead):
        speech = found["speech"]
        assert (speech["classification"], speech["belief_relation"]) == (
            "sincere_error",
            "consistent",
        )
        assert (speech["licence"]["kind"], speech["licence"]["antecedent"]["id"]) == (
            "testimony",
            found["said"],
        )
    assert streamed["lead"]["mode"] == "stream"
    # The later thought cites the licence's antecedent: only ``lead`` reads it.
    assert streamed["speech"]["licence"]["cited"] is False
    assert lead["speech"]["licence"]["cited"] is True


# -- behaving as ``lead`` ------------------------------------------------------------------------


async def test_m12_1174_assisted_policy_is_lead(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-GUARD-9, NFR-PERF-9, FR-MULTI-11: see the module docstring."""
    owls = {
        "name": "No owls",
        "applies_to": ["text_output"],
        "rule": {"type": "model_assisted", "prompt": "Is this text about owls?"},
        "message": "Leave the owls out.",
    }
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **STREAM)
        await lead_suite._patch_ok(client, story, {"policies": [owls]})
        stub.reset()
        reply = render(beat("do", SMILE), beat("say", COUSIN, intent="sincere"))
        stub.script_stream("generation", _chunks(reply))
        stub.script("extraction_backstop", [lead_suite.COUSIN_CLAIM])
        with _render_end(monkeypatch, stub) as seen:
            answer = await respond(client, story, body(ids["Wren"], "Well?"))
        assert answer.status_code == 200, answer.text
        assert seen == {"ended": True, "streamed": False, "at_lead": True}
        assert any(c.purpose == "guardrail_check" for c in stub.calls)
        assert [(k, n) for _, k, n in await _stages(engine, story)] == [(None, 2), (True, 3)]
        report = await turn_report(engine, story)
        # #1177: not asked to stream, so no stream outcome and no times.
        assert report["multi"]["lead"] == {
            "delivered": True,
            "beats": 1,
            "stop": "extraction",
            "mode": "lead",
            "stream": None,
            "first_beat_ms": None,
            "ttft_ms": None,
        }


async def test_m12_1174_refused_stream_is_lead(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NFR-PERF-9, FR-MULTI-11, FR-MODEL-11: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **STREAM)
        stub.reset()
        stub.refuse_streaming("generation")
        reply = render(beat("do", SMILE), beat("say", COUSIN, intent="sincere"))
        stub.script("generation", [reply])
        stub.script("extraction_backstop", [lead_suite.COUSIN_CLAIM])
        answer = await respond(client, story, body(ids["Wren"], "Well?"))
        assert answer.status_code == 200, answer.text
        assert [(k, n) for _, k, n in await _stages(engine, story)] == [(None, 2), (True, 3)]
        report = await turn_report(engine, story)
        # #1177: the endpoint refused the stream: ``fallback``, and no times.
        assert report["multi"]["lead"] == {
            "delivered": True,
            "beats": 1,
            "stop": "extraction",
            "mode": "lead",
            "stream": "fallback",
            "first_beat_ms": None,
            "ttft_ms": None,
        }


# -- rebase, as ADR-258 --------------------------------------------------------------------------


async def test_m12_1174_rebase_at_tail(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-CONC-5,6, FR-EXT-16, FR-MULTI-11: see the module docstring."""
    lead_suite._regenerate_at(monkeypatch, 2)  # the second stage's commit
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._room(client, engine, **STREAM)
        lead_suite._script_two(stub, beat("do", SMILE), beat("say", MARCUS, intent="sincere"))
        answer = await respond(client, story, lead_suite._two(ids), {KEY: "t-1"})
        assert answer.status_code == 200, answer.text
        assert len(ms.render_prompts(stub, "Maren")) == 1  # its lead committed: never again
        assert len(ms.render_prompts(stub, "Linda")) == 1
        op = await lead_suite._turn_op(engine, story)
        assert [(s["character_id"], s.get("continues")) for s in lead_suite._speakers(op)] == [
            (ids["Maren"], None),
            (ids["Linda"], None),
        ]
        texts = [b["text"] for b in answer.json()["beats"]]
        assert SMILE in texts
        assert WAVE in texts
        assert MARCUS not in texts
        assert "lead_tail_dropped" in answer.json()["degradation"]
        report = await turn_report(engine, story)
        assert report["multi"]["lead"]["delivered"] is True
        assert report["multi"]["lead"]["mode"] == "stream"


async def test_m12_1174_rebase_at_lead(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-CONC-5,6, FR-EXT-16, FR-MULTI-11: see the module docstring."""
    lead_suite._regenerate_at(monkeypatch, 1)  # the lead's commit, inside the stream
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._room(client, engine, **STREAM)
        lead_suite._script_two(stub, beat("do", SMILE), beat("say", MARCUS, intent="sincere"))
        stub.script("extraction_backstop", [lead_suite.NO_CLAIMS])
        answer = await respond(client, story, lead_suite._two(ids), {KEY: "l-1"})
        assert answer.status_code == 200, answer.text
        assert len(ms.render_prompts(stub, "Maren")) == 2  # the turn restarted
        op = await lead_suite._turn_op(engine, story)
        assert [(s["character_id"], s.get("continues")) for s in lead_suite._speakers(op)] == [
            (ids["Maren"], None),
            (ids["Maren"], True),
            (ids["Linda"], None),
        ]
        texts = [b["text"] for b in answer.json()["beats"]]
        assert [t for t in texts if t in (SMILE, MARCUS, WAVE)] == [SMILE, MARCUS, WAVE]
        assert "lead_tail_dropped" not in answer.json()["degradation"]


# -- after the streamed lead ----------------------------------------------------------------------


async def test_m12_1174_tail_repaired(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-MULTI-11, FR-EXT-16, FR-REPAIR-5: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **STREAM)
        await age_fact(engine, story, ids["Maren"], 64)
        stub.reset()
        reply = render(
            beat("do", SMILE),
            beat("say", SEVENTY, intent="sincere", propositions=[claim("I", "age", "70")]),
        )
        stub.script_stream("generation", _chunks(reply))
        stub.script(
            "regeneration", [lead_suite._regenerated("I'm sixty-four.", claim("I", "age", "64"))]
        )
        with _render_end(monkeypatch, stub) as seen:
            answer = await respond(client, story, body(ids["Wren"], "How old?"))
        assert answer.status_code == 200, answer.text
        assert seen["at_lead"] is False
        op = await lead_suite._turn_op(engine, story)
        events = await lead_suite._events(engine, op.operation_id)
        assert [e[0] for e in events][:1] == [2]
        texts = lead_suite._texts(await lead_suite._history(client, story, op.narrative_turn))
        assert SMILE in texts
        assert SEVENTY not in texts
        assert "I'm sixty-four." in texts
        assert [s.get("continues") for s in lead_suite._speakers(op)] == [None, True]
        report = await turn_report(engine, story)
        assert lead_codes(report["multi"]["lead"]) == {
            "delivered": True,
            "beats": 1,
            "stop": "none",
            "mode": "stream",
            "stream": "used",
        }


async def _copied_lines_escalated_dropped(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """``test_i_12__m12_copied_lines_escalated``'s turn, played as it is, with the outcome
    ``stream`` gives it: Ada's escalated copy of Bobby's line is flagged (``multi.copied`` 1)
    but not regenerated; it is dropped (``repair_dropped``, one ``dropped`` copied line)."""
    regenerated, dropped = i_12._copied("regenerated"), i_12._copied("dropped")
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        b = await rs.bar(client, engine)
        stub.reset()
        long = rs.reaction(
            b["Ada"], '"I told you this would happen, Bobby, every time."', kind="interjection"
        )
        ms.renders_for(
            stub,
            "Bobby",
            rs.render(beat("say", i_12.VOTE_LINE, intent="sincere"), reactions=[long]),
        )
        ms.renders_for(stub, "Ada", rs.render(beat("say", i_12.VOTE_LINE, intent="sincere")))
        stub.script("regeneration", [i_12._regenerated(i_12.JARED_OWN)])
        answer = await respond(
            client,
            b.story_id,
            body(b["Cal"], "Let's vote first.", render_character_ids=[b["Bobby"]]),
        )
        assert answer.status_code == 200, answer.text
        played = answer.json()
        assert rs.character_renders(stub) == ["Bobby", "Ada"]
        assert played["roles"][b["Ada"]] == {"role": "primary", "source": "escalated"}
        lines = i_12._lines(played, {"Bobby": b["Bobby"], "Ada": b["Ada"]})
        assert lines["Bobby"] == [i_12.VOTE_LINE], lines
        assert i_12.VOTE_LINE not in lines["Ada"], lines
        assert i_12.JARED_OWN not in lines["Ada"], lines
        assert i_12._regeneration_prompts(stub) == []
        assert "repair_dropped" in played["degradation"]
        report = await turn_report(engine, b.story_id)
        assert report["multi"]["copied"] == 1
        assert report["multi"]["lead"]["mode"] == "stream"
    assert (i_12._copied("regenerated"), i_12._copied("dropped")) == (regenerated, dropped + 1)


STREAM_DIFFERS: dict[str, tuple[str, Callable[..., Any]]] = {
    "test_i_12__m12_copied_lines_escalated": (
        "ADR-261 decision 1: Bobby's flagged first line is extracted on its own, one more "
        "extraction call; the turn's cap (9) then leaves Ada's escalated copied line one "
        "unreserved call, short of its one regeneration (two), so it is dropped "
        "(repair_dropped, copied_line) where under lead it is regenerated",
        _copied_lines_escalated_dropped,
    ),
}
"""#1112's scenarios whose own assertions fail under ``stream`` by a documented difference
from ``lead`` (the invariant still holds on their turns): the reason, and the same turn with
the assertions of the outcome ``stream`` gives it, played in the scenario's place."""


# -- #1112's invariant under ``stream`` ------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "scenario"), invariant.SCENARIOS, ids=[n for n, _ in invariant.SCENARIOS]
)
async def test_m12_1174_invariant(
    name: str,
    scenario: Callable[..., Any],
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-MULTI-11, FR-RESP-1, NFR-PERF-9: see the module docstring."""
    given: dict[str, Any] = {
        "stub_settings": stub_settings,
        "engine": engine,
        "drained_embedding_jobs": drained_embedding_jobs,
        "caplog": caplog,
    }
    if name in STREAM_DIFFERS:
        scenario = STREAM_DIFFERS[name][1]
    wanted = inspect.signature(scenario).parameters
    with forced_progressive(monkeypatch, early=progressive.STREAM) as probe:
        await scenario(**{k: v for k, v in given.items() if k in wanted})
    compared = await probe.check(engine)
    if name in invariant.NEVER_PROGRESSIVE:
        assert compared == 0, name
    else:
        assert compared, f"{name}: no progressive turn settled"
