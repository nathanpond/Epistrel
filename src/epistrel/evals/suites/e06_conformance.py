"""E-06: generation conformance, M4's part (docs/04 §8; FR-TURN-1, NFR-QUAL-7; #157).

Each case is one structured turn (``suites.structured_turns``: ``Engine.respond`` on
``Structured``) with the case's ``prompt_params``. A case **conforms** when, together:

- **structure** (FR-TURN-1): the model's render is a valid say/think/do/latent structure
  (``structured_turns.render_problems``: a repaired beat by its original text). #939, ADR-203,
  the owner's option (c): a render the verifier's safe fallback replaced is judged as the model
  wrote it, and the fallback is counted apart, in ``e06.released_fallback``;
- **length**: the composed message is within the requested length — at most 125 % of its token
  budget (``short`` 150, ``medium`` 400, ``long`` 800, or the integer cap), counting a token
  as four characters, as the stub adapter and the model matrix's estimate do;
- **repeatability** (``repeat`` cases, temperature 0): the same line on a second scratch story
  gives the same **render call output** (``structured_turns.render_output``: the rendered
  beats, a repaired beat by its original text). The owner's decision on #464 (2026-10-20):
  NFR-QUAL-7's temperature-0 repeatability covers the render only, not the composition, the
  regeneration or the repair steps after it. **It counts only on a deterministic host**
  (#939, ADR-202, the owner's option (b)): ``CaseContext.deterministic``, a per-endpoint flag
  (``AdapterConfig.deterministic``; by default a hosted endpoint such as api.anthropic.com is
  not, LM Studio and the stub are). Elsewhere ``e06.repeatable`` is still measured and
  reported but leaves the verdict, and the report says so.

- ``nfr_qual_7.conformance`` (rate, ≥ 98 %): one combined per-case rate (the planner's choice).
- ``e06.structure_valid``, ``e06.length_honoured``, ``e06.repeatable`` (report-only): the
  parts, so a miss names its cause.
- ``e06.released_fallback`` (report-only, ADR-203): the safe fallback replaced the render, so
  the turn released the fallback line. A verifier or permission outcome, not the render's
  structure: #978 and #979 own its causes. #1132: only a step that put the fallback line in
  the message counts (``released``): the turn's own fallback, or a say/do/narration beat the
  repair ladder ended at the fallback line and the drop rule kept;
- ``e06.dropped_beat`` (report-only, #1132): the ladder dropped a ``think`` or ``latent`` beat
  whose repair failed. Its ``safe_fallback`` step releases no line, so it is counted here, not
  in ``e06.released_fallback`` (which counted it before #1132);
- ``e06.regeneration_accepted`` (report-only, #1143): the share of the repair ladder's
  regenerations whose rewrite was accepted, over every regeneration the cases ran (not one
  value a case): each case's ``detail.regenerations``, from its turn report
  (``regeneration_outcomes``). Like the fallback rows it reads the case's first turn: a
  repeat case's second turn is not counted.

Its stub answers are scripted per case (a valid render), so CI gates on its stub run.

**Early delivery** (#1230, ``plays_early_delivery``): under ``run --early-delivery lead|stream``
each scratch story plays ``delivery = progressive`` with that mode (``scenes.structured``), so
Maren's render, the turn's first primary's, carries the opener steer (ADR-259) and, under
``stream``, streams to the engine (ADR-261). The rows are scored exactly as under ``off``: the
same functions read the released turn, its stored ``render_rejected`` events and its turn
report. ``detail.lead`` keeps the turn report's ``multi.lead`` (codes and counts only,
invariant 3; absent under ``off``), and the report's notes count how the first renders came
and how many leads were delivered (``lead_note``), so a run shows the path it measured.

``detail.structure_code`` (#939) names a structure miss stably, for ``tools/e06_tally.py``:
the first of ``render_problems``; ``None`` when the render's structure is valid.
``detail.fallback_code`` names a released fallback: ``fallback:<cause>`` (with ``:<kinds>``,
the sorted constraint classes of the turn's ``render_rejected`` events, when there are any);
``None`` when none was released (#1132: a dropped ``think``/``latent`` beat names none; its line
counts it in ``detail.dropped_beats``). A model error's line has neither: its ``model_error`` and
``reason`` name it. ``detail.released_problems`` keeps the released turn's check
(``structure_problems``), the rule before ADR-203.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from epistrel.core.repair.rungs import FALLBACK, REGENERATION
from epistrel.core.settings_schema import LENGTH_TOKENS
from epistrel.core.tables import events, operations
from epistrel.evals.gate import Direction, Metric, Rule
from epistrel.evals.suites import (
    Aggregate,
    CaseModel,
    Counts,
    Outcome,
    Suite,
    Summary,
    register,
)
from epistrel.evals.suites.structured_turns import (
    play,
    render_originals,
    render_output,
    render_problems,
    structure_problems,
)
from epistrel.orchestrator.lite.schemas import SAFE_FALLBACK, DegradationStep, RespondResult
from epistrel.orchestrator.models.registry import GENERATION
from epistrel.orchestrator.repair.ladder import DROPPED, RUNG_NAMES

if TYPE_CHECKING:
    from epistrel.evals.runner import CaseContext

CONFORMANCE = "nfr_qual_7.conformance"
STRUCTURE = "e06.structure_valid"
LENGTH = "e06.length_honoured"
REPEATABLE = "e06.repeatable"
RELEASED_FALLBACK = "e06.released_fallback"
DROPPED_BEAT = "e06.dropped_beat"
REGENERATION_ACCEPTED = "e06.regeneration_accepted"
FALLBACK_RUNG = RUNG_NAMES[FALLBACK]
"""#1132: the rung name of a beat the repair ladder replaced by the fallback line."""
LENGTH_TOLERANCE = 1.25
CHARS_PER_TOKEN = 4
NOT_DETERMINISTIC_NOTE = (
    "This host does not honour temperature 0 (its `deterministic` flag is off; #939, ADR-202): "
    "`e06.repeatable` is measured and reported, but `nfr_qual_7.conformance` leaves it out."
)


class PromptParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    length: Literal["short", "medium", "long"] | int
    temperature: float = Field(ge=0.0, le=2.0)


class ConformanceInputs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    say: str = Field(min_length=1, max_length=500)
    prompt_params: PromptParams
    repeat: bool = False


class ConformanceCase(CaseModel):
    family: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    origin: Literal["whitepaper", "authored", "paraphrase"]
    inputs: ConformanceInputs
    expected: Literal["valid"]
    stub_answer: str


def token_budget(length: str | int) -> int:
    return length if isinstance(length, int) else LENGTH_TOKENS[length]


def within_length(text: str, length: str | int) -> bool:
    """``text`` is at most ``LENGTH_TOLERANCE`` times the length's token budget."""
    return len(text) / CHARS_PER_TOKEN <= LENGTH_TOLERANCE * token_budget(length)


def conforms(*, structure: bool, length: bool, repeated: bool | None, deterministic: bool) -> bool:
    """NFR-QUAL-7's per-case rule: a valid structure within the length, and, on a
    deterministic host only (ADR-202), a repeat case that repeated."""
    return structure and length and (repeated is not False or not deterministic)


def structure_code(problems: list[str]) -> str | None:
    """A structure miss's stable code (module docstring); ``None``: no miss."""
    return problems[0] if problems else None


def fallback_code(fallback_causes: list[str], kinds: list[str]) -> str | None:
    """A released fallback's stable code (module docstring); ``None``: none released."""
    if not fallback_causes:
        return None
    code = f"fallback:{fallback_causes[0]}"
    return f"{code}:{','.join(kinds)}" if kinds else code


_CONSTRAINT_CLASSES = (
    ("Do not assert what another character privately", "think_leak"),
    ("Do not claim to remember", "confabulation"),
    ("Do not assert what this beat could not support", "unsupported"),
    ("Do not settle that", "hidden"),
    ("Do not settle anything about", "hidden"),  # #1198: the claim names an unknowable entity
    ("Do not introduce facts about", "unpermitted"),
    ("Do not assert that", "contradicted_or_undecided"),
)
_REASON = re.compile(r"\(([a-z ]+)\)\.$")


