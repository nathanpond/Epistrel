"""P-12's scenarios (NFR-PERF-9, #1137): ordinary scenes for the multi-scenario Haiku run.

The single-story P-12 season (``tests/perf/stub_latency_support.py``'s gala: three characters
with names only, all addressed, the player asking the same question about a shared secret every
turn) is a worst case, and on a real model it mostly measures which opener the model picks. The
owner decided on 2026-12-07 to measure across several scenes instead: ``SCENARIOS`` are five
ordinary ones (a request, a purchase, a plan, a repair, small talk aboard ship) with one to three
characters, each with a short description (the story character's ``definition``), and the gala,
kept as the stress case. Every scenario addresses its whole cast, and the player says a different
line each turn (``Spec.lines``: the warm-up's first, then one per measured turn).

``build`` makes a scenario's story the way ``stub_latency_support.build`` makes the gala's (over
REST, per-character renders, everyone in the one place; the gala's ``Spec`` builds the same story
``build`` does). ``script`` answers each character's render on the stub with its ``Member.reply``
(the free estimate's stand-in; a real model writes its own). Scenario text stays in the tests:
nothing here is logged.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx2 as httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.orchestrator.models.stub import StubAdapter
from tests import multi_support as ms
from tests.perf import stub_latency_support as sl
from tests.story_support import character
from tests.structured_turn_support import beat

SCENARIOS_VAR = "EPISTREL_TEST_P12_SCENARIOS"
"""A comma-separated subset of ``SCENARIOS``' keys to play (default: all of them)."""


@dataclass(frozen=True)
class Member:
    """One of a scenario's cast: its name, true age and description, and the line its render
    says on the stub (``reply``; the player's is unused)."""

    name: str
    age: int
    definition: str
    reply: str = ""

    def spec(self, *, is_player: bool = False) -> dict[str, Any]:
        """The ``POST /stories`` character."""
        if is_player:
            return character(self.name, self.age, definition=self.definition, is_player=True)
        return character(self.name, self.age, definition=self.definition)


@dataclass(frozen=True)
class Spec:
    """One P-12 scenario: its story's name, the player, the characters (every one addressed),
    the place they stand in and the player's lines (the warm-up's, then the measured turns')."""

    key: str
    name: str
    player: Member
    cast: tuple[Member, ...]
    place: str
    lines: tuple[str, ...]
    stress: bool = False
    """The gala: a worst case, recorded but not part of NFR-PERF-9's pooled figure."""

    @property
    def primaries(self) -> int:
        return len(self.cast)

    @property
    def turns(self) -> int:
        """Measured turns (after the one warm-up)."""
        return len(self.lines) - 1

    def replies(self) -> dict[str, str]:
        return {m.name: m.reply for m in self.cast}


def _cast_sheet(name: str) -> str:
    """``story_support.character``'s default definition (the gala's names-only cast)."""
    return f"{name}, as the cast sheet describes them."


