"""The guarded set behind ``MODEL_CALL_REVISION`` (#818, owner's R1 (a); ADR-200).

A certification covers what a model call sends. Templates and quality-relevant settings are in
the fingerprint already. This module hashes the rest, the Python-held parts:

- **Constants** (``const:<module>.<NAME>``): every module-level upper-case name assigned in a
  guarded module whose value is plain data (strings, numbers, booleans, ``None``, and
  tuples, lists, sets and mappings of them; #1145: a ``ModelParams``, as the fields it sets).
  The guarded modules are every module under
  ``epistrel.orchestrator`` that imports the Model Access Layer (``MODEL_ACCESS``), found from
  the source so a new caller joins by itself, plus ``EXTRA_MODULES`` (modules that hold prompt
  text or request shape without importing it: #1069 added ``structured.prompt``'s steering;
  #1071 added ``structured.effects``' outcome lines, ``images.targets.subject``' ``SCENE`` and
  ``core.genesis.render``'s Lite headings and ``PREVAIL``). ``core.turns.staged.FORK_CLOSURE``
  is not guarded: it is a beat's text, written to the story, not an instruction to a model.
  Nor are ``core.verify.permission``'s ``OBSERVABLE_ACTION_VERBS`` and ``GREETING_VERBS``
  (#1082 item 3, #1218 item 5): the verifier reads them, and no call sends them.
  Input-truncation caps count. A literal is hashed as written; a computed value at run time,
  except a computed ``dict``, ``list`` or ``set``, which may be a registry other imports fill.
- **Named constants elsewhere** (``EXTRA_NAMES``): core's token ceilings that a call sends,
  and core's effect-syntax clock line (#939) and external-value line (#1071).
- **Schemas** (``schema:<purpose>``): each delivered purpose's input and response JSON Schema,
  its history field and its variant names. The response schema is sent on the wire, and the
  input schema shapes what the template renders.
- **Functions** (``source:<module>.<name>``): ``inspect.getsource`` of the structured-mode
  choice, the request body builders and every ``*_params`` helper that computes a model call's
  ``ModelParams`` (``SOURCES``; #1003): ``compose.compose.polish_params`` (the polish's token
  ceiling), ``lite.prompt.model_params`` (Lite generation's) and
  ``structured.render.render_params`` (a beat render's). A formula edit in one of them, such
  as dropping ``LENGTH_FACTOR`` from ``polish_params``, changes its hash. #1064 added the
  prompt-assembly functions that join steering text (``directives.steering_line``,
  ``structured.pipeline._steering``) and the beat validator whose correction text a retry
  sends (``structured.render.RenderedBeats._structure``; #1172 moved its per-beat rules,
  unchanged, to ``structured.render.beat_errors``, guarded with it). #1082 added the repair ladder's
  constraint builder (``repair.ladder.RepairLadder._constraint``), whose f-strings are the
  constraint lines a ``regeneration`` call sends. #1064 (round 19) added the rest found by a
  sweep for functions under ``epistrel.orchestrator`` that build prompt text from literals:
  the steering line's fixed parts, the narrator's time steering among them
  (``structured.pipeline._fixed_steering``; #1122 adds ``_fitted_steers``, the steers that
  fit), the "Author decision" line (``commit.directed.decision``), working-memory lines
  (``structured.prompt.working_line``), the length target (``structured.render.length_line``),
  the render validators' corrections a retry sends (``structured.render.cast_remedy``,
  ``_steps_structure`` and ``AgeMatch.correction``), the time-stop and due-event lines
  (``structured.stopping.stop_line``, ``due_lines``) and the outcome step's constraints
  (``structured.staged.lines``). #1145 added the steer fitting #1122 built: which queued steers
  reach the narrator (``directives.fit_steers``) and where a cut one ends
  (``directives.cut_at_word``). #1171 added the streamed request's body
  (``openai_compatible.streamed_body``: ``stream`` and ``stream_options`` over
  ``request_body``'s), with no bump: nothing streamed before it. #1234 added, with no bump,
  how every call's params are merged (``adapter.ModelParams.merged``; the per-purpose
  inheritance ``config.resolve`` and a profile's route over it, ``config.routed``), each
  message's wire form (``adapter.Message.wire``) and the fallback-mode schema instruction
  (``structured.with_schema``). ``ModelParams.wire`` is left out: no request reads it (only
  ``GET /admin/model-config`` and the config rows' validation do). Not covered: the "Author
  direction" steer f-string inline in
  ``commit.directed.prepare`` (a database-reading coroutine whose hash would move on every
  unrelated edit), beat text the engine writes rather than sends (``structured.staged``'s
  ``deterministic_texts``, ``structured.simultaneous.attempt_text``), and error messages.

  Found by grepping ``def .*_params`` under ``src/epistrel``. Excluded, because they make no
  model call's params: ``models.config._params``, ``_image_params``, ``_wire_params`` and
  ``check_port_params`` (they parse and validate the deployment's model-config rows, which are
  data); ``models.capability.check_prompt_params`` (a capability probe, not a story call);
  ``images.jobs``' ``params`` property and ``images.targets.subject.job_params`` (an image
  job's stored request, not ``ModelParams``);
  and ``core.retrieval``'s ``position_params`` and ``scope_params`` (SQL bind parameters).

  #1145: a module-level ``ModelParams`` constant in a guarded module is hashed as the fields
  it sets (its run-time value), so a computed ceiling such as ``jobs.handlers.importance``'s
  ``BUILT_IN_PARAMS`` (``max_tokens=50 + 25 * MAX_PER_RUN``) or ``verify.verifier``'s
  (``max_tokens=100``) is guarded; ``unguarded_params`` names any module-level ``ModelParams``
  in a guarded module that no entry hashes (a lower-case name), and a test keeps it empty.

  Not covered: params written inline at a call site rather than in a named function or a
  module-level constant. The inline sites found at #1003: ``directives``,
  ``rewrite.lite``, ``rewrite.apply``, ``rewrite.parse``, ``embeddings.service``,
  ``verify.extraction`` and ``verify.verifier`` (``BUILT_IN_PARAMS``),
  ``images.prompt_builder``, ``models.structured`` (the temperature-0 merge),
  ``structured.render``, ``structured.multi``, ``structured.simultaneous`` and
  ``structured.pipeline``. The probes in ``models.capability`` and ``models.openai_compatible``
  are excluded on purpose.

  #1213 item 1 (#1201): not covered either, the arguments an inline call site passes to a
  guarded function. A function's source is hashed, not its callers: ``structured.render``'s
  ``opener_for`` (the opener steer's gate) is guarded, but which ``first`` the pipeline passes
  it is decided inline in ``structured.pipeline``'s ``character_prompt``
  (``opener_for(first, early)``), so ``opener_for(True, early)`` (the opener on every primary
  under ``lead``/``stream``) passes this guard; ``tests/integration/test_m12_1167_opener.py``
  catches it. The same holds for every other call of a guarded function from unhashed code.

It does not cover behaviour reached only through data, such as a model-config row, a stored
guardrail policy or a story's settings; those are the deployment's, or in the fingerprint
already. It over-covers rather than under-covers: a constant in a guarded module that no call
sends still needs a bump when it changes.

``uv run python -m tests.model_call_support --write`` rewrites the snapshot. It refuses a
changed set unless ``MODEL_CALL_REVISION`` is already above the snapshot's revision. Entries that
are only added, with none changed or removed, are written at the current revision without a
bump (#1003): widening the guard changes no call. A new constant or function that does change
a call still needs the bump, which is the author's call; the writer names what it added.
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import inspect
import json
import sys
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any

from epistrel.core.profiles.fingerprint import MODEL_CALL_REVISION, canonical_json
from epistrel.orchestrator.models.adapter import ModelParams
from epistrel.tools.generated import REPO_ROOT

SNAPSHOT = REPO_ROOT / "tests" / "fixtures" / "model_call_snapshot.json"
ORCHESTRATOR = REPO_ROOT / "src" / "epistrel" / "orchestrator"
MODEL_ACCESS = (
    "epistrel.orchestrator.models.access",
    "epistrel.orchestrator.models.adapter",
    "epistrel.orchestrator.models.openai_compatible",
    "epistrel.orchestrator.models.structured",
)
"""Importing one of these (or a name from ``epistrel.orchestrator.models``) makes a module a
model caller."""
UNGUARDED = frozenset(
    {
        "epistrel.orchestrator.models.stub",  # the stub adapter: no real model call
        "epistrel.orchestrator.models.metrics",  # Prometheus metric definitions
    }
)
TEMPLATE_DIGESTS = frozenset(
    {
        "epistrel.orchestrator.models.facts.TEMPLATE_HASHES",
        "epistrel.orchestrator.images.output_check.TEMPLATE_SHA256",
    }
)
"""Template hashes: the fingerprint carries the templates already, so a template edit moves it
without a revision bump."""
EXTRA_MODULES = (
    "epistrel.orchestrator.models.registry",
    "epistrel.orchestrator.models.provider_schema",
    "epistrel.orchestrator.policies.seeds.policies",
    "epistrel.orchestrator.rewrite.support_check",
    "epistrel.orchestrator.lite.schemas",
    "epistrel.orchestrator.structured.prompt",
    "epistrel.orchestrator.structured.effects",
    "epistrel.orchestrator.images.targets.subject",
    "epistrel.core.genesis.render",
    "epistrel.core.summary",
)
EXTRA_NAMES = (
    "epistrel.core.settings_schema.LENGTH_TOKENS",
    "epistrel.core.settings_schema.MAX_LENGTH_TOKENS",
    "epistrel.core.settings_schema.DEFAULT_LITE_SUMMARY_MAX_TOKENS",
    "epistrel.core.states.effects.CLOCK_LINE",
    "epistrel.core.states.effects.EXTERNAL_VALUE",
)
SOURCES = (
    "epistrel.orchestrator.models.provider_schema.is_anthropic",
    "epistrel.orchestrator.models.provider_schema.strict_wire_schema",
    "epistrel.orchestrator.models.provider_schema.json_schema_mode",
    "epistrel.orchestrator.models.provider_schema._strip",
    "epistrel.orchestrator.models.openai_compatible.request_body",
    "epistrel.orchestrator.models.openai_compatible.provider_headers",
    "epistrel.orchestrator.models.openai_compatible.sends_thinking",
    "epistrel.orchestrator.models.openai_compatible.sdk_args",
    "epistrel.orchestrator.models.openai_compatible.reasoning_extras",  # #1120
    "epistrel.orchestrator.models.openai_compatible.streamed_body",  # #1171
    "epistrel.orchestrator.models.provider_schema.reasoning_endpoint",
    "epistrel.orchestrator.models.structured.with_headroom",
    "epistrel.orchestrator.compose.compose.polish_params",
    "epistrel.orchestrator.lite.prompt.model_params",
    "epistrel.orchestrator.structured.render.render_params",
    "epistrel.core.states.effects.syntax",
    "epistrel.orchestrator.directives.steering_line",
    "epistrel.orchestrator.structured.pipeline._steering",
    "epistrel.orchestrator.structured.render.RenderedBeats._structure",
    "epistrel.orchestrator.structured.render.beat_errors",  # #1172
    "epistrel.orchestrator.repair.ladder.RepairLadder._constraint",
    "epistrel.orchestrator.structured.pipeline._fixed_steering",
    "epistrel.orchestrator.structured.pipeline._fitted_steers",
    "epistrel.orchestrator.commit.directed.decision",
    "epistrel.orchestrator.structured.prompt.working_line",
    "epistrel.orchestrator.structured.render.length_line",
    "epistrel.orchestrator.structured.render.cast_remedy",
    "epistrel.orchestrator.structured.render._steps_structure",
    "epistrel.orchestrator.structured.render.AgeMatch.correction",
    "epistrel.orchestrator.structured.stopping.stop_line",
    "epistrel.orchestrator.structured.stopping.due_lines",
    "epistrel.orchestrator.structured.staged.lines",
    "epistrel.orchestrator.directives.fit_steers",  # #1145
    "epistrel.orchestrator.directives.cut_at_word",  # #1145
    "epistrel.orchestrator.structured.render.opener_for",  # #1201
    "epistrel.orchestrator.models.structured._Loop.request",  # #1201
    "epistrel.orchestrator.models.structured._Loop.settle",  # #1201
    "epistrel.orchestrator.models.adapter.ModelParams.merged",  # #1234
    "epistrel.orchestrator.models.adapter.Message.wire",  # #1234
    "epistrel.orchestrator.models.structured.with_schema",  # #1234
    "epistrel.orchestrator.models.config.resolve",  # #1234
    "epistrel.orchestrator.models.config.routed",  # #1234
)


def _module_name(path: Path) -> str:
    relative = path.relative_to(REPO_ROOT / "src").with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imports_model_access(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module in (*MODEL_ACCESS, "epistrel.orchestrator.models"):
                return True
        elif isinstance(node, ast.Import) and any(a.name in MODEL_ACCESS for a in node.names):
            return True
    return False


def guarded_modules() -> list[str]:
    """Every guarded module, sorted."""
    found = set(EXTRA_MODULES)
    for path in sorted(ORCHESTRATOR.rglob("*.py")):
        tree = ast.parse(path.read_text("utf-8"))
        if _imports_model_access(tree):
            found.add(_module_name(path))
    return sorted(found - UNGUARDED)


_LITERAL = object()
_MUTABLE = (dict, list, set)


def _assigned(module: str) -> dict[str, Any]:
    """Each upper-case module-level name assigned in ``module``: its literal value when the
    assignment is a literal (``ast.literal_eval``), else ``_LITERAL`` (read it at run time)."""
    source = inspect.getsource(importlib.import_module(module))
    names: dict[str, Any] = {}
    for node in ast.parse(source).body:
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = list(node.targets), node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        for target in targets:
            if isinstance(target, ast.Name) and target.id.isupper() and value is not None:
                try:
                    names[target.id] = ast.literal_eval(value)
                except ValueError, SyntaxError, TypeError:
                    names[target.id] = _LITERAL
    return names


def _value(loaded: Any, name: str, literal: Any) -> Any:
    """A constant's value: its literal, else its run-time value when that is immutable. A
    computed ``dict``, ``list`` or ``set`` is skipped: it may be a registry other modules fill
    (``images.jobs._TARGETS``), so its run-time value depends on what was imported."""
    if literal is not _LITERAL:
        return literal
    value = getattr(loaded, name, NotImplemented)
    return NotImplemented if isinstance(value, _MUTABLE) else value


def _plain(value: Any) -> Any:
    """``value`` as JSON-able plain data, or ``NotImplemented`` when it is not plain data."""
    if isinstance(value, Enum):
        return NotImplemented
    if isinstance(value, ModelParams):
        # #1145: what the params send (a computed ceiling's run-time value included).
        return _plain(value.model_dump(mode="json"))
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (tuple, list)):
        items = [_plain(v) for v in value]
        return NotImplemented if NotImplemented in items else items
    if isinstance(value, (set, frozenset)):
        items = [_plain(v) for v in value]
        if NotImplemented in items:
            return NotImplemented
        return sorted(items, key=canonical_json)
    if isinstance(value, Mapping):
        pairs = {str(k): _plain(v) for k, v in value.items() if isinstance(k, (str, int, Enum))}
        if len(pairs) != len(value) or NotImplemented in pairs.values():
            return NotImplemented
        return pairs
    return NotImplemented


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def resolve(dotted: str) -> Any:
    """A module attribute, or a class attribute (``module.Class.method``, #1064)."""
    parts = dotted.split(".")
    for split in range(len(parts) - 1, 0, -1):
        try:
            found: Any = importlib.import_module(".".join(parts[:split]))
        except ModuleNotFoundError:
            continue
        for name in parts[split:]:
            found = getattr(found, name)
        return found
    raise ModuleNotFoundError(dotted)


def entries() -> dict[str, str]:
    """The guarded set: each entry's key and the SHA-256 of its value."""
    found: dict[str, str] = {}
    for module in guarded_modules():
        loaded = importlib.import_module(module)
        for name, literal in _assigned(module).items():
            if f"{module}.{name}" in TEMPLATE_DIGESTS:
                continue
            plain = _plain(_value(loaded, name, literal))
            if plain is not NotImplemented:
                found[f"const:{module}.{name}"] = _digest(plain)
    for dotted in EXTRA_NAMES:
        plain = _plain(resolve(dotted))
        assert plain is not NotImplemented, dotted
        found[f"const:{dotted}"] = _digest(plain)
    from epistrel.orchestrator.models.registry import DELIVERED

    for name, purpose in sorted(DELIVERED.items()):
        response = purpose.response_schema
        found[f"schema:{name}"] = _digest(
            {
                "input": purpose.input_schema.model_json_schema(),
                "response": None if response is None else response.model_json_schema(),
                "history_field": purpose.history_field,
                "variants": sorted(purpose.variants),
            }
        )
    for dotted in SOURCES:
        found[f"source:{dotted}"] = _digest(inspect.getsource(resolve(dotted)))
    return dict(sorted(found.items()))


def unguarded_params() -> list[str]:
    """#1145: each module-level name in a guarded module bound to a ``ModelParams`` that no
    ``const:`` entry hashes (only upper-case names are constants), sorted."""
    hashed = entries()
    found: list[str] = []
    for module in guarded_modules():
        loaded = importlib.import_module(module)
        for node in ast.parse(inspect.getsource(loaded)).body:
            targets: list[ast.expr] = []
            if isinstance(node, ast.Assign):
                targets = list(node.targets)
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets = [node.target]
            for target in targets:
                if not isinstance(target, ast.Name):
                    continue
                if not isinstance(getattr(loaded, target.id, None), ModelParams):
                    continue
                if f"const:{module}.{target.id}" not in hashed:
                    found.append(f"{module}.{target.id}")
    return sorted(found)


def read_snapshot(path: Path = SNAPSHOT) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(path.read_text("utf-8"))
    return document


def check_snapshot(path: Path = SNAPSHOT) -> None:
    """Assert the guarded set equals the snapshot's and the snapshot pins the current
    revision (``tests/test_model_call_revision.py``, C-18's M11 part)."""
    snapshot = read_snapshot(path)
    current = entries()
    pinned: dict[str, str] = snapshot["entries"]
    differs = {
        "added": sorted(set(current) - set(pinned)),
        "removed": sorted(set(pinned) - set(current)),
        "changed": sorted(k for k in set(current) & set(pinned) if current[k] != pinned[k]),
    }
    how = (
        "bump MODEL_CALL_REVISION, then `uv run python -m tests.model_call_support --write`"
        if snapshot["revision"] == MODEL_CALL_REVISION
        else "`uv run python -m tests.model_call_support --write`"
    )
    assert differs == {"added": [], "removed": [], "changed": []}, (
        f"what a model call sends changed ({how}): {differs}"
    )
    assert snapshot["revision"] == MODEL_CALL_REVISION, (
        f"MODEL_CALL_REVISION is {MODEL_CALL_REVISION} but the snapshot pins "
        f"{snapshot['revision']}: {how}"
    )


def write_snapshot(path: Path = SNAPSHOT) -> str:
    """Rewrite the snapshot at the current revision. Refused when the guarded set changed and
    the revision did not move."""
    current = entries()
    added: list[str] = []
    if path.is_file():
        old = read_snapshot(path)
        pinned: dict[str, str] = old["entries"]
        if old["revision"] >= MODEL_CALL_REVISION:
            added = sorted(set(current) - set(pinned))
        kept = {key: current[key] for key in pinned if key in current}
        if kept != pinned and old["revision"] >= MODEL_CALL_REVISION:
            changed = sorted(set(pinned.items()) ^ set(kept.items()))
            raise SystemExit(
                f"the guarded set changed ({len(changed)} entries differ) but "
                f"MODEL_CALL_REVISION is still {MODEL_CALL_REVISION}: bump it first"
            )
    document = {"revision": MODEL_CALL_REVISION, "entries": current}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=1, sort_keys=True) + "\n", "utf-8")
    note = f" (added without a bump: {', '.join(added)})" if added else ""
    return f"wrote {len(current)} entries at revision {MODEL_CALL_REVISION} to {path}{note}"


if __name__ == "__main__":
    if sys.argv[1:] != ["--write"]:
        raise SystemExit("usage: python -m tests.model_call_support --write")
    print(write_snapshot())
