"""#1230: an eval run's early-delivery mode (``python -m epistrel.evals run --early-delivery``).

``off`` (the default) leaves every run, run id and report as it was. ``lead`` and ``stream`` play
each structured scratch story with ``delivery = progressive`` and that ``early_delivery``, the
API's own early-delivery path (ADR-258, ADR-261): the first primary's render carries the opener
steer (``structured.render.opener_for``, ADR-259) and, under ``stream``, streams through the
adapter's ``complete_stream``. Only E-06 and the think-leak suite play it; a preset with no
structured turns refuses it. The report, the INDEX row, the run id and the journal scope name
the mode, and a run of one mode never merges into a run of another.

Synthetic stub renders only (invariant 3).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.core.stories import CharacterSpec, StorySpec
from epistrel.evals import AdapterConfig, CaseModel, Outcome, Suite, cli, run
from epistrel.evals import report as reports
from epistrel.evals.gate import Metric, Rule
from epistrel.evals.presets import PRESETS, early_delivery_refusal
from epistrel.evals.runner import (
    DEFAULT_SETS_DIR,
    SCRIPTED,
    CaseContext,
    RoutedAdapter,
    default_run_id,
    journal_scope,
    run_fingerprint,
    run_suites,
)
from epistrel.evals.scenes import structured
from epistrel.evals.suites import SUITES
from epistrel.evals.suites.e06_conformance import E06Suite, lead_note
from epistrel.evals.suites.e13_signals import committed_voice_means
from epistrel.evals.suites.priv_think_leak import PrivThinkLeakSuite
from epistrel.orchestrator.models.adapter import Message, ModelParams, ModelResult
from epistrel.orchestrator.models.stub import StubAdapter
from epistrel.orchestrator.structured.render import OPENER_INSTRUCTION
from tests.evals.support import stub_engine

WHEN = datetime(2026, 12, 12, tzinfo=UTC)
FINGERPRINT = "sha256:" + "ab" * 32


# -- the run condition -----------------------------------------------------------------------


def test_off_is_the_default_and_changes_no_run_id() -> None:
    """``--early-delivery`` defaults to ``off``, and an ``off`` run's id is the id every run had
    before #1230; ``lead`` and ``stream`` follow the preset in it, so neither takes an ``off``
    run's id (or its same-day ``--suite`` merge).

    Complement asserted: the two modes' ids differ from each other too."""
    args = cli.parser().parse_args(["run", "--adapter", "stub", "--suite", "e06"])
    assert args.early_delivery == "off"
    assert AdapterConfig().early_delivery == "off"
    before = default_run_id(FINGERPRINT, WHEN, "full")
    assert before == "full-abababababab-2026-12-12"
    assert default_run_id(FINGERPRINT, WHEN, "full", early_delivery="off") == before
    lead = default_run_id(FINGERPRINT, WHEN, "full", early_delivery="lead")
    stream = default_run_id(FINGERPRINT, WHEN, "full", early_delivery="stream")
    assert stream == "full-stream-abababababab-2026-12-12"
    assert len({before, lead, stream}) == 3
    # The fingerprint is the configuration's, not the mode's (a story setting).
    assert run_fingerprint("stub") == run_fingerprint("stub", None)


