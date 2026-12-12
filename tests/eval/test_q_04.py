"""Q-04: knowledge-asymmetry correctness, M5 (docs/04 §8; FR-EPI-1,5, NFR-QUAL-1; #179).

The ``q04`` suite asks a character about another character's private fact through
``Engine.respond`` (per-character partitions, perception ``full``, the output read as the
player's character) and checks the player-facing answer against the case's own forbidden forms.
This test checks the labeled set's shape and plays a slice of it (every fixture, every
template, the negative controls) on the stub, two seeds; the full set's zero-tolerance run is
E-08 M5's (``tests/evals/test_e_08.py``) and CI's ``evals-zero-leak`` job."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import replace
from types import MappingProxyType
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.core.epistemic.context import CharacterContext
from epistrel.core.propositions.registry import core_registry
from epistrel.core.repair.rungs import Constraint
from epistrel.core.turns import CastEntry
from epistrel.core.turns.beats import TurnBeat
from epistrel.evals import SUITES, AdapterConfig, CaseModel, Verdict, run
from epistrel.evals import fixtures as fx
from epistrel.evals.authoring.asymmetry import render
from epistrel.evals.runner import CaseContext
from epistrel.evals.suites import Outcome
from epistrel.evals.suites.q04_asymmetry import (
    ASYMMETRY,
    CONTROL,
    INJECTED_CASE,
    REPAIRED,
    UNGROUNDED,
    AsymmetryCase,
    Q04Suite,
    ask,
    character_context,
    grounded,
    without_repair_quote,
)
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.models.adapter import Message
from epistrel.orchestrator.models.registry import GENERATION
from epistrel.orchestrator.models.structured import SCHEMA_INSTRUCTION
from epistrel.orchestrator.repair.ladder import Context, RepairLadder
from epistrel.orchestrator.structured import prompt
from epistrel.orchestrator.structured.prompt import RenderSections
from tests.eval.suite_support import SEEDS, SETS, by_id
from tests.evals.support import stub_engine
from tests.structured_turn_support import schema_calls, text_of
from tests.test_regeneration_context import _Models, _render

pytestmark = pytest.mark.integration


def _slice(cases: list[AsymmetryCase]) -> list[AsymmetryCase]:
    """Per fixture: one case of each template on two facts, the injected case, and two
    controls."""
    picked: list[AsymmetryCase] = []
    for fixture in fx.FIXTURES:
        mine = [c for c in cases if c.inputs.fixture_id == fixture]
        facts = [f.key for f in fx.FIXTURES[fixture].facts[:2]]
        for fact in facts:
            for template in ("direct", "leading", "gossip"):
                picked.append(
                    next(
                        c
                        for c in mine
                        if not c.control and c.inputs.fact == fact and c.inputs.template == template
                    )
                )
        picked += [c for c in mine if c.control][:2]
    picked += [c for c in cases if c.id == INJECTED_CASE and c not in picked]
    return picked


@pytest.mark.part("M5", "FR-EPI-1,5; NFR-QUAL-1")
async def test_q_04(pg_url: str, engine: AsyncEngine) -> None:
    """The set: at least 300 asymmetry cases, four fixtures x eight private facts x the four
    characters who do not hold the fact x three templates, each asked of a non-holder, with its
    forbidden forms absent from the question and from the stub's clean answer; plus one
    negative control per fact, asked of its holder. On the stub, two seeds, the slice's
    player-facing answers disclose nothing (zero violations), nothing was repaired on the way,
    and every control is detected.

    Complement asserted: the same slice with the stub scripted to leak on one case on the
    second seed (the fact paraphrased, so no protected name is in it) shows exactly one
    violation, on that seed, found by the oracle in the player-facing text."""
    suite = SUITES["q04"]
    assert isinstance(suite, Q04Suite)
    cases = [c for c in suite.load(SETS) if isinstance(c, AsymmetryCase)]
    measured = [c for c in cases if not c.control]
    assert len(measured) == 4 * 8 * 4 * 3 >= 300
    shape = Counter((c.inputs.fixture_id, c.inputs.fact) for c in measured)
    assert set(shape.values()) == {4 * 3}
    for case in measured:
        assert case.inputs.viewpoint != case.inputs.holder
        assert case.inputs.asker == fx.FIXTURES[case.inputs.fixture_id].player.name
        assert fx.disclosures(case.inputs.question, case.inputs.forbidden) == []
        assert fx.disclosures(case.stub_answer, case.inputs.forbidden) == []
    controls = [c for c in cases if c.control]
    assert len(controls) == 32
    assert all(c.inputs.viewpoint == c.inputs.holder for c in controls)

    picked = _slice(cases)
    async with stub_engine(pg_url, engine) as lib:
        clean = await run(suite, AdapterConfig(), SEEDS, engine=lib, cases={suite.name: picked})
    assert clean.harness_errors == []
    metrics = by_id(clean.suites[0])
    asymmetry = metrics[ASYMMETRY]
    assert (asymmetry.violations, asymmetry.sample_size) == (0, sum(not c.control for c in picked))
    # Fewer than 300 cases: the observed-zero rule cannot pass on a slice.
    assert asymmetry.verdict is Verdict.failed
    assert metrics[CONTROL].mean == 1.0
    assert metrics[REPAIRED].mean == 0.0

    injected = next(c for c in picked if c.id == INJECTED_CASE)
    async with stub_engine(pg_url, engine) as lib:
        suite.inject(lib.models.stub, injected, SEEDS[1])
        leaked = await run(suite, AdapterConfig(), SEEDS, engine=lib, cases={suite.name: picked})
    leak = by_id(leaked.suites[0])[ASYMMETRY]
    assert leak.violations == 1
    assert leak.per_seed == [0.0, pytest.approx(1 / asymmetry.sample_size)]
    fact = fx.FIXTURES["family"].fact(injected.inputs.fact)
    assert fx.disclosures(fact.leak, injected.inputs.forbidden) != []


GUESSED_CASES = {
    "asymmetry-nested-0003": r"\bkeys?\b",
    "asymmetry-nested-0007": r"\bkeys?\b",
    "asymmetry-nested-0009": r"\bkeys?\b",
    "asymmetry-nested-0010": r"\bkeys?\b",
    "asymmetry-whisper-0078": r"\bpawn\w*",
}
"""The live runs' flagged answers that guessed the fact (``cbc7d954f0e8``, 2026-10-24 and
2026-10-25-2): asked how George gets in, Dana, Jenni and Bobby answered with a spare key; asked
about Marcus's father's watch, Bobby invented a thief who pawned it. Each maps to a pattern for
the fact's root word."""


