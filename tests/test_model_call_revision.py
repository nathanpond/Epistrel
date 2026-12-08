"""``MODEL_CALL_REVISION`` moves with every change to what a model call sends (#818, owner's
R1 (a); ADR-200; NFR-QUAL-11, FR-PROF-16).

The guarded set is ``tests.model_call_support``'s: the Python-held prompt strings and
request-shaping constants of every model-calling module, the purposes' schemas and the
structured-mode choice. The snapshot pins each entry's hash **and** the revision, so a change
to one fails until both move: bump ``MODEL_CALL_REVISION`` in
``core/profiles/fingerprint.py``, then ``uv run python -m tests.model_call_support --write``.

No test here carries a part marker: C-18's M11 part (``tests/integration/test_c_18_m11.py``)
runs the same check, and a part lives in one file.

#1003 widened the set to every ``*_params`` helper that computes a model call's params (listed,
with what is excluded and the inline call sites it cannot see, in ``tests.model_call_support``'s
docstring), so a token-ceiling formula edit fails here too. #1145 added module-level
``ModelParams`` constants (hashed as the fields they set: a computed ceiling's edit fails) and
#1122's steer fitting (``directives.fit_steers``, ``cut_at_word``).

Not covered: behaviour reached only through data (a model-config row, a stored policy, a
story's settings), which the deployment owns or the fingerprint already carries.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from epistrel.core.profiles.fingerprint import MODEL_CALL_REVISION, RuntimeFacts, fingerprint
from epistrel.core.seeds.profiles import FULL_PRESET_ID
from epistrel.evals.presets import PRESETS
from epistrel.orchestrator import directives
from epistrel.orchestrator.compose import compose
from epistrel.orchestrator.compose.compose import MIN_POLISH_TOKENS, POLISH_CHARS_PER_TOKEN
from epistrel.orchestrator.jobs.handlers import importance
from epistrel.orchestrator.models.adapter import ModelParams
from epistrel.orchestrator.structured import pipeline, prompt
from tests import model_call_support as support


def test_the_guarded_set_matches_the_snapshot_at_the_current_revision() -> None:
    support.check_snapshot()


def test_the_revision_is_a_fingerprint_input() -> None:
    chosen = PRESETS["full"]
    assert chosen.profile_id == FULL_PRESET_ID
    facts = RuntimeFacts(models={}, templates={})
    bumped = RuntimeFacts(models={}, templates={}, model_call_revision=MODEL_CALL_REVISION + 1)
    settings = chosen.effective()
    base = fingerprint(profile_id=chosen.profile_id, version=1, settings=settings, facts=facts)
    moved = fingerprint(profile_id=chosen.profile_id, version=1, settings=settings, facts=bumped)
    assert base != moved
    assert facts.model_call_revision == MODEL_CALL_REVISION


def test_the_writer_refuses_a_changed_set_without_a_bump(tmp_path: Path) -> None:
    path = tmp_path / "snapshot.json"
    support.write_snapshot(path)
    document = support.read_snapshot(path)
    document["entries"]["const:example.NAME"] = "0" * 64
    path.write_text(json.dumps(document), "utf-8")
    with pytest.raises(SystemExit, match="bump it first"):
        support.write_snapshot(path)


def test_a_new_model_caller_joins_the_guarded_set() -> None:
    modules = support.guarded_modules()
    assert "epistrel.orchestrator.structured.render" in modules
    assert "epistrel.orchestrator.models.stub" not in modules
    assert set(support.EXTRA_MODULES) <= set(modules)


def _polish_without_length_factor(base: ModelParams, draft: str) -> ModelParams:
    """``polish_params`` with ``LENGTH_FACTOR`` dropped from its formula (#1003's mutant)."""
    answer = len(json.dumps({"text": draft}, ensure_ascii=False))
    return ModelParams(
        temperature=base.temperature,
        top_p=base.top_p,
        max_tokens=max(MIN_POLISH_TOKENS, math.ceil(answer / POLISH_CHARS_PER_TOKEN)),
    )


def test_a_param_formula_change_fails_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1003: the guard hashes ``polish_params``' source, so a formula edit with no constant
    changed (``LENGTH_FACTOR`` dropped) fails it until the revision moves."""
    dotted = "epistrel.orchestrator.compose.compose.polish_params"
    assert dotted in support.SOURCES
    assert {
        "epistrel.orchestrator.lite.prompt.model_params",
        "epistrel.orchestrator.structured.render.render_params",
    } <= set(support.SOURCES)
    monkeypatch.setattr(compose, "polish_params", _polish_without_length_factor)
    with pytest.raises(AssertionError, match="bump MODEL_CALL_REVISION") as caught:
        support.check_snapshot()
    assert f"source:{dotted}" in str(caught.value)


def test_the_writer_takes_added_entries_without_a_bump(tmp_path: Path) -> None:
    """#1003: entries only added (the guard widened) are written at the current revision; a
    changed or removed one is still refused (``test_the_writer_refuses_a_changed_set_...``)."""
    path = tmp_path / "snapshot.json"
    support.write_snapshot(path)
    document = support.read_snapshot(path)
    dropped = "source:epistrel.orchestrator.compose.compose.polish_params"
    del document["entries"][dropped]
    path.write_text(json.dumps(document), "utf-8")
    assert dropped in support.write_snapshot(path)
    assert support.read_snapshot(path)["revision"] == MODEL_CALL_REVISION
    document = support.read_snapshot(path)
    document["entries"]["const:example.NAME"] = "0" * 64
    path.write_text(json.dumps(document), "utf-8")
    with pytest.raises(SystemExit, match="bump it first"):
        support.write_snapshot(path)


MODEL_FACING = (
    "const:epistrel.orchestrator.images.targets.subject.SCENE",
    "const:epistrel.orchestrator.structured.effects.CONFIRMED_LINE",
    "const:epistrel.orchestrator.structured.effects.REFUSED_LINE",
    "const:epistrel.orchestrator.structured.effects.PENDING_TURNS",
    "const:epistrel.core.genesis.render.PREVAIL",
    "const:epistrel.core.genesis.render.DIRECTOR_STANDING",
    "const:epistrel.core.states.effects.EXTERNAL_VALUE",
)
"""#1071: text constants a model call sends that sat outside the guard."""
ASSEMBLY = (
    "epistrel.orchestrator.directives.steering_line",
    "epistrel.orchestrator.structured.pipeline._steering",
    "epistrel.orchestrator.structured.render.RenderedBeats._structure",
    "epistrel.orchestrator.structured.render.beat_errors",
    "epistrel.orchestrator.structured.pipeline._fixed_steering",
    "epistrel.orchestrator.commit.directed.decision",
    "epistrel.orchestrator.structured.prompt.working_line",
    "epistrel.orchestrator.structured.render.length_line",
    "epistrel.orchestrator.structured.render.cast_remedy",
    "epistrel.orchestrator.structured.render._steps_structure",
    "epistrel.orchestrator.structured.render.AgeMatch.correction",
    "epistrel.orchestrator.structured.stopping.stop_line",
    "epistrel.orchestrator.structured.stopping.due_lines",
    "epistrel.orchestrator.structured.staged.lines",
)
"""#1064 item 2: the functions that join steering text, the beat validators whose correction a
retry sends, and (round 19's sweep) the other functions that build prompt lines from
literals."""


def test_model_facing_constants_are_guarded() -> None:
    """#1071: each constant is in the guarded set and pinned by the snapshot, so a wording
    change (``SCENE`` back to "single-subject portrait…") fails the guard until the revision
    moves. ``FORK_CLOSURE`` is a beat's text, not prompt text, and stays out."""
    current = support.entries()
    pinned = support.read_snapshot()["entries"]
    for key in MODEL_FACING:
        assert key in current, key
        assert pinned[key] == current[key], key
    assert not any(k.endswith(".FORK_CLOSURE") for k in current)


def test_a_changed_scene_hash_fails_the_guard(tmp_path: Path) -> None:
    """#1071: a snapshot whose ``SCENE`` hash differs from the source's is refused, naming it."""
    path = tmp_path / "snapshot.json"
    support.write_snapshot(path)
    document = support.read_snapshot(path)
    key = MODEL_FACING[0]
    document["entries"][key] = "0" * 64
    path.write_text(json.dumps(document), "utf-8")
    with pytest.raises(AssertionError, match="bump MODEL_CALL_REVISION") as caught:
        support.check_snapshot(path)
    assert key in str(caught.value)


def _steering_line_swapped(steers: Sequence[tuple[str, str]], *, narrator: bool = False) -> str:
    """``directives.steering_line`` with the narrator's order swapped (#1064's mutant)."""
    if not steers:
        return ""
    line = "Author direction for this reply: " + " ".join(text for _, text in steers)
    return f"{directives.NARRATOR_STEERING} {line}" if narrator else line


def test_a_prompt_assembly_change_fails_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1064 item 2: the guard hashes the assembly functions' source, so reordering what the
    narrator is sent, with no constant changed, fails it. Each resolves, a class attribute
    included."""
    assert set(ASSEMBLY) <= set(support.SOURCES)
    current = support.entries()
    for dotted in ASSEMBLY:
        assert f"source:{dotted}" in current, dotted
    monkeypatch.setattr(directives, "steering_line", _steering_line_swapped)
    with pytest.raises(AssertionError, match="bump MODEL_CALL_REVISION") as caught:
        support.check_snapshot()
    assert f"source:{ASSEMBLY[0]}" in str(caught.value)


def _fixed_steering_swapped(read: Any, *, establish_time: bool = False) -> tuple[str, str, str]:
    """``pipeline._fixed_steering`` with the time steering put in the knowledge steer's place."""
    return (
        prompt.RESOLUTION_STEERING if read.deferred else "",
        prompt.TIME_STEERING if establish_time else "",
        prompt.KNOWLEDGE_STEERING if read.flagged else "",
    )


def test_a_time_steering_change_fails_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1064 item 2 (round 19's sweep): reordering the narrator's time steering, with no
    constant changed, fails the guard and names the function (since #1122,
    ``_fixed_steering`` holds it)."""
    monkeypatch.setattr(pipeline, "_fixed_steering", _fixed_steering_swapped)
    with pytest.raises(AssertionError, match="bump MODEL_CALL_REVISION") as caught:
        support.check_snapshot()
    assert "source:epistrel.orchestrator.structured.pipeline._fixed_steering" in str(caught.value)


IMPORTANCE_PARAMS = "const:epistrel.orchestrator.jobs.handlers.importance.BUILT_IN_PARAMS"


def test_every_module_level_model_params_is_guarded() -> None:
    """#1145: each module-level ``ModelParams`` in a guarded module is hashed as the fields it
    sets, the batched importance call's computed ceiling and the verifier's among them; none is
    left out (``unguarded_params``)."""
    current = support.entries()
    pinned = support.read_snapshot()["entries"]
    for key in (
        IMPORTANCE_PARAMS,
        "const:epistrel.orchestrator.verify.verifier.BUILT_IN_PARAMS",
        "const:epistrel.orchestrator.jobs.handlers.consolidation.BUILT_IN_PARAMS",
    ):
        assert key in current, key
        assert pinned[key] == current[key], key
    assert support.unguarded_params() == []


def test_a_params_constant_change_fails_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1145 (M1): the batched importance call's ceiling raised by ten tokens (``60 + 25 *
    MAX_PER_RUN``), with no source line of a guarded function changed, fails the guard and
    names the constant."""
    raised = 60 + 25 * importance.MAX_PER_RUN
    assert importance.BUILT_IN_PARAMS.max_tokens == raised - 10
    monkeypatch.setattr(
        importance, "BUILT_IN_PARAMS", ModelParams(temperature=0.0, max_tokens=raised)
    )
    with pytest.raises(AssertionError, match="bump MODEL_CALL_REVISION") as caught:
        support.check_snapshot()
    assert IMPORTANCE_PARAMS in str(caught.value)


def _fit_steers_dropping_cuts(
    steers: Sequence[tuple[str, str]], room: int
) -> tuple[list[tuple[str, str]], bool]:
    """``directives.fit_steers`` without its cut steer (#1145's M2: the steer that does not fit
    is dropped, never cut)."""
    kept: list[tuple[str, str]] = []
    used = 0
    for steer_id, text in steers:
        gap = 1 if kept else 0
        if used + gap + len(text) <= room:
            kept.append((steer_id, text))
            used += gap + len(text)
            continue
        return kept, True
    return kept, False


def _cut_mid_word(text: str, room: int) -> str:
    """``directives.cut_at_word`` cutting mid-word (#1145's M3)."""
    return text[:room]


@pytest.mark.parametrize(
    ("name", "mutant"),
    [("fit_steers", _fit_steers_dropping_cuts), ("cut_at_word", _cut_mid_word)],
)
def test_a_steer_fitting_change_fails_the_guard(
    monkeypatch: pytest.MonkeyPatch, name: str, mutant: Any
) -> None:
    """#1145 (M2, M3): #1122's steer fitting decides which queued steers reach the narrator's
    prompt and where a cut one ends; a change to either fails the guard and names it."""
    dotted = f"epistrel.orchestrator.directives.{name}"
    assert dotted in support.SOURCES
    monkeypatch.setattr(directives, name, mutant)
    with pytest.raises(AssertionError, match="bump MODEL_CALL_REVISION") as caught:
        support.check_snapshot()
    assert f"source:{dotted}" in str(caught.value)