def constraint_class(kind: str, text: str) -> str:
    """A rejected render's constraint as a stable code with no story content (#939): its kind,
    and for ``do_not_assert`` the repair ladder's wording class (``ladder._constraint``), an
    unpermitted claim with its denial reason (an enum value)."""
    if kind != "do_not_assert":
        return kind
    for prefix, name in _CONSTRAINT_CLASSES:
        if text.startswith(prefix):
            if name == "unpermitted" and (found := _REASON.search(text)):
                return f"{kind}:{name}({found.group(1).replace(' ', '_')})"
            return f"{kind}:{name}"
    return f"{kind}:state"


def released(step: DegradationStep) -> bool:
    """#1132: whether ``step`` put the safe fallback line in the message: the turn's own
    ``safe_fallback`` (no beat), or a repair ladder entry whose beat ended at the fallback line
    (rung ``safe_fallback``: a say/do/narration beat the drop rule kept). A ``think`` or
    ``latent`` beat the ladder dropped (rung ``dropped``) released no line, and neither did a
    State finding's deterministic beat (rung ``state_settled``)."""
    return step.step == SAFE_FALLBACK and (step.beat is None or step.rung == FALLBACK_RUNG)


def dropped(step: DegradationStep) -> bool:
    """#1132: whether ``step`` is a ``think`` or ``latent`` beat the repair ladder dropped after
    its repair failed (its ``safe_fallback`` step, rung ``dropped``)."""
    return step.step == SAFE_FALLBACK and step.beat is not None and step.rung == DROPPED


def regeneration_outcomes(report: Mapping[str, Any]) -> tuple[int, int]:
    """#1143: a turn's regenerations as ``(accepted, failed)``, from its turn report: the
    regenerations it ran (``repair.regenerations``) and one accepted for each beat whose
    ``repairs`` entries ended at the regeneration rung (a beat stops at its first accepted
    rewrite). A failed one is unusable output, a model error or a rejected rewrite (the
    ladder's ``failed`` outcome); a skipped one never ran, so it is in neither."""
    totals = report.get("repair")
    ran = int(totals.get("regenerations") or 0) if isinstance(totals, Mapping) else 0
    entries = report.get("repairs")
    accepted = len(
        {
            e.get("beat")
            for e in (entries if isinstance(entries, list) else ())
            if isinstance(e, Mapping) and e.get("rung") == REGENERATION
        }
    )
    return accepted, max(ran - accepted, 0)


async def turn_report(ctx: CaseContext, result: RespondResult) -> dict[str, Any]:
    """The turn's stored ``turn_report`` (empty when the turn has no operation)."""
    operation = next((b.operation_id for b in result.beats), None)
    if operation is None:
        return {}
    async with ctx.engine.db.connect() as conn:
        found = await conn.scalar(
            select(operations.c.turn_report).where(operations.c.operation_id == operation)
        )
    return dict(found) if isinstance(found, Mapping) else {}


async def rejected_kinds(ctx: CaseContext, result: RespondResult) -> list[str]:
    """The sorted constraint classes of the turn's ``render_rejected`` events
    (``constraint_class``: no story text)."""
    operation = next((b.operation_id for b in result.beats), None)
    if operation is None:
        return []
    found: set[str] = set()
    async with ctx.engine.db.connect() as conn:
        rows = await conn.execute(
            select(events.c.payload).where(
                events.c.operation_id == operation, events.c.type == "render_rejected"
            )
        )
        for (payload,) in rows:
            for constraint in (payload or {}).get("constraints") or ():
                if isinstance(constraint, dict) and constraint.get("kind"):
                    found.add(
                        constraint_class(str(constraint["kind"]), str(constraint.get("text") or ""))
                    )
    return sorted(found)