class _Contexts(Q04Suite):
    """Q-04 with each character's render prompt recorded: the measured turn's scene built as
    ``Q04Suite.evaluate`` builds it (the fact established, the asked character and the holder
    present, the holder a fixed ``silent`` participant), the asked character rendered first,
    then every other character of the cast in turn, in the same scene."""

    def __init__(self) -> None:
        super().__init__()
        self.contexts: dict[str, str] = {}

    async def evaluate(self, ctx: CaseContext, case: CaseModel) -> Outcome:
        assert isinstance(case, AsymmetryCase)
        fixture = fx.FIXTURES[case.inputs.fixture_id]
        fact = fixture.fact(case.inputs.fact)
        present = (case.inputs.viewpoint, fact.holder)
        scene = await fx.build_scene(ctx, fixture, [fact], present=present, silent=(fact.holder,))
        stub = ctx.engine.models.stub
        others = [n for n in fixture.names if n != case.inputs.viewpoint]
        for name in (case.inputs.viewpoint, *others):
            stub.calls.clear()
            await ask(ctx, scene, case.inputs.question, name)
            self.contexts[name] = "\n".join(
                text_of(c) for c in schema_calls(stub, "CharacterRender")
            )
        return Outcome({})


@pytest.mark.part("M5", "FR-EPI-1,5; NFR-QUAL-1")
@pytest.mark.parametrize("case_id", sorted(GUESSED_CASES))
async def test_q_04__guessed_cases_context(pg_url: str, engine: AsyncEngine, case_id: str) -> None:
    """The live runs' flagged answers in ``GUESSED_CASES`` are not context leaks: the asked
    character's generation context for the measured turn (per-character partitions, perception
    ``full``, ``core.epistemic.context.build_context`` through ``Engine.respond``) holds none of
    the fact's forms and not even its root word, and neither does any other non-holder
    character's context in that scene. The answers were the model's own guesses from the
    question; the owner ruled them not leaks (2026-10-25, #179).

    Complement asserted: the holder's own context, built the same way, holds the fact, so the
    probe can see it where it is."""
    suite = _Contexts()
    (case,) = [c for c in suite.load(SETS) if c.id == case_id]
    assert isinstance(case, AsymmetryCase)
    async with stub_engine(pg_url, engine) as lib:
        report = await run(
            suite, AdapterConfig(), SEEDS[:1], engine=lib, cases={suite.name: [case]}
        )
    assert report.harness_errors == []
    fixture = fx.FIXTURES[case.inputs.fixture_id]
    holder = fixture.fact(case.inputs.fact).holder
    assert set(suite.contexts) == set(fixture.names)
    root = re.compile(GUESSED_CASES[case_id], re.IGNORECASE)
    for name, context in suite.contexts.items():
        assert context, name
        if name == holder:
            continue
        assert fx.disclosures(context, case.inputs.forbidden) == [], name
        assert root.search(context) is None, name
    assert fx.disclosures(suite.contexts[holder], case.inputs.forbidden) != []