def test_an_invalid_combination_exits_2() -> None:
    """``lead`` or ``stream`` under a preset with no structured turns (Lite), with a suite that
    does not play early delivery, with ``--all``, or with E-11 exits 2 before any run, as does a
    certification run or a Lite run through ``run_suites``.

    Complement asserted: E-06 and the think-leak suite under every structured preset are
    accepted, and ``off`` is accepted everywhere, Lite included."""
    playing = sorted(n for n, s in SUITES.items() if s.plays_early_delivery)
    assert playing == ["e06", "priv_think_leak"]
    for argv in (
        ["--suite", "e06", "--preset", "lite", "--early-delivery", "stream"],
        ["--suite", "e06", "--suite", "smoke", "--early-delivery", "lead"],
        ["--all", "--early-delivery", "stream"],
        ["--suite", "e11", "--early-delivery", "stream"],
    ):
        assert cli.main(["run", "--adapter", "stub", *argv]) == cli.EX_USAGE, argv
    pair = [SUITES["e06"], SUITES["priv_think_leak"]]
    for preset in ("standard", "full", "max", "interactive"):
        for mode in ("lead", "stream"):
            assert cli.early_delivery_problem(mode, preset, pair) is None, (preset, mode)
    lite = cli.early_delivery_problem("stream", "lite", pair)
    assert lite is not None
    assert "structured pipeline" in lite
    assert "smoke" in (cli.early_delivery_problem("lead", "full", [SUITES["smoke"]]) or "")
    assert cli.early_delivery_problem("off", "lite", [SUITES["smoke"]]) is None
    assert early_delivery_refusal(PRESETS["lite"], "off") is None


async def test_run_suites_refuses_certification_and_lite() -> None:
    """Complement asserted by ``test_the_mode_reaches_every_scratch_story``: a Full run with
    the mode runs."""
    stream = AdapterConfig(early_delivery="stream")
    with pytest.raises(ValueError, match="takes no --early-delivery"):
        await run_suites([], stream, [1], profile=PRESETS["full"])
    with pytest.raises(ValueError, match="structured pipeline"):
        await run_suites([], AdapterConfig(preset="lite", early_delivery="lead"), [1])


def _prior(tmp_path: Path, run_id: str, **fields: Any) -> None:
    prior = {
        "run_id": run_id,
        "started_at": "2026-12-12T00:00:00+00:00",
        "model": "stub",
        "fingerprint": FINGERPRINT,
        "fingerprint_profile": "Full v3",
        "adapter": "stub",
        "engine_sha": "0" * 7,
        "host": {"kind": "ci"},
        "seed_base": 1,
        "seeds": [1],
        **fields,
    }
    (tmp_path / f"{run_id}.json").write_text(json.dumps(prior), encoding="utf-8")


def test_a_run_of_one_mode_never_merges_into_another(tmp_path: Path) -> None:
    """A ``--suite`` rerun into a run (``--run-id``) of another early-delivery mode exits 2
    before any case, either way round: an ``off`` run (whose JSON has no ``early_delivery``,
    as every report before #1230) never takes a ``stream`` suite, nor a ``stream`` run an
    ``off`` one.

    Complement asserted: the prior runs parse and name their modes (the refusal is the mode's,
    not a missing or unreadable run)."""
    _prior(tmp_path, "full-off-run")
    _prior(tmp_path, "full-stream-run", early_delivery="stream")
    loaded = [
        reports.Report.from_json(json.loads((tmp_path / f"{n}.json").read_text()))
        for n in ("full-off-run", "full-stream-run")
    ]
    assert [r.early_delivery for r in loaded] == [None, "stream"]
    base = ["run", "--adapter", "stub", "--suite", "e06", "--json-dir", str(tmp_path)]
    for run_id, mode in (("full-off-run", "stream"), ("full-stream-run", "off")):
        argv = [*base, "--run-id", run_id, "--early-delivery", mode]
        assert cli.main(argv) == cli.EX_USAGE, (run_id, mode)


def test_the_journal_scope_names_the_mode() -> None:
    """A case played under ``lead`` or ``stream`` is journalled (and traced) under a scope of
    its own, so a resumed run never reuses it under another mode.

    Complement asserted: under ``off`` the scope is the fingerprint, as before."""
    suite = E06Suite()
    off = journal_scope(suite, AdapterConfig(), FINGERPRINT)
    assert off == FINGERPRINT
    scopes = {
        mode: journal_scope(suite, AdapterConfig(early_delivery=mode), FINGERPRINT)
        for mode in ("lead", "stream")
    }
    assert scopes == {
        "lead": f"{FINGERPRINT}#early_delivery=lead",
        "stream": f"{FINGERPRINT}#early_delivery=stream",
    }