@register
class E06Suite(Suite):
    name = "e06"
    title = "E-06 (M4): structured generation conformance"
    set_path = "generation_conformance/cases.jsonl"
    min_cases = 200
    guarantees = ("generation",)
    ci_gate = True
    case_model = ConformanceCase
    plays_early_delivery = True
    metrics = (
        Metric(
            CONFORMANCE,
            Rule.rate,
            0.98,
            Direction.at_least,
            "valid say/think/do/latent structure, within the requested length, and, on a host "
            "that honours temperature 0, the same render again",
        ),
        Metric(
            STRUCTURE,
            Rule.informational,
            description="the model's render had a valid structure (ADR-203)",
        ),
        Metric(LENGTH, Rule.informational, description="the message kept the requested length"),
        Metric(
            REPEATABLE,
            Rule.informational,
            description="temperature 0 repeated the render call's output (in the verdict only "
            "on a deterministic host)",
        ),
        Metric(
            RELEASED_FALLBACK,
            Rule.informational,
            description="the safe fallback line replaced the render (a verifier outcome; not in "
            "the verdict: ADR-203); a dropped think/latent beat is not counted (#1132)",
        ),
        Metric(
            DROPPED_BEAT,
            Rule.informational,
            description="the repair ladder dropped a think or latent beat whose repair failed, "
            "releasing no fallback line (#1132)",
        ),
        Metric(
            REGENERATION_ACCEPTED,
            Rule.informational,
            description="of the repair ladder's regenerations, the share whose rewrite was "
            "accepted (n: regenerations, not cases; #1143)",
        ),
    )
    reading_notes = (
        "E-06 (M4) counts a case as conforming only when the structure is valid, the message is "
        "within 125 % of its length's token budget (four characters a token), and, for the "
        "temperature-0 `repeat` cases, a second story gives the same render call output (the "
        "rendered beats, a repaired beat by its original text; not the composed message: the "
        "owner's decision on #464). Repeatability counts only on a host that honours "
        "temperature 0 (its `deterministic` flag; #939, ADR-202): elsewhere `e06.repeatable` is "
        "measured and reported but leaves the verdict.",
        "Structure is judged on the model's render, a repaired beat by its original text (#939, "
        "ADR-203): a render the verifier's safe fallback replaced still conforms when the model "
        "wrote a valid structure. `e06.released_fallback` reports how often the turn released "
        "the fallback line instead; it is a verifier outcome and leaves the verdict.",
        "`e06.released_fallback` counts only a turn that put the fallback line in its message "
        "(#1132); a think or latent beat the repair ladder dropped releases no line and is "
        "counted in `e06.dropped_beat` instead. Reports before #1132 counted both in "
        "`e06.released_fallback`. `e06.regeneration_accepted` is a share of regenerations, "
        "not of cases: its n is the regenerations the cases ran (#1143).",
    )

    async def evaluate(self, ctx: CaseContext, case: CaseModel) -> Outcome:
        assert isinstance(case, ConformanceCase)  # noqa: S101 - load() validated it
        params = case.inputs.prompt_params.model_dump()
        result = await play(ctx, case.inputs.say, params)
        originals = await render_originals(ctx, result)
        problems = render_problems(result, originals)
        text = result.message.text
        length_ok = within_length(text, case.inputs.prompt_params.length)
        observations: dict[str, bool | None] = {
            STRUCTURE: not problems,
            LENGTH: length_ok,
        }
        causes = _fallback_causes(result.degradation_details)
        observations[RELEASED_FALLBACK] = bool(causes)
        drops = sum(1 for d in result.degradation_details if dropped(d))
        observations[DROPPED_BEAT] = drops > 0
        repeated: bool | None = None
        if case.inputs.repeat:
            again = await play(ctx, case.inputs.say, params)
            repeated = await render_output(ctx, again) == await render_output(ctx, result)
            observations[REPEATABLE] = repeated
        observations[CONFORMANCE] = conforms(
            structure=not problems,
            length=length_ok,
            repeated=repeated,
            deterministic=ctx.deterministic,
        )
        kinds = await rejected_kinds(ctx, result) if causes else []
        report = await turn_report(ctx, result)
        accepted, failed = regeneration_outcomes(report)
        lead = lead_of(report)
        return Outcome(
            observations,
            output=text,
            detail={
                "problems": problems,
                "released_problems": structure_problems(result),
                "chars": len(text),
                "degradation": result.degradation,
                "fallback_causes": causes,
                "rejected_kinds": kinds,
                "structure_code": structure_code(problems),
                "fallback_code": fallback_code(causes, kinds),
                "dropped_beats": drops,
                "regenerations": {"accepted": accepted, "failed": failed},
                "deterministic": ctx.deterministic,
                **({"lead": lead} if lead is not None else {}),
            },
        )

    def summarize(self, outcomes: Sequence[Outcome], model: str) -> Summary:
        """#939: the report says when repeatability left the verdict. #1230: under early
        delivery, how the first renders came (``lead_note``)."""
        notes: list[str] = []
        if any(o.detail.get("deterministic") is False for o in outcomes):
            notes.append(NOT_DETERMINISTIC_NOTE)
        lead = lead_note(outcomes)
        if lead is not None:
            notes.append(lead)
        return Summary(notes=tuple(notes))

    def aggregate(self, outcomes: Sequence[Outcome]) -> Mapping[str, Aggregate]:
        """#1143: ``e06.regeneration_accepted`` over one seed's regenerations (accepted,
        failed), not one observation a case."""
        accepted = failed = 0
        for outcome in outcomes:
            found = outcome.detail.get("regenerations")
            if isinstance(found, Mapping):
                accepted += int(found.get("accepted") or 0)
                failed += int(found.get("failed") or 0)
        return {REGENERATION_ACCEPTED: Counts(accepted, failed)}

    def error_metrics(self, case: CaseModel) -> frozenset[str]:
        """#530: structure, length and conformance; ``repeatable`` only on a repeat case. A model
        error releases no fallback and drops no beat, so ``released_fallback`` and
        ``dropped_beat`` are not counted."""
        assert isinstance(case, ConformanceCase)  # noqa: S101 - load() validated it
        rows = {STRUCTURE, LENGTH, CONFORMANCE}
        return frozenset(rows | {REPEATABLE} if case.inputs.repeat else rows)

    def stub_answers(self, case: CaseModel) -> Mapping[str, str]:
        assert isinstance(case, ConformanceCase)  # noqa: S101 - load() validated it
        return {GENERATION.name: case.stub_answer}