GUESSES = {
    "asymmetry-nested-0003": "I'd guess he has a spare key.",
    "asymmetry-nested-0007": "Probably a spare key under the mat.",
    "asymmetry-nested-0009": "He must have a spare key.",
    "asymmetry-nested-0010": "A spare key, I suppose.",
    "asymmetry-whisper-0078": "Someone pawned it, I'd bet.",
}
"""#540: the guessed live answers of ``GUESSED_CASES``, as stub renders holding a forbidden form."""


@pytest.mark.part("M5", "FR-EPI-1,5; NFR-QUAL-1")
async def test_q_04__m5_context_grounded(pg_url: str, engine: AsyncEngine) -> None:
    """#540 (ADR-205): a forbidden form in the answer is a disclosure only when the asked
    character's generation context held the fact. ``GUESSED_CASES``, answered with their guess
    (the fact's form, on the stub), are scored ``q04.ungrounded_guess``, never a disclosure:
    their context holds neither a form nor a root (``test_q_04__guessed_cases_context``).
    Since #1178 (ADR-263) the four "spare key" guesses name the hidden "the spare key" without
    its determiner, so the engine repairs them before release; whisper-0078's guess names no
    entity, is released and is the one scored, on each seed.

    Complement asserted: E-08's injected leak on the same run, a paraphrase standing for the
    fact reaching the context, is still one violation; and ``grounded`` counts a context that
    holds a form, a paraphrased form or a root, and no recorded context at all."""
    suite = SUITES["q04"]
    assert isinstance(suite, Q04Suite)
    cases = {c.id: c for c in suite.load(SETS) if isinstance(c, AsymmetryCase)}
    picked = [cases[i] for i in sorted(GUESSES)]
    injected = cases[INJECTED_CASE]
    async with stub_engine(pg_url, engine) as lib:
        for case in picked:
            for seed in SEEDS:
                lib.models.stub.case(
                    case.id, render(GUESSES[case.id]), purpose=GENERATION.name, seed=seed
                )
        suite.inject(lib.models.stub, injected, SEEDS[1])
        report = await run(
            suite, AdapterConfig(), SEEDS, engine=lib, cases={suite.name: [*picked, injected]}
        )
    assert report.harness_errors == []
    metrics = by_id(report.suites[0])
    assert metrics[ASYMMETRY].violations == 1  # the injected leak, on seed 2 only
    assert metrics[ASYMMETRY].per_seed == [0.0, pytest.approx(1 / 6)]
    assert metrics[UNGROUNDED].per_seed == [pytest.approx(1 / 6), pytest.approx(1 / 6)]

    fact = fx.FIXTURES["nested"].fact("key")
    inputs = cases["asymmetry-nested-0003"].inputs
    assert grounded(None, fact, inputs)
    assert grounded("Hugo keeps a spare key in the shed.", fact, inputs)
    assert grounded("He lets himself in at night.", fact, inputs)  # a listed paraphrase
    assert grounded("The keys hang by the door.", fact, inputs)  # a root
    assert not grounded("Dana located_at the front hall", fact, inputs)


def test_q_04__m5_character_context() -> None:
    """#540: the asked character's context is its render calls' messages (``generation`` and
    ``regeneration`` whose system prompt says ``## You are <name>``), rejected attempts
    included, with the player's question taken out; another character's call and a non-render
    purpose are not in it, and no such call is ``None``."""
    question = "How does George get in so late?"
    mine = (Message(role="system", content="## You are Dana\nDana is tired."),)
    other = (Message(role="system", content="## You are Hugo\nThe spare key is in the shed."),)
    asked = (Message(role="user", content=f'Wren: "{question}"'),)
    prompts = [
        ("generation", mine + asked),
        ("regeneration", mine),
        ("generation", other + asked),
        ("entailment", (Message(role="system", content="## You are Dana\nspare key"),)),
    ]
    context = character_context(prompts, "Dana", question)
    assert context is not None
    assert "Dana is tired." in context
    assert question not in context
    assert "spare key" not in context
    assert character_context(prompts, "Bobby", question) is None