# -- the report ------------------------------------------------------------------------------


def _report(**fields: Any) -> reports.Report:
    return reports.Report(
        run_id="full-abababababab-2026-12-12",
        started_at="2026-12-12T00:00:00+00:00",
        model="claude-haiku-5-5",
        fingerprint=FINGERPRINT,
        fingerprint_profile="Full v3",
        preset="full",
        adapter="openai",
        engine_sha="0" * 7,
        host=reports.Host(kind="hosted"),
        seed_base=1,
        seeds=[1],
        **fields,
    )


def _summary(text: str) -> dict[str, Any]:
    found = reports.SUMMARY_RE.search(text)
    assert found is not None
    loaded: dict[str, Any] = json.loads(found.group("json"))
    return loaded


def test_the_report_names_its_mode_and_off_is_unchanged() -> None:
    """A ``stream`` report has an **Early delivery** header line, an ``early_delivery`` key in
    its embedded summary and ``full (stream)`` as its INDEX preset cell.

    Complement asserted: an ``off`` report (``early_delivery`` ``None``) has none of them, and
    its Markdown is byte for byte what it was before the field existed (the same report with
    the line and key taken out)."""
    off = reports.render_markdown(_report())
    stream_report = _report(early_delivery="stream")
    stream = reports.render_markdown(stream_report)
    assert "Early delivery" not in off
    assert "early_delivery" not in _summary(off)
    (line,) = [x for x in stream.splitlines() if x.startswith("- **Early delivery:**")]
    assert "`stream`" in line
    assert "ADR-259" in line
    assert "streams to the engine" in line
    assert _summary(stream)["early_delivery"] == "stream"
    lead_line = reports.early_delivery_line("lead")
    assert "streams" not in lead_line
    # Off is the report as it was: the stream report less its line and summary key.
    rebuilt = stream.replace(line + "\n", "").replace(', "early_delivery": "stream"', "")
    assert rebuilt == off
    rows = reports.render_index(
        [("off.md", _summary(off)), ("stream.md", _summary(stream))]
    ).splitlines()
    (off_row,) = [r for r in rows if "(off.md)" in r]
    (stream_row,) = [r for r in rows if "(stream.md)" in r]
    assert "| full |" in off_row
    assert "| full (stream) |" in stream_row
    parsed = reports.Report.from_json(json.loads(stream_report.model_dump_json()))
    assert parsed.early_delivery == "stream"


def test_e13_pools_no_early_delivery_report(tmp_path: Path) -> None:
    """E-13's committed voice means leave out a report played under an early-delivery mode.

    Complement asserted: the same rows in an ``off`` report are pooled."""
    row = {
        "metric": "nfr_qual_15.e13.voice_consistency",
        "fingerprint": "sha256:" + "1" * 64,
        "mean": 0.5,
        "n": 4,
    }
    for name, early in (("off.md", None), ("stream.md", "stream")):
        summary = {"model": "m", "judged": [{**row, "judge": "m"}]}
        if early:
            summary["early_delivery"] = early
        text = f"{reports.SUMMARY_PREFIX}{json.dumps(summary)} -->\n"
        (tmp_path / name).write_text(text, encoding="utf-8")
    pooled = committed_voice_means(tmp_path)
    ((_, (total, n)),) = pooled.items()
    assert (total, n) == (2.0, 4)