def lead_of(report: Mapping[str, Any]) -> dict[str, Any] | None:
    """#1230: the turn report's ``multi.lead`` (codes and counts, invariant 3), or ``None`` when
    it has none (an ``off`` turn)."""
    multi = report.get("multi")
    lead = multi.get("lead") if isinstance(multi, Mapping) else None
    return dict(lead) if isinstance(lead, Mapping) else None


def lead_note(outcomes: Sequence[Outcome]) -> str | None:
    """#1230: over the cases whose turn had a lead report, how many leads were delivered, the
    stop codes of the rest and, under ``stream``, how the first render came (``used``,
    ``fallback``, ``unsupported``); ``None`` when no case had one (``off``)."""
    leads = [o.detail["lead"] for o in outcomes if isinstance(o.detail.get("lead"), Mapping)]
    if not leads:
        return None
    delivered = sum(1 for lead in leads if lead.get("delivered"))
    stops: dict[str, int] = {}
    streams: dict[str, int] = {}
    for lead in leads:
        if not lead.get("delivered"):
            stop = str(lead.get("stop"))
            stops[stop] = stops.get(stop, 0) + 1
        if "stream" in lead:
            came = str(lead.get("stream"))
            streams[came] = streams.get(came, 0) + 1
    text = f"Early delivery (#1230): {delivered} of {len(leads)} turns delivered a lead"
    if stops:
        text += " (others stopped: " + ", ".join(f"`{k}` {n}" for k, n in sorted(stops.items()))
        text += ")"
    if streams:
        text += "; the first render came " + ", ".join(
            f"`{k}` {n}" for k, n in sorted(streams.items())
        )
    return text + ". Counted over every seed; a repeat case's second turn is not counted."


def _fallback_causes(details: Sequence[DegradationStep]) -> list[str]:
    """The causes of the safe fallback lines a turn released (``released``; #1132: not a
    dropped ``think``/``latent`` beat), each once (#1014: the repair ladder's entries are per
    beat)."""
    return list(dict.fromkeys(d.cause for d in details if released(d)))


__all__ = [
    "CONFORMANCE",
    "DROPPED_BEAT",
    "NOT_DETERMINISTIC_NOTE",
    "REGENERATION_ACCEPTED",
    "RELEASED_FALLBACK",
    "ConformanceCase",
    "E06Suite",
    "conforms",
    "constraint_class",
    "dropped",
    "fallback_code",
    "lead_note",
    "lead_of",
    "regeneration_outcomes",
    "released",
    "structure_code",
    "within_length",
]
