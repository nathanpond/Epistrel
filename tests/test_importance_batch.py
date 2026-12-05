"""#1118: ``importance_scoring`` scores a run's memories in one call.

``jobs.handlers.importance.score`` sends up to 20 memories labeled ``m1``... and reads back
``{scores: [{id, importance}]}``: a label the request did not carry, or one answered twice, is
ignored; a memory left out, or every memory of an ``Uncertain`` answer, stays unscored. The
schema has no union-typed parameter, so it keeps a strict wire form on api.anthropic.com
(ADR-213). The job's run over the database is in ``tests/integration/test_importance_batch.py``.
"""

from __future__ import annotations

import json

import pytest

from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.jobs.handlers import importance
from epistrel.orchestrator.models.access import ModelAccessLayer
from epistrel.orchestrator.models.provider_schema import (
    json_schema_mode,
    strict_wire_schema,
    union_parameters,
)
from epistrel.orchestrator.models.registry import (
    IMPORTANCE_BATCH_MAX,
    IMPORTANCE_SCORING,
    ImportanceScores,
    ImportanceScoringInputs,
)
from epistrel.orchestrator.models.stub import GARBAGE, digest_score
from tests.auth_support import auth_settings
from tests.conftest import DUMMY_DSN

PURPOSE = IMPORTANCE_SCORING.name
ANTHROPIC = "https://api.anthropic.com/v1"


def _models() -> ModelAccessLayer:
    return ModelAccessLayer(auth_settings(DUMMY_DSN, model_adapter="stub"))


def _memories(n: int) -> list[tuple[str, str]]:
    return [(f"Memory number {i} of the run.", "episodic") for i in range(n)]


def _answer(*entries: tuple[str, float]) -> str:
    return json.dumps({"scores": [{"id": i, "importance": v} for i, v in entries]})


def _budget() -> TurnBudget:
    return TurnBudget(max_calls=importance.MAX_ATTEMPTS)


async def test_twenty_memories__one_call_twenty_scores() -> None:
    """A full run's 20 memories go in one call, each labeled ``m1``..``m20`` (never a memory's
    own id), and every one comes back scored: the stub scores each by its own line."""
    mal = _models()
    memories = _memories(importance.MAX_PER_RUN)
    found = await importance.score(mal, memories, budget=_budget())
    assert found.called
    assert len(mal.stub.calls) == 1
    (call,) = mal.stub.calls
    assert call.response_schema == "ImportanceScores"
    user = call.messages[-1].content
    assert [f"[{importance.label(i)}]" in user for i in range(20)] == [True] * 20
    assert found.scores == tuple(digest_score(f"{k} memory: {t}") for t, k in memories)
    assert found.ignored == 0
    assert not found.uncertain


async def test_a_partial_answer__scores_only_the_returned_ids() -> None:
    """Ids the answer leaves out stay unscored (``None``) for a later run."""
    mal = _models()
    mal.stub.script(PURPOSE, [_answer(("m1", 0.9), ("m3", 0.1))])
    found = await importance.score(mal, _memories(4), budget=_budget())
    assert found.scores == (0.9, None, 0.1, None)
    assert found.ignored == 0


async def test_invented_and_repeated_ids__are_ignored() -> None:
    """An id the request did not carry is ignored, and so is every entry of an id answered
    twice (which of them is meant is unknowable). Complement: the other ids still count."""
    mal = _models()
    mal.stub.script(
        PURPOSE,
        [
            _answer(
                ("m1", 0.8),
                ("m2", 0.2),
                ("m2", 0.9),
                ("m9", 0.7),
                ("memory-1", 0.6),
                ("m3", 0.4),
            )
        ],
    )
    found = await importance.score(mal, _memories(3), budget=_budget())
    assert found.scores == (0.8, None, 0.4)
    assert found.ignored == 4


async def test_an_uncertain_answer__leaves_every_memory_unscored() -> None:
    """Garbage on every attempt makes the call ``Uncertain``: nothing is scored; the run's
    budget lets the structured retries run (more than one attempt was made)."""
    mal = _models()
    mal.stub.script(PURPOSE, [GARBAGE] * importance.MAX_ATTEMPTS)
    budget = _budget()
    found = await importance.score(mal, _memories(3), budget=budget)
    assert found.uncertain
    assert found.scores == (None, None, None)
    assert budget.used > 1


async def test_a_score_out_of_range__is_retried_not_taken() -> None:
    """The answer is validated as a whole: an entry over 1.0 fails it, and the retry's answer
    is the one taken."""
    mal = _models()
    mal.stub.script(PURPOSE, [_answer(("m1", 1.5)), _answer(("m1", 0.5))])
    found = await importance.score(mal, _memories(1), budget=_budget())
    assert found.scores == (0.5,)
    assert len(mal.stub.calls) == 2


async def test_blank_texts__score_zero_and_are_not_sent() -> None:
    """FR-MODEL-5's deterministic step: a blank memory scores 0 without being sent, and a
    batch of only blank memories makes no call. Complement: the others are sent, by their
    own position's label."""
    mal = _models()
    found = await importance.score(mal, [("  ", "semantic"), ("", "semantic")], budget=_budget())
    assert found == importance.Scored((0.0, 0.0), called=False)
    assert mal.stub.calls == []

    mal.stub.script(PURPOSE, [_answer(("m2", 0.7))])
    found = await importance.score(
        mal, [(" ", "semantic"), ("Ann left.", "semantic")], budget=_budget()
    )
    assert found.scores == (0.0, 0.7)
    (call,) = mal.stub.calls
    assert "[m1]" not in call.messages[-1].content
    assert "[m2] semantic memory: Ann left." in call.messages[-1].content


async def test_more_than_a_batch__is_refused() -> None:
    with pytest.raises(ValueError, match="at most 20"):
        await importance.score(_models(), _memories(21), budget=_budget())
    with pytest.raises(ValueError, match="at most 20 items"):
        ImportanceScoringInputs.model_validate(
            {"memories": [{"id": f"m{i}", "text": "x"} for i in range(IMPORTANCE_BATCH_MAX + 1)]}
        )


def test_the_schema_goes_strict_on_anthropic() -> None:
    """ADR-213: the batched answer has no union-typed parameter (the limit is 16), so it has a
    strict wire form and api.anthropic.com gets it as ``json_schema``."""
    wire = strict_wire_schema(ImportanceScores.model_json_schema())
    assert wire is not None
    assert union_parameters(wire) == 0
    assert json_schema_mode(ANTHROPIC, ImportanceScores)
    assert IMPORTANCE_SCORING.response_schema is ImportanceScores