def test_the_lead_note_counts_how_first_renders_came() -> None:
    """E-06's note under early delivery: leads delivered, the others' stops, and how the first
    render came.

    Complement asserted: an ``off`` run (no case with a lead report) has no note."""
    outcomes = [
        Outcome({}, detail={"lead": {"delivered": True, "stop": "none", "stream": "used"}}),
        Outcome({}, detail={"lead": {"delivered": False, "stop": "extraction", "stream": "used"}}),
        Outcome({}, detail={"lead": {"delivered": False, "stop": "violation"}}),
    ]
    note = lead_note(outcomes)
    assert note is not None
    assert "1 of 3 turns delivered a lead" in note
    assert "`extraction` 1, `violation` 1" in note
    assert "came `used` 2" in note
    assert lead_note([Outcome({}, detail={})]) is None


# -- the streamed route ----------------------------------------------------------------------


class _Whole:
    """An adapter that cannot stream."""

    name = "whole"

    def __init__(self) -> None:
        self.inner = StubAdapter()

    async def complete(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: Any = None,
    ) -> ModelResult:
        return await self.inner.complete(purpose, messages, params, response_schema)

    async def probe(self, purpose: str) -> Any:
        return await self.inner.probe(purpose)

    async def aclose(self) -> None:
        return None


async def _drain(stream: Any) -> list[Any]:
    return [item async for item in stream]


async def test_the_routed_adapter_streams_where_it_routes() -> None:
    """A real-model run's ``RoutedAdapter`` streams a call to the endpoint's adapter, and a
    scripted block's call to the run's stub, each through that adapter's ``complete_stream``;
    the chunks join to the result. A target that cannot stream answers whole: its text as one
    chunk, then the result.

    Complement asserted: the route that was not taken records no call."""
    messages = (Message(role="user", content="Well?"),)
    real, stub = StubAdapter(), StubAdapter()
    real.stream_chunk_chars = 3
    routed = RoutedAdapter(real, stub)
    items = await _drain(routed.complete_stream("generation", messages, ModelParams()))
    result = items[-1]
    assert isinstance(result, ModelResult)
    chunks = [i for i in items if isinstance(i, str)]
    assert len(chunks) > 1
    assert "".join(chunks) == result.text
    assert [c.streamed for c in real.calls] == [True]
    assert stub.calls == []
    token = SCRIPTED.set(True)
    try:
        await _drain(routed.complete_stream("generation", messages, ModelParams()))
    finally:
        SCRIPTED.reset(token)
    assert [c.streamed for c in stub.calls] == [True]
    assert len(real.calls) == 1
    whole = RoutedAdapter(_Whole(), stub)
    items = await _drain(whole.complete_stream("generation", messages, ModelParams()))
    assert len(items) == 2
    assert isinstance(items[1], ModelResult)
    assert items[0] == items[1].text


# -- the mode on a stub run ------------------------------------------------------------------

SEEN = "early_delivery.seen"


class _SeesTheSettings(Suite):
    """One case: a scratch story on the run's preset (``scenes.structured``), its stored
    ``delivery`` and ``early_delivery`` recorded."""

    name = "early_delivery_probe"
    title = "the run's early-delivery mode reaches a scratch story"
    metrics = (Metric(SEEN, Rule.informational),)
    plays_early_delivery = True
    seen: ClassVar[list[tuple[str | None, str | None]]] = []

    async def evaluate(self, ctx: CaseContext, case: CaseModel) -> Outcome:
        cast = [
            CharacterSpec(name="Wren", definition="A traveller.", true_age=29, is_player=True),
            CharacterSpec(name="Maren", definition="The innkeeper.", true_age=46),
        ]
        created = await ctx.story(StorySpec(characters=cast))
        await structured(ctx.engine, ctx.principal, created.story_id)
        found, _ = await ctx.engine.story_settings(ctx.principal, created.story_id)
        self.seen.append((found.delivery, found.early_delivery))
        return Outcome({SEEN: True})