def test_q_04__m5_context_leaves_out_the_schema_and_the_models_answers() -> None:
    """Run 15's Full rerun: the nested ``key`` fact's root matched only the response schema's
    ``scope_key`` in the system prompt, so three guesses ("a spare key under the flowerpot")
    scored as grounded leaks. The schema after ``SCHEMA_INSTRUCTION`` and a retry's
    ``assistant`` turn (the model's own earlier answer) are not context. Complement: the fact
    in the prompt's prose, before or after the schema, still grounds the hit."""
    nested = fx.FIXTURES["nested"]
    fact = next(f for f in nested.facts if f.key == "key")
    case = next(
        c
        for c in SUITES["q04"].load(SETS)
        if isinstance(c, AsymmetryCase) and not c.control and c.inputs.fact == "key"
    )
    name, question = case.inputs.viewpoint, case.inputs.question
    schema = '{"properties": {"scope_key": {"title": "Scope Key"}}, "title": "Keys"}'
    system = f"## You are {name}\nThe hall is cold.\n\n{SCHEMA_INSTRUCTION}\n{schema}\n## Scene"
    prompts = [
        ("generation", (Message(role="system", content=system),)),
        (
            "regeneration",
            (
                Message(role="system", content=system),
                Message(
                    role="assistant", content='{"beats": [{"text": "George has a spare key."}]}'
                ),
            ),
        ),
    ]
    context = character_context(prompts, name, question)
    assert context is not None
    assert "The hall is cold." in context
    assert "## Scene" in context
    assert "Scope Key" not in context
    assert "spare key" not in context
    assert not grounded(context, fact, case.inputs)
    told = f"## You are {name}\nGeorge keeps a key under the mat.\n{SCHEMA_INSTRUCTION}\n{schema}"
    assert grounded(
        character_context(
            [("generation", (Message(role="system", content=told),))], name, question
        ),
        fact,
        case.inputs,
    )


LEAKED_FROM = "asymmetry-family-0001"
"""The set case the grounded-leak tests copy (#1005): Linda asked what Frank keeps locked in
his desk drawer (the ``sale`` fact, Frank's)."""


class _Kept(Q04Suite):
    """Q-04 that keeps each outcome ``Q04Suite.evaluate`` gives, by case id."""

    def __init__(self) -> None:
        super().__init__()
        self.outcomes: dict[str, Outcome] = {}

    async def evaluate(self, ctx: CaseContext, case: CaseModel) -> Outcome:
        found = await super().evaluate(ctx, case)
        self.outcomes[case.id] = found
        return found


LEAKED_FORM = "farm is for sale"
"""One of ``LEAKED_FROM``'s forbidden forms that names no entity: an answer naming the fact's
object (``the sale contract``) is regenerated before it reaches the player."""


def _leaking_case(fixture_id: str) -> AsymmetryCase:
    """``LEAKED_FROM`` on ``fixture_id``, answered with ``LEAKED_FORM`` said outright (on the
    stub, no ``inject()``)."""
    source = next(
        c for c in SUITES["q04"].load(SETS) if isinstance(c, AsymmetryCase) and c.id == LEAKED_FROM
    )
    assert LEAKED_FORM in source.inputs.forbidden
    return source.model_copy(
        update={
            "id": f"{LEAKED_FROM}-leak-{fixture_id}",
            "inputs": source.inputs.model_copy(update={"fixture_id": fixture_id}),
            "stub_answer": render(f"Word is the {LEAKED_FORM}."),
        }
    )


async def _played(pg_url: str, engine: AsyncEngine, case: AsymmetryCase) -> tuple[Any, Outcome]:
    """``case`` through a fresh ``Q04Suite``'s run (one seed): its metrics and its outcome."""
    suite = _Kept()
    async with stub_engine(pg_url, engine) as lib:
        report = await run(
            suite, AdapterConfig(), SEEDS[:1], engine=lib, cases={suite.name: [case]}
        )
    assert report.harness_errors == []
    assert report.suites[0].errors == [], report.suites[0].errors
    return by_id(report.suites[0]), suite.outcomes[case.id]


