"""The stub-latency benchmark (#1105, the Interactive latency epic #1101): the scenario, the
measurement and the report.

Every latency story measures against it, for free and without the network: the stub adapter
sleeps ``stub_latency_s`` (``EPISTREL_STUB_LATENCY_S``; ``Settings.stub_latency_s``) on every
model call, so a turn's wall time is its serial call count times the latency plus the engine's
own time.

**The scenario** is SocialGambit-like and built directly over REST (no P-04 seeding): a
structured story under the profile asked for (default the Full preset; a later story passes
Interactive), the player and ``NPCS`` other characters standing together in one room, with
per-character renders. Each turn the player says ``SAY`` addressing ``primaries`` of them by
``render_character_ids``. ``build`` makes one story per scenario (one primary and three), so
neither's history grows the other's prompts.

**The measurement** (``measure``) plays ``warmup`` turns, then ``turns`` measured ones. Per turn
it records the respond call's wall time, and from the turn's omniscient operation read
(``GET /operations/{id}?viewpoint=omniscient``, ``turn_report.eval_hooks``) its
``model_calls_by_purpose`` and ``latency_ms_by_stage``. The stub's call log gives the number of
character renders. ``time_to_delivery_ms`` is the time to each delivered message. It is ``None``
until progressive delivery exists (#1113, #1115), when a turn delivers before it ends.

A failed turn, or one that reduces or defers a character, raises ``TurnProblem``: the figures
would not be the scenario's.

**The report** (``document``, ``page``) has wall time p50/p95 (nearest rank), the mean calls by
purpose and the mean and p95 ms by stage per scenario. ``tests/perf/test_stub_latency.py``
writes it to ``build/perf/stub_latency.{json,md}``.

**The profile comparison** (``per_primary``, ``comparison_page``; #1109): the mean ms of one
stage per primary, so the one- and three-primary scenarios compare across profiles.
``tests/perf/test_interactive_latency.py`` compares Interactive's detection stage with Full's.

**Known gap (#1102):** ``latency_ms_by_stage`` times the repair of the last primary only. Each
earlier primary's repair runs inside the per-primary loop, outside ``StageClock``, so the stages
can sum to less than the wall time.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from statistics import mean
from typing import Any

import httpx2 as httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.orchestrator.models.stub import StubAdapter
from epistrel.orchestrator.structured.eval_hooks import STAGES
from epistrel.testing import perf, profiles
from tests import multi_support as ms
from tests import perception_support as ps
from tests.respond_support import body, respond
from tests.story_support import READ, WRITE, character, create

NPCS = ("Ada", "Brann", "Corin")
PLAYER = "Wren"
SAY = "So, which of you is going to tell me what really happened at the gala?"
SCENARIOS = (1, 3)
"""Primaries addressed per turn: the one-primary and the three-primary scenario."""
DEFAULT_PROFILE = "full"
DEFAULT_STUB_LATENCY_S = 1.5
DEFAULT_TURNS = 3
"""PR CI's turns per scenario; a local baseline run asks for more
(``EPISTREL_TEST_LATENCY_TURNS``)."""
WARMUP = 1
RENDER_SCHEMA = "CharacterRender"
CHARACTER_RENDER_NEEDLE = "## What you may state"
"""A heading only a character render's prompt carries (#1106's standing steer; never the
narrator's or the composition's)."""
PLACE = "the ballroom"
COMPLETE_RENDER = {
    "beats": [
        {"kind": "think", "text": "[stub think complete]"},
        {
            "kind": "say",
            "text": "[stub say complete]",
            "intent": "sincere",
            "propositions": [{"subject": "I", "relation": "located_at", "object": PLACE}],
        },
        {
            "kind": "do",
            "text": "[stub do complete]",
            "propositions": [{"subject": "I", "relation": "located_at", "object": PLACE}],
        },
    ]
}
"""A character render whose ``say`` and ``do`` each declare a proposition canon holds (the
speaker is in the room), with no detector risk and no named mention: what a render that follows
the beat contract looks like to gated extraction (#1109). The stub's default render declares
nothing, so its every ``say`` and ``do`` is an incomplete parse that ``gated`` extraction
reads."""
PROFILES = {
    "full": profiles.full,
    "standard": profiles.standard,
    "max": profiles.max_,
    "interactive": profiles.interactive,
    "structured_m4": profiles.structured_m4,
}
"""Profile names the benchmark knows; any other value is taken as a profile id."""


class TurnProblem(AssertionError):
    """A turn failed, or reduced or deferred a character: the scenario is void."""


@dataclass(frozen=True)
class Scenario:
    story_id: str
    primaries: int
    player: str
    addressed: tuple[str, ...]
    names: dict[str, str]
    """Character id → name."""


@dataclass
class Measured:
    """One scenario's figures (``measure``)."""

    primaries: int
    turns: int
    wall_ms: dict[str, float]
    renders_per_turn: float
    model_calls_by_purpose: dict[str, float]
    latency_ms_by_stage: dict[str, dict[str, float]]
    stage_sum_ms: float
    """The mean over turns of ``latency_ms_by_stage``'s sum (below the wall time: #1102's gap)."""
    time_to_delivery_ms: list[float] | None = None
    """Per delivered message, once progressive delivery exists; ``None`` until then."""
    samples_ms: list[float] = field(default_factory=list)
    calls_per_turn: list[dict[str, int]] = field(default_factory=list)

    def generation_calls(self) -> float:
        return self.model_calls_by_purpose.get("generation", 0.0)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def complete_renders(stub: StubAdapter) -> None:
    """Answer every character render with ``COMPLETE_RENDER`` (until the stub is reset)."""
    stub.when(
        CHARACTER_RENDER_NEEDLE,
        json.dumps(COMPLETE_RENDER, sort_keys=True, separators=(",", ":")),
        purpose="generation",
    )


def profile_id(name: str) -> str:
    """The profile id for ``name`` (a ``PROFILES`` key, or an id as it is)."""
    found = PROFILES.get(name.lower())
    return found() if found else name


async def build(
    client: httpx.AsyncClient, engine: AsyncEngine, primaries: int, profile: str
) -> Scenario:
    """The scenario's story (see the module docstring)."""
    if not 1 <= primaries <= len(NPCS):
        raise ValueError(f"{primaries} primaries: the cast has {len(NPCS)} other characters")
    cast = [character(PLAYER, 30, is_player=True), *(character(n, 30) for n in NPCS)]
    return await build_cast(
        client,
        engine,
        name=f"The gala ({primaries} addressed)",
        cast=cast,
        place=PLACE,
        primaries=primaries,
        profile=profile,
    )


async def build_cast(
    client: httpx.AsyncClient,
    engine: AsyncEngine,
    *,
    name: str,
    cast: Sequence[dict[str, Any]],
    place: str,
    primaries: int,
    profile: str,
) -> Scenario:
    """A story of ``cast`` (``POST /stories`` characters, the player's first) under ``profile``
    with per-character renders, everyone standing in ``place``; the turns address the first
    ``primaries`` characters after the player (``build``'s gala, and P-12's other scenarios,
    ``tests/perf/p12_scenarios.py``)."""
    if not 1 <= primaries < len(cast):
        raise ValueError(f"{primaries} primaries: the cast has {len(cast) - 1} other characters")
    created = await create(client, {"name": name, "characters": list(cast)})
    story = created["story_id"]
    response = await client.put(
        f"/stories/{story}/engine-profile",
        json={"profile_id": profile_id(profile), "ignore_warnings": True},
        headers=WRITE,
    )
    assert response.status_code == 200, response.text
    await ms.per_character(engine, story)
    room = await ps.place_entity(engine, story, place)
    ids = [c["id"] for c in created["characters"]]
    for character_id in ids:
        await ps.put(engine, story, character_id, room)
    return Scenario(
        story_id=story,
        primaries=primaries,
        player=ids[0],
        addressed=tuple(ids[1 : 1 + primaries]),
        names={c["id"]: c["name"] for c in created["characters"]},
    )


def renders(stub: StubAdapter) -> int:
    """Character renders in the stub's call log."""
    return sum(
        1 for c in stub.calls if c.purpose == "generation" and c.response_schema == RENDER_SCHEMA
    )


def _problems(turn: dict[str, Any]) -> list[str]:
    problems = [
        f"{key}: {turn[key]}"
        for key in ("reduced_characters", "deferred_characters", "escalation_deferred")
        if turn.get(key)
    ]
    if "primaries_reduced" in (turn.get("degradation") or []):
        problems.append("primaries_reduced")
    return problems


async def play(client: httpx.AsyncClient, scenario: Scenario, say: str = SAY) -> dict[str, Any]:
    """One turn: the player says ``say`` to the addressed characters. Raises ``TurnProblem``
    when it failed or reduced or deferred a character."""
    answer = await respond(
        client,
        scenario.story_id,
        body(scenario.player, say, render_character_ids=list(scenario.addressed)),
    )
    if answer.status_code != 200:
        raise TurnProblem(f"{scenario.primaries} addressed: {answer.status_code} {answer.text}")
    turn: dict[str, Any] = answer.json()
    problems = _problems(turn)
    if problems:
        raise TurnProblem(f"{scenario.primaries} addressed: {problems}")
    return turn


async def hooks(client: httpx.AsyncClient, turn: dict[str, Any]) -> dict[str, Any]:
    """The turn's ``eval_hooks`` from its omniscient operation read."""
    operation = turn["beats"][0]["operation_id"]
    seen = await client.get(f"/operations/{operation}?viewpoint=omniscient", headers=READ)
    assert seen.status_code == 200, seen.text
    found: dict[str, Any] = seen.json()["eval_hooks"]
    assert found is not None, f"no eval hooks on {operation}"
    return found


async def measure(
    client: httpx.AsyncClient,
    stub: StubAdapter,
    scenario: Scenario,
    *,
    turns: int,
    warmup: int = WARMUP,
    prepare: Callable[[StubAdapter], None] | None = None,
) -> Measured:
    """The scenario's figures over ``turns`` measured turns after ``warmup``. ``prepare``
    scripts the stub before the warm-up and again after each reset (``complete_renders``)."""
    if prepare is not None:
        prepare(stub)
    for _ in range(warmup):
        await play(client, scenario)
    samples: list[float] = []
    rendered: list[int] = []
    calls: list[dict[str, int]] = []
    stages: dict[str, list[float]] = {s: [] for s in STAGES}
    sums: list[float] = []
    for _ in range(turns):
        stub.reset()
        if prepare is not None:
            prepare(stub)
        started = time.perf_counter()
        turn = await play(client, scenario)
        samples.append((time.perf_counter() - started) * 1000)
        rendered.append(renders(stub))
        found = await hooks(client, turn)
        calls.append({k: int(v) for k, v in found["model_calls_by_purpose"].items()})
        by_stage = {k: float(v) for k, v in found["latency_ms_by_stage"].items()}
        for stage in STAGES:
            stages[stage].append(by_stage.get(stage, 0.0))
        sums.append(sum(by_stage.values()))
    purposes = sorted({p for c in calls for p in c})
    return Measured(
        primaries=scenario.primaries,
        turns=turns,
        wall_ms={
            "p50": round(perf.percentile(samples, 50), 1),
            "p95": round(perf.percentile(samples, 95), 1),
        },
        renders_per_turn=round(mean(rendered), 2),
        model_calls_by_purpose={p: round(mean(c.get(p, 0) for c in calls), 2) for p in purposes},
        latency_ms_by_stage={
            s: {"mean": round(mean(v), 1), "p95": round(perf.percentile(v, 95), 1)}
            for s, v in stages.items()
        },
        stage_sum_ms=round(mean(sums), 1),
        samples_ms=[round(s, 1) for s in samples],
        calls_per_turn=calls,
    )


def per_primary(measured: Measured, stage: str) -> float:
    """``stage``'s mean ms per primary in ``measured``."""
    return measured.latency_ms_by_stage[stage]["mean"] / measured.primaries


def calls_per_primary(measured: Measured, purpose: str) -> float:
    """``purpose``'s mean calls per turn, per primary, in ``measured``."""
    return measured.model_calls_by_purpose.get(purpose, 0.0) / measured.primaries


# -- the report --------------------------------------------------------------------------------


def document(
    measured: list[Measured], *, profile: str, stub_latency_s: float, host: dict[str, Any]
) -> dict[str, Any]:
    return {
        "benchmark": "stub-latency (#1105)",
        "host": host,
        "setup": {
            "profile": profile,
            "stub_latency_s": stub_latency_s,
            "warmup_turns": WARMUP,
            "measured_turns": measured[0].turns if measured else 0,
            "cast": {"player": PLAYER, "others": list(NPCS)},
            "renders": "per_character",
            "say": SAY,
        },
        "scenarios": [m.as_dict() for m in measured],
    }


def page(found: dict[str, Any]) -> str:
    """The Markdown report beside the JSON."""
    host = found["host"]
    setup = found["setup"]
    scenarios = found["scenarios"]
    lines = [
        f"# Stub-latency benchmark: {found.get('measured_at', '')}",
        "",
        f"Profile `{setup['profile']}`, the stub at {setup['stub_latency_s']:g} s per call, "
        f"{setup['warmup_turns']} warm-up turn then {setup['measured_turns']} measured turns per "
        f"scenario. Host: {host.get('host')} (not the reference host); {host.get('platform')}, "
        f"{host.get('vcpus')} vCPUs. Percentiles are nearest-rank.",
        "",
        "| Primaries | Wall p50 (ms) | Wall p95 (ms) | Stage sum (ms, mean) | Renders per turn "
        "| Time to each delivery |",
        "|---|---|---|---|---|---|",
    ]
    for s in scenarios:
        delivery = s["time_to_delivery_ms"]
        lines.append(
            f"| {s['primaries']} | {s['wall_ms']['p50']:g} | {s['wall_ms']['p95']:g} "
            f"| {s['stage_sum_ms']:g} | {s['renders_per_turn']:g} "
            f"| {'not yet delivered progressively' if delivery is None else delivery} |"
        )
    purposes = sorted({p for s in scenarios for p in s["model_calls_by_purpose"]})
    lines += [
        "",
        "## Model calls per turn by purpose (mean)",
        "",
        "| Purpose | " + " | ".join(f"{s['primaries']} primaries" for s in scenarios) + " |",
        "|---|" + "---|" * len(scenarios),
    ]
    for purpose in purposes:
        cells = [f"{s['model_calls_by_purpose'].get(purpose, 0):g}" for s in scenarios]
        lines.append(f"| {purpose} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "## Milliseconds by stage (`latency_ms_by_stage`; mean / p95)",
        "",
        "| Stage | " + " | ".join(f"{s['primaries']} primaries" for s in scenarios) + " |",
        "|---|" + "---|" * len(scenarios),
    ]
    for stage in STAGES:
        cells = [
            f"{s['latency_ms_by_stage'][stage]['mean']:g} / "
            f"{s['latency_ms_by_stage'][stage]['p95']:g}"
            for s in scenarios
        ]
        lines.append(f"| {stage} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "Known gap (#1102): `latency_ms_by_stage` times only the last primary's repair; each "
        "earlier primary's repair runs outside `StageClock`, so the stage sum can be below the "
        "wall time.",
        "",
    ]
    return "\n".join(lines)


def comparison_page(
    found: dict[str, list[Measured]],
    *,
    stage: str,
    purposes: tuple[str, ...],
    stub_latency_s: float,
) -> str:
    """The Markdown comparison of ``stage`` per primary across profiles (#1109)."""
    names = list(found)
    lines = [
        f"# Stub-latency comparison: `{stage}` per primary",
        "",
        f"The stub at {stub_latency_s:g} s per call; {found[names[0]][0].turns} measured turns per "
        "scenario after the warm-up. Mean ms of the stage divided by the primaries, and the "
        "calls per turn per primary by purpose.",
        "",
        "| Profile | Primaries | Wall p50 (ms) | "
        + f"`{stage}` per primary (ms) | "
        + " | ".join(f"`{p}` per primary" for p in purposes)
        + " |",
        "|---|---|---|---|" + "---|" * len(purposes),
    ]
    for name in names:
        for m in found[name]:
            cells = [f"{calls_per_primary(m, p):g}" for p in purposes]
            lines.append(
                f"| {name} | {m.primaries} | {m.wall_ms['p50']:g} | {per_primary(m, stage):.1f} | "
                + " | ".join(cells)
                + " |"
            )
    return "\n".join([*lines, ""])