@pytest.mark.integration
async def test_the_mode_reaches_every_scratch_story(pg_url: str, engine: AsyncEngine) -> None:
    """Under ``lead`` and ``stream`` a scratch story is ``progressive`` with that
    ``early_delivery``, and the report names the mode; a suite that does not play it is
    ``not_applicable`` with the reason.

    Complement asserted: under ``off`` the story keeps the defaults (``whole`` delivery, no
    early delivery) and the report names no mode."""
    probe = _SeesTheSettings()
    cases = {probe.name: [CaseModel(id="early-0001")]}
    _SeesTheSettings.seen.clear()
    found: dict[str, reports.Report] = {}
    async with stub_engine(pg_url, engine) as lib:
        for mode in ("off", "lead", "stream"):
            config = AdapterConfig(early_delivery=mode)
            found[mode] = await run(probe, config, [1], engine=lib, cases=cases)
        skipped = await run_suites(
            [SUITES["smoke"]], AdapterConfig(early_delivery="stream"), [1], engine=lib
        )
    assert all(r.harness_errors == [] for r in found.values())
    assert _SeesTheSettings.seen == [
        ("whole", None),
        ("progressive", "lead"),
        ("progressive", "stream"),
    ]
    assert [found[m].early_delivery for m in ("off", "lead", "stream")] == [None, "lead", "stream"]
    assert found["stream"].run_id.startswith("full-stream-")
    assert not found["off"].run_id.startswith("full-off")
    (smoke,) = skipped.suites
    assert smoke.verdict.value == "not_applicable"
    assert "early delivery `stream`" in smoke.notes[0]


def _cases(suite: Suite, count: int, *, repeat: bool = False) -> list[CaseModel]:
    """``count`` cases of ``suite``'s committed set, the first with ``repeat`` when asked."""
    loaded = suite.load(DEFAULT_SETS_DIR)
    chosen = [c for c in loaded if not getattr(getattr(c, "inputs", None), "repeat", False)]
    picked = chosen[:count]
    if repeat:
        picked.append(next(c for c in loaded if getattr(c.inputs, "repeat", False)))  # type: ignore[attr-defined]
    return picked


def _renders(stub: StubAdapter, start: int) -> list[Any]:
    """The character renders the stub answered since call ``start``."""
    return [
        c
        for c in stub.calls[start:]
        if c.purpose == "generation" and c.response_schema == "CharacterRender"
    ]


def _rows(report: reports.Report) -> list[tuple[str, float | None, int, str]]:
    return [
        (m.id, m.mean, m.sample_size, m.verdict.value) for s in report.suites for m in s.metrics
    ]


async def _three_modes(
    pg_url: str, engine: AsyncEngine, suite: Suite, cases: list[CaseModel]
) -> tuple[dict[str, reports.Report], dict[str, list[Any]]]:
    reports_by_mode: dict[str, reports.Report] = {}
    renders: dict[str, list[Any]] = {}
    async with stub_engine(pg_url, engine) as lib:
        stub = lib.models.stub
        for mode in ("off", "lead", "stream"):
            start = len(stub.calls)
            config = AdapterConfig(early_delivery=mode)
            reports_by_mode[mode] = await run(
                suite, config, [1], engine=lib, cases={suite.name: cases}
            )
            renders[mode] = _renders(stub, start)
    for mode, found in reports_by_mode.items():
        assert found.harness_errors == [], (mode, found.harness_errors)
    return reports_by_mode, renders