INN = Spec(
    key="inn",
    name="The Crossroads Inn",
    player=Member("Tamsin", 28, "A traveller on foot, tired after a long day on the road."),
    cast=(
        Member(
            "Marta",
            52,
            "The innkeeper of the Crossroads Inn: brisk, warm, proud of her kitchen.",
            "We've one room left, under the eaves. It's yours if you want it.",
        ),
    ),
    place="the common room",
    lines=(
        "Good evening. Do you have a room free for the night?",
        "How much is the room, and does that include supper?",
        "What's cooking tonight? It smells wonderful.",
        "Is there somewhere I can leave my pack safely?",
        "What time do you serve breakfast in the morning?",
    ),
)
MARKET = Spec(
    key="market",
    name="Market Day",
    player=Member("Pell", 34, "A shopper at the weekly market, careful with money."),
    cast=(
        Member(
            "Oskar",
            45,
            "A market trader who sells lamps and lanterns; cheerful, and a hard bargainer.",
            "That one's solid brass. Twelve coins, and it's worth every one.",
        ),
    ),
    place="the market square",
    lines=(
        "That brass lantern on the end, how much are you asking for it?",
        "Twelve seems steep. Would you take eight?",
        "Does it come with a spare wick, or is that extra?",
        "If I take the lantern and a flask of oil together, will you do ten?",
        "All right, ten it is. Could you wrap it so it doesn't get dented?",
    ),
)
CAMP = Spec(
    key="camp",
    name="Night Camp",
    player=Member("Rowan", 26, "A walker crossing the hills with two friends."),
    cast=(
        Member(
            "Ilse",
            31,
            "A practical, experienced walker who keeps the group's supplies.",
            "Let's agree the route now so we can start early.",
        ),
        Member(
            "Dov",
            24,
            "An easygoing walker who carries the map and likes the scenic way round.",
            "I've marked a nice spot by the river for lunch.",
        ),
    ),
    place="the campsite",
    lines=(
        "The fire's going nicely. Shall we look at the map before we sleep?",
        "Do we take the river path tomorrow, or go over the ridge?",
        "How much water do we have left between us?",
        "If we set off at first light, where can we stop for lunch?",
        "Who wants to take the first watch tonight?",
    ),
)
FORGE = Spec(
    key="forge",
    name="The Forge",
    player=Member("Nell", 30, "A rider whose saddlebag buckle broke on the road."),
    cast=(
        Member(
            "Garrick",
            50,
            "The village smith: patient, plain-spoken, takes pride in careful work.",
            "Let me see it. That's an easy fix.",
        ),
        Member(
            "Lio",
            19,
            "Garrick's apprentice: keen, curious, still learning the trade.",
            "I can fetch a new pin from the back if you need one.",
        ),
    ),
    place="the smithy",
    lines=(
        "Hello there. The buckle on my saddlebag snapped this morning. Can you mend it?",
        "How long do you think the repair will take?",
        "Would a new buckle be better than mending the old one?",
        "What would you charge for the work?",
        "Can I wait here while you do it, or should I come back later?",
    ),
)
SHIP = Spec(
    key="ship",
    name="The Voyage",
    player=Member("Juno", 27, "A passenger on a small trading ship."),
    cast=(
        Member(
            "Halvard",
            55,
            "The ship's captain: calm, dry humour, knows the coast well.",
            "Two more days if the wind holds.",
        ),
        Member(
            "Mirela",
            38,
            "The first mate: efficient and friendly, always busy with the rigging.",
            "We could use a hand coiling rope, if you're offering.",
        ),
        Member(
            "Tobin",
            44,
            "The ship's cook: talkative, generous, fond of his stew.",
            "Fish stew tonight, with fresh bread.",
        ),
    ),
    place="the deck",
    lines=(
        "Good morning, all. How long until we reach the harbour?",
        "Is the weather expected to hold for the rest of the voyage?",
        "Is there anything I can do to help on board?",
        "What's for supper tonight?",
        "Where's the best place to stand to watch the sunset?",
    ),
)
GALA = Spec(
    key="gala",
    name="The gala (3 addressed)",
    player=Member(sl.PLAYER, 30, _cast_sheet(sl.PLAYER)),
    cast=(
        Member("Ada", 30, _cast_sheet("Ada"), "I was by the fountain all evening."),
        Member("Brann", 30, _cast_sheet("Brann"), "Ask the steward, not me."),
        Member("Corin", 30, _cast_sheet("Corin"), "Someone moved the portrait before midnight."),
    ),
    place=sl.PLACE,
    lines=(sl.SAY,) * 5,
    stress=True,
)
"""The single-story P-12 season's scene (``stub_latency_support.build`` with three primaries),
as the stress case: names only, and the same question about a shared secret every turn."""
SCENARIOS = (INN, MARKET, CAMP, FORGE, SHIP, GALA)


def selected() -> tuple[Spec, ...]:
    """``SCENARIOS``, or the subset ``EPISTREL_TEST_P12_SCENARIOS`` names."""
    named = [k.strip() for k in os.environ.get(SCENARIOS_VAR, "").split(",") if k.strip()]
    if not named:
        return SCENARIOS
    keys = {s.key: s for s in SCENARIOS}
    unknown = sorted(set(named) - set(keys))
    if unknown:
        raise ValueError(f"{SCENARIOS_VAR}: unknown scenarios {unknown}; known {sorted(keys)}")
    return tuple(keys[k] for k in named)


async def build(
    client: httpx.AsyncClient, engine: AsyncEngine, spec: Spec, profile: str
) -> sl.Scenario:
    """``spec``'s story under ``profile`` (see the module docstring)."""
    return await sl.build_cast(
        client,
        engine,
        name=spec.name,
        cast=[spec.player.spec(is_player=True), *(m.spec() for m in spec.cast)],
        place=spec.place,
        primaries=spec.primaries,
        profile=profile,
    )


def script(spec: Spec) -> Callable[[StubAdapter], None]:
    """Each of ``spec``'s characters answers its render with its ``reply`` (until the stub is
    reset)."""

    def scripted(stub: StubAdapter) -> None:
        for name, line in spec.replies().items():
            ms.renders_for(stub, name, ms.render(beat("say", line, intent="sincere")))

    return scripted
