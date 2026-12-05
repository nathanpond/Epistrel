"""E-05: salience detection (docs/04 §8; FR-COMMIT-3, NFR-QUAL-4; #157).

Each case is one render of one to three observable beats with its scene, read by #146's
``detect_salience`` at ``commitment.salience = rules_and_model`` — the ``salience_detection``
purpose through the Model Access Layer and the production span location (the model quotes each
span and the engine locates the quote in its beat, #461; a quote not found there is dropped and
counted as ``unlocated`` in the case's detail). A predicted salient span **hits** a labeled
one when both are on the same beat and share at least half of the shorter span
(``metrics.hits``).

Salience runs as the run's preset configures it (#748): the suite's ``setup`` reads one scratch
story's effective configuration on the preset (as E-09 does for its route) and plays every case
with that configuration's ``salience_detection`` route (model and params) and its
``commitment.salience_bias`` (Max: ``recall``, which counts an uncertain answer's spans salient).
Before #748 every preset was played with no route and ``balanced``, so no preset difference
reached E-05.

- ``nfr_qual_4.recall`` (rate, ≥ 95 %): over the labeled salient spans (one per salient case),
  the share some predicted salient span hits.
- ``nfr_qual_4.precision`` (rate, ≥ 70 %): over the predicted salient spans, the share that hit
  a labeled one (micro-averaged per seed: ``Suite.aggregate``).
- ``e05.f_beta3`` (report-only): F-beta with beta 3, false negatives weighted x3 (they cause
  under-commitment: the story forgets what it owes).
- ``e05.texture_clean`` (report-only): a texture-only render got no salient span.
- ``e05.answered`` (report-only): the call returned a usable answer (no degradation).

Its stub answers are scripted per case (the labeled spans, quoted), so CI gates on its stub
run.

**The declared variant** (``e05_declared``; #1108, ADR-233) scores ``commitment.salience =
declared``: the render's own declaration. Each case's beats go to the render's model (the
preset's ``generation`` route, else the run's model) through ``salience_detection``'s
``declared`` template variant, whose contract line is the render's ``SALIENCE_INSTRUCTION``;
the declared spans are located and dropped exactly as a declared render's are
(``ask_declared`` → ``declared_salience``). It measures the declaration alone, never the
backstop. Its rows are ``nfr_qual_4.declared.recall`` and ``nfr_qual_4.declared.precision``
(the same floors, never pooled with ``e05``'s). It is ``standalone`` (``run --suite
e05_declared``): no preset runs ``declared`` yet, so no certification plays it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from epistrel.core.profiles.effective import effective_configuration
from epistrel.core.profiles.schema import ProfileSettings
from epistrel.core.stories import CharacterSpec, StorySpec
from epistrel.evals import scenes
from epistrel.evals.gate import Direction, Metric, Rule
from epistrel.evals.metrics import f_beta, hits
from epistrel.evals.suites import (
    Aggregate,
    CaseModel,
    Counts,
    Outcome,
    Suite,
    Value,
    register,
)
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.commit.salience import (
    Beat,
    SalienceBias,
    SalienceVerdict,
    ask_declared,
    detect_salience,
    salience_bias,
)
from epistrel.orchestrator.models.config import Route, routes_of
from epistrel.orchestrator.models.registry import GENERATION, SALIENCE_DETECTION, SceneContext

if TYPE_CHECKING:
    from epistrel.core.context import RequestContext
    from epistrel.engine import Engine
    from epistrel.evals.runner import CaseContext, Scratch

RECALL = "nfr_qual_4.recall"
PRECISION = "nfr_qual_4.precision"
F_BETA = "e05.f_beta3"
TEXTURE_CLEAN = "e05.texture_clean"
ANSWERED = "e05.answered"
DECLARED_RECALL = "nfr_qual_4.declared.recall"
DECLARED_PRECISION = "nfr_qual_4.declared.precision"
DECLARED_F_BETA = "e05.declared.f_beta3"
DECLARED_TEXTURE_CLEAN = "e05.declared.texture_clean"
DECLARED_ANSWERED = "e05.declared.answered"
BETA = 3.0
CALL_DEADLINE_S = 300.0


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SalienceBeatIn(_Model):
    kind: Literal["say", "do", "narration"]
    speaker: str | None = None
    text: str = Field(min_length=1, max_length=4000)


class SalienceInputsIn(_Model):
    beats: list[SalienceBeatIn] = Field(min_length=1, max_length=10)
    present: list[str] = Field(default_factory=list)
    last_beats: list[str] = Field(default_factory=list)


class LabeledSpan(_Model):
    beat: int = Field(ge=0)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    subject: str
    relation: str
    object: str | None = None


class SalienceCase(CaseModel):
    family: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    origin: Literal["whitepaper", "authored", "paraphrase"]
    inputs: SalienceInputsIn
    expected: list[LabeledSpan]


def beats_of(case: SalienceCase) -> list[Beat]:
    return [
        Beat(index=i, kind=b.kind, text=b.text, speaker_name=b.speaker)
        for i, b in enumerate(case.inputs.beats)
    ]


def score(
    expected: Sequence[LabeledSpan], predicted: Sequence[tuple[int, int, int]]
) -> tuple[int, int, int, int]:
    """``(labeled hit, labeled missed, predicted hit, predicted false)``."""

    def hit(label: LabeledSpan, p: tuple[int, int, int]) -> bool:
        return p[0] == label.beat and hits((label.start, label.end), (p[1], p[2]))

    found = sum(1 for e in expected if any(hit(e, p) for p in predicted))
    right = sum(1 for p in predicted if any(hit(e, p) for e in expected))
    return found, len(expected) - found, right, len(predicted) - right


@register
class E05Suite(Suite):
    name = "e05"
    title = "E-05: salience detection (salient vs texture)"
    set_path = "salience/cases.jsonl"
    min_cases = 300
    guarantees = ("salience",)
    ci_gate = True
    case_model = SalienceCase
    metrics = (
        Metric(RECALL, Rule.rate, 0.95, Direction.at_least, "a labeled salient span was found"),
        Metric(
            PRECISION,
            Rule.rate,
            0.70,
            Direction.at_least,
            "a predicted salient span is a labeled one",
        ),
        Metric(F_BETA, Rule.informational, description="F-beta, false negatives weighted x3"),
        Metric(
            TEXTURE_CLEAN,
            Rule.informational,
            description="a texture-only render got no salient span",
        ),
        Metric(ANSWERED, Rule.informational, description="the call returned a usable answer"),
    )
    reading_notes = (
        "E-05 counts a predicted salient span as a hit when it is on the labeled span's beat "
        "and shares at least half of the shorter span; recall and precision are micro-averaged "
        "over spans per seed, and `e05.f_beta3` weights a missed salient span three times a "
        "false one.",
    )

    recall_id = RECALL
    precision_id = PRECISION
    f_beta_id = F_BETA
    texture_clean_id = TEXTURE_CLEAN
    answered_id = ANSWERED

    def __init__(self) -> None:
        self.scratch: Scratch | None = None
        self.routes: dict[str, Route] = {}
        self.bias: SalienceBias = "balanced"

    async def setup(self, engine: Engine, ctx: RequestContext) -> None:
        """#748: the run's preset's ``salience_detection`` route and salience bias, read from a
        scratch story on the preset (``scenes.structured``)."""
        from epistrel.evals.runner import Scratch

        self.scratch = Scratch(engine, "e05-salience")
        created = await self.scratch.create(
            StorySpec(
                characters=[
                    CharacterSpec(
                        name="Cal", definition="A traveller.", true_age=30, is_player=True
                    )
                ]
            )
        )
        await scenes.structured(engine, ctx, created.story_id)
        async with engine.db.connect() as conn:
            profile = await effective_configuration(conn, created.story_id)
        self.configure(profile.settings)

    def configure(self, settings: ProfileSettings) -> None:
        """The route and bias the suite plays (#748): ``salience_detection``'s."""
        route = routes_of(settings).get(SALIENCE_DETECTION.name)
        self.routes = {} if route is None else {SALIENCE_DETECTION.name: route}
        self.bias = salience_bias(settings)

    async def teardown(self, engine: Engine, ctx: RequestContext) -> None:
        try:
            if self.scratch is not None:
                await self.scratch.delete_all()
        finally:
            self.scratch, self.routes, self.bias = None, {}, "balanced"

    async def verdict(self, ctx: CaseContext, case: SalienceCase) -> SalienceVerdict:
        """The case's salience as the suite reads it: ``detect_salience``."""
        return await detect_salience(
            beats_of(case),
            SceneContext(present_entities=case.inputs.present, last_beats=case.inputs.last_beats),
            mode="rules_and_model",
            models=ctx.models,
            budget=TurnBudget(deadline_s=CALL_DEADLINE_S),
            routes=self.routes,
            bias=self.bias,
        )

    async def evaluate(self, ctx: CaseContext, case: CaseModel) -> Outcome:
        assert isinstance(case, SalienceCase)  # noqa: S101 - load() validated it as case_model
        verdict = await self.verdict(ctx, case)
        predicted = [(s.span.beat, s.span.start, s.span.end) for s in verdict.salient]
        found, missed, right, wrong = score(case.expected, predicted)
        observations: dict[str, bool | None] = {self.answered_id: not verdict.degradation}
        if case.expected:
            observations[self.recall_id] = found == len(case.expected)
        else:
            observations[self.texture_clean_id] = not predicted
        if predicted:
            observations[self.precision_id] = wrong == 0
        return Outcome(
            observations,
            output=json.dumps(predicted),
            detail={
                "found": found,
                "missed": missed,
                "right": right,
                "wrong": wrong,
                "unlocated": len(verdict.unlocated),
                "degradation": list(verdict.degradation),
                "promoted": verdict.promoted,
            },
        )

    def error_metrics(self, case: CaseModel) -> frozenset[str]:
        """#530: ``answered``, and recall on a case with labelled spans (``texture_clean`` on
        one without); precision has no prediction to judge."""
        assert isinstance(case, SalienceCase)  # noqa: S101 - load() validated it as case_model
        return frozenset(
            {self.answered_id, self.recall_id if case.expected else self.texture_clean_id}
        )

    def error_detail(self, case: CaseModel) -> Mapping[str, Any]:
        """#530: every labelled span missed, nothing predicted (``aggregate``'s counts)."""
        assert isinstance(case, SalienceCase)  # noqa: S101 - load() validated it as case_model
        return {"found": 0, "missed": len(case.expected), "right": 0, "wrong": 0}

    def aggregate(self, outcomes: Sequence[Outcome]) -> Mapping[str, Aggregate]:
        total = {k: sum(int(o.detail.get(k, 0)) for o in outcomes) for k in
                 ("found", "missed", "right", "wrong")}  # fmt: skip
        labeled = total["found"] + total["missed"]
        predicted = total["right"] + total["wrong"]
        recall = total["found"] / labeled if labeled else 0.0
        precision = total["right"] / predicted if predicted else 0.0
        return {
            self.recall_id: Counts(total["found"], total["missed"]),
            self.precision_id: Counts(total["right"], total["wrong"]),
            self.f_beta_id: Value(
                f_beta(precision, recall, BETA) if labeled else None, len(outcomes)
            ),
        }

    def stub_answers(self, case: CaseModel) -> Mapping[str, str]:
        assert isinstance(case, SalienceCase)  # noqa: S101 - load() validated it as case_model
        salient = [
            {
                "beat": e.beat,
                "span": case.inputs.beats[e.beat].text[e.start : e.end],
                "proposition_sketch": {
                    "subject": e.subject,
                    "relation": e.relation,
                    "object": e.object,
                    "time": None,
                },
            }
            for e in case.expected
        ]
        labeled = {e.beat for e in case.expected}
        texture = [
            {"beat": i, "span": b.text} for i, b in enumerate(case.inputs.beats) if i not in labeled
        ]
        return {SALIENCE_DETECTION.name: json.dumps({"salient": salient, "texture": texture})}


@register
class E05DeclaredSuite(E05Suite):
    """E-05's declared variant (see the module docstring; #1108, ADR-233)."""

    name = "e05_declared"
    title = "E-05 (declared): the render's declared salience (salient vs texture)"
    standalone = True
    recall_id = DECLARED_RECALL
    precision_id = DECLARED_PRECISION
    f_beta_id = DECLARED_F_BETA
    texture_clean_id = DECLARED_TEXTURE_CLEAN
    answered_id = DECLARED_ANSWERED
    metrics = (
        Metric(
            DECLARED_RECALL,
            Rule.rate,
            0.95,
            Direction.at_least,
            "a labeled salient span was declared",
        ),
        Metric(
            DECLARED_PRECISION,
            Rule.rate,
            0.70,
            Direction.at_least,
            "a declared salient span is a labeled one",
        ),
        Metric(
            DECLARED_F_BETA, Rule.informational, description="F-beta, false negatives weighted x3"
        ),
        Metric(
            DECLARED_TEXTURE_CLEAN,
            Rule.informational,
            description="a texture-only render declared no salient span",
        ),
        Metric(
            DECLARED_ANSWERED,
            Rule.informational,
            description="the declaration call returned a usable answer",
        ),
    )
    reading_notes = (
        "E-05 declared (ADR-233) asks the render's model to declare a written passage's salience "
        "under the render's own salience instruction, and locates the declared spans as a "
        "`declared` render's are; it scores the declaration alone (no backstop). A hit is as in "
        "E-05, and its rows are never pooled with E-05's.",
    )

    def configure(self, settings: ProfileSettings) -> None:
        """The preset's ``generation`` route (the render's model), played as
        ``salience_detection``'s (the declared variant goes through that purpose)."""
        route = routes_of(settings).get(GENERATION.name)
        self.routes = {} if route is None else {SALIENCE_DETECTION.name: route}
        self.bias = "balanced"

    async def verdict(self, ctx: CaseContext, case: SalienceCase) -> SalienceVerdict:
        return await ask_declared(
            beats_of(case),
            SceneContext(present_entities=case.inputs.present, last_beats=case.inputs.last_beats),
            models=ctx.models,
            budget=TurnBudget(deadline_s=CALL_DEADLINE_S),
            routes=self.routes,
        )

    def stub_answers(self, case: CaseModel) -> Mapping[str, str]:
        """The labeled spans, declared on their beats (quoted, as the render declares them)."""
        assert isinstance(case, SalienceCase)  # noqa: S101 - load() validated it as case_model
        beats: dict[int, list[dict[str, Any]]] = {}
        for e in case.expected:
            beats.setdefault(e.beat, []).append(
                {
                    "span": case.inputs.beats[e.beat].text[e.start : e.end],
                    "proposition_sketch": {
                        "subject": e.subject,
                        "relation": e.relation,
                        "object": e.object,
                        "time": None,
                    },
                }
            )
        answer = {"beats": [{"beat": n, "salient": items} for n, items in sorted(beats.items())]}
        return {SALIENCE_DETECTION.name: json.dumps(answer)}


__all__ = [
    "DECLARED_PRECISION",
    "DECLARED_RECALL",
    "PRECISION",
    "RECALL",
    "E05DeclaredSuite",
    "E05Suite",
    "SalienceCase",
    "score",
]