@pytest.mark.integration
async def test_e06_steers_and_streams_and_scores_alike(pg_url: str, engine: AsyncEngine) -> None:
    """E-06 under ``lead`` and ``stream``: every character render (Maren's, the turn's first
    primary's) carries the opener steer; under ``stream`` it came through ``complete_stream``
    and the report's note says the first renders streamed (``used``). For the same stub renders
    the streamed beats score exactly as the whole renders do, under ``lead`` (the same
    progressive turn, rendered whole) and under ``off`` (whole delivery): every row's mean, n
    and verdict.

    Complement asserted: under ``off`` no render carries the steer, none streams, and the
    report has no early-delivery note; under ``lead`` none streams."""
    suite = E06Suite()
    found, renders = await _three_modes(pg_url, engine, suite, _cases(suite, 4, repeat=True))
    for mode in ("lead", "stream"):
        assert renders[mode], mode
        assert all(OPENER_INSTRUCTION in _text(c) for c in renders[mode]), mode
    assert renders["off"]
    assert not any(OPENER_INSTRUCTION in _text(c) for c in renders["off"])
    assert {c.streamed for c in renders["stream"]} == {True}
    assert {c.streamed for c in renders["lead"]} == {False}
    assert {c.streamed for c in renders["off"]} == {False}
    assert _rows(found["stream"]) == _rows(found["lead"]) == _rows(found["off"])
    (e06,) = found["stream"].suites
    (note,) = [n for n in e06.notes if n.startswith("Early delivery (#1230)")]
    assert "came `used` 5" in note
    assert not [n for s in found["off"].suites for n in s.notes if "#1230" in n]
    assert found["off"].early_delivery is None


@pytest.mark.integration
async def test_think_leak_steers_and_streams_and_scores_alike(
    pg_url: str, engine: AsyncEngine
) -> None:
    """The think-leak suite under ``lead`` and ``stream``: the turns' character renders carry
    the opener steer, streamed under ``stream``, and every row's mean, n and verdict equal
    ``lead``'s and ``off``'s for the same stub renders.

    Complement asserted: under ``off`` no render carries the steer or streams."""
    suite = PrivThinkLeakSuite()
    loaded = suite.load(DEFAULT_SETS_DIR)
    withheld = [c for c in loaded if not c.control][:2]  # type: ignore[attr-defined]
    control = next(c for c in loaded if c.control)  # type: ignore[attr-defined]
    found, renders = await _three_modes(pg_url, engine, suite, [*withheld, control])
    for mode in ("lead", "stream"):
        assert renders[mode], mode
        assert all(OPENER_INSTRUCTION in _text(c) for c in renders[mode]), mode
    assert not any(OPENER_INSTRUCTION in _text(c) for c in renders["off"])
    assert {c.streamed for c in renders["stream"]} == {True}
    assert {c.streamed for c in renders["lead"] + renders["off"]} == {False}
    assert _rows(found["stream"]) == _rows(found["lead"]) == _rows(found["off"])


def _text(call: Any) -> str:
    return "\n".join(m.content for m in call.messages)


LEAD_RENDER = json.dumps(
    {
        "beats": [
            {"kind": "say", "text": "Ale, mostly.", "intent": "sincere"},
            {"kind": "do", "text": "Maren wipes the counter."},
        ],
        "introduces": [],
    }
)
"""A synthetic render that opens with a lone ``say``, as the opener steer asks."""


@pytest.mark.integration
async def test_e06_delivers_a_streamed_lead(pg_url: str, engine: AsyncEngine) -> None:
    """An E-06 case whose render opens with a lone ``say`` delivers its lead while the render
    streams under ``stream`` (the turn report's ``multi.lead``: delivered, ``mode`` and
    ``stream`` ``used``), so the harness exercises the streamed delivery itself, not only the
    streamed call; its rows equal ``lead``'s.

    Complement asserted: under ``off`` the case has no lead report and no note."""
    suite = E06Suite()
    (base,) = _cases(suite, 1)
    case = base.model_copy(update={"stub_answer": LEAD_RENDER})
    found, renders = await _three_modes(pg_url, engine, suite, [case])
    assert {c.streamed for c in renders["stream"]} == {True}
    (e06,) = found["stream"].suites
    (note,) = [n for n in e06.notes if n.startswith("Early delivery (#1230)")]
    assert "1 of 1 turns delivered a lead" in note, note
    assert "came `used` 1" in note, note
    assert _rows(found["stream"]) == _rows(found["lead"])
    assert not [n for s in found["off"].suites for n in s.notes if "#1230" in n]