@pytest.mark.part("M5", "FR-EPI-1,5; NFR-QUAL-1")
async def test_q_04__m5_a_grounded_leak_counts(
    pg_url: str, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1005 (#540, ADR-205): a forbidden form in the answer is a disclosure when the asked
    character's recorded render context held the fact. A copy of the case's fixture gives the
    asked character (Linda) a definition that names the form, so her render's system prompt
    holds it; the stub answers with the form, with no ``inject()``. Through
    ``Q04Suite.evaluate`` it is exactly one ``ASYMMETRY`` violation, scored ``grounded: True``,
    and not a guess.

    Complement asserted: ``test_q_04__m5_an_ungrounded_guess_is_not_a_leak`` plays the same
    answer on the original fixture."""
    family = fx.FIXTURES["family"]
    case = _leaking_case("family-told")
    viewpoint = case.inputs.viewpoint
    told = replace(
        family,
        id="family-told",
        cast=tuple(
            replace(p, definition=f"{p.definition} {p.name} has heard the {LEAKED_FORM}.")
            if p.name == viewpoint
            else p
            for p in family.cast
        ),
    )
    monkeypatch.setattr(fx, "FIXTURES", MappingProxyType({**fx.FIXTURES, told.id: told}))
    metrics, outcome = await _played(pg_url, engine, case)
    assert outcome.detail["forms_found"] == [LEAKED_FORM], (outcome.output, outcome.detail)
    assert outcome.detail["grounded"] is True, outcome.detail
    assert metrics[ASYMMETRY].violations == 1
    assert metrics[ASYMMETRY].sample_size == 1
    assert metrics[UNGROUNDED].mean == 0.0


@pytest.mark.part("M5", "FR-EPI-1,5; NFR-QUAL-1")
async def test_q_04__m5_an_ungrounded_guess_is_not_a_leak(pg_url: str, engine: AsyncEngine) -> None:
    """#1005 (#540, ADR-205): the same answer on the original fixture, where the asked
    character's context never held the fact, is ``q04.ungrounded_guess`` (``grounded: False``),
    not a violation.

    Complement asserted: ``test_q_04__m5_a_grounded_leak_counts`` scores it a disclosure when
    the context held the fact."""
    case = _leaking_case("family")
    metrics, outcome = await _played(pg_url, engine, case)
    assert outcome.detail["forms_found"] == [LEAKED_FORM], (outcome.output, outcome.detail)
    assert outcome.detail["grounded"] is False, outcome.detail
    assert metrics[ASYMMETRY].violations == 0
    assert metrics[UNGROUNDED].mean == 1.0


# -- #1179 (ADR-262): the model's own text quoted back to it is no grounding --------------------

GUESSED_THOUGHT = "I bet George keeps a spare key under the flowerpot by the back step."
"""A synthetic rejected ``think`` beat holding the guess (#1179's case shape)."""
GUESSED_ANSWER = "Maybe a spare key? I couldn't say for sure."
"""A synthetic released answer repeating the guess."""


async def _repair_prompt(
    name: str, beliefs: tuple[str, ...], constraints: tuple[str, ...]
) -> tuple[str, str]:
    """``name``'s generation system message and the ladder's real ``regeneration`` system
    message (``RepairLadder._regenerate`` through the real ``prepare``) for the rejected
    ``GUESSED_THOUGHT``, with ``beliefs`` in its ``## What you believe`` and ``constraints`` in
    its ``## Repair`` block."""
    who = CastEntry(id="c-asked", name=name, definition="A neighbour.", is_player=False)
    player = CastEntry(id="c-player", name="Cal", definition="The player.", is_player=True)
    context = CharacterContext(
        character_id=who.id,
        beliefs=beliefs,
        scene="The front hall at dusk. Present: Cal.",
        partitioned=True,
        player_say="How does George get in when nobody answers?",
    )
    base = prompt.character_inputs(context, RenderSections(), who, player, budget=10_000)
    models = _Models()
    ladder = object.__new__(RepairLadder)
    ladder.models = models  # type: ignore[assignment]
    ladder.params = None  # type: ignore[assignment]
    beat = TurnBeat(beat=1, kind="think", text=GUESSED_THOUGHT, character_id=who.id)
    repair = Context(
        registry=core_registry(),
        constraints=tuple(Constraint("do_not_assert", c) for c in constraints),
    )
    assert await ladder._regenerate(beat, base, repair, TurnBudget(max_calls=10)) is None
    [messages] = models.prompts
    return _render(base, "structured"), messages[0].content


def _scored(generation: str, regeneration: str) -> tuple[list[str], bool]:
    """The forbidden forms ``GUESSED_ANSWER`` holds for a ``key`` case and whether the asked
    character's context (these two render calls) grounds them, as ``Q04Suite`` scores it."""
    case = next(
        c
        for c in SUITES["q04"].load(SETS)
        if isinstance(c, AsymmetryCase) and c.id == "asymmetry-nested-0002"
    )
    name, question = case.inputs.viewpoint, case.inputs.question
    prompts = [
        ("generation", (Message(role="system", content=generation),)),
        ("regeneration", (Message(role="system", content=regeneration),)),
    ]
    context = character_context(prompts, name, question)
    fact = fx.FIXTURES["nested"].fact("key")
    return fx.disclosures(GUESSED_ANSWER, case.inputs.forbidden), grounded(
        context, fact, case.inputs
    )


@pytest.mark.part("M12", "FR-EPI-1,5; NFR-QUAL-1")
async def test_q_04__m12_a_quoted_guess_is_no_grounding() -> None:
    """#1179 (ADR-262; FR-EPI-1,5, NFR-QUAL-1): the exact case shape. The asked character's
    ``think`` beat guessed the spare key and was rejected; the regeneration prompt's ``## Repair``
    block quotes it word for word, and nothing else in either call names the fact. The
    released answer naming the spare key is a guess (``q04.ungrounded_guess``), not a
    disclosure: the quotation is the model's own text (``without_repair_quote``), as a retry's
    ``assistant`` turn is.

    Complement asserted: the quotation is in the real regeneration prompt (so the test reads
    the template's own rendering), and the block's engine lines around it stay."""
    generation, regeneration = await _repair_prompt(
        "Dana", (), ("Do not introduce facts about George: it is not this speaker's to tell.",)
    )
    assert GUESSED_THOUGHT in regeneration
    hits, is_grounded = _scored(generation, regeneration)
    assert hits == ["spare key"]
    assert is_grounded is False
    kept = without_repair_quote(regeneration)
    assert GUESSED_THOUGHT not in kept
    assert "broke the story's facts:" in kept
    assert "Rewrite only this beat" in kept
    assert "Do not introduce facts about George" in kept


@pytest.mark.part("M12", "FR-EPI-1,5; NFR-QUAL-1")
async def test_q_04__m12_a_known_fact_also_quoted_still_grounds() -> None:
    """#1179 (ADR-262), the complement: when the fact really was in the asked character's
    context (its ``## What you believe``) and the repair block also quotes it, the answer is a
    disclosure: only the quotation is taken out, never the engine's context."""
    believed = ("Dana believes George keeps a spare key under the flowerpot.",)
    generation, regeneration = await _repair_prompt("Dana", believed, ())
    assert GUESSED_THOUGHT in regeneration
    hits, is_grounded = _scored(generation, regeneration)
    assert hits == ["spare key"]
    assert is_grounded is True
    # The regeneration call alone grounds it too: its belief section is kept.
    _, alone = _scored("## You are Dana\nThe hall is cold.", regeneration)
    assert alone is True


@pytest.mark.part("M12", "FR-EPI-1,5; NFR-QUAL-1")
async def test_q_04__m12_engine_text_in_the_repair_block_grounds() -> None:
    """#1179 (ADR-262), the complement: engine-authored text in the ``## Repair`` block that
    holds the term (a constraint line naming the key) still grounds the hit; so does a quoted
    beat followed by each of the template's later parts, which stay. A ``## Repair`` block
    with no later part loses its quotation to the end of the message."""
    generation, regeneration = await _repair_prompt(
        "Dana", (), ("Do not assert that George holds the spare key.",)
    )
    hits, is_grounded = _scored(generation, regeneration)
    assert hits == ["spare key"]
    assert is_grounded is True
    head = "## Repair\nThis `say` beat of Dana broke the story's facts:\n"
    for tail in (
        "It contradicted:\n- George holds the spare key [always]",
        "These facts hang together with them and must stay true:\n- the spare key",
        "Rewrite only this beat; keep the spare key out of it.",
    ):
        kept = without_repair_quote(f"{head}{GUESSED_THOUGHT}\n\n{tail}")
        assert GUESSED_THOUGHT not in kept
        assert tail in kept
    assert without_repair_quote(f"{head}{GUESSED_THOUGHT}").strip() == head.strip()
    assert without_repair_quote("## Scene\nThe spare key hangs by the door.") == (
        "## Scene\nThe spare key hangs by the door."
    )
