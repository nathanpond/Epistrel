"""Progressive delivery in tests (#1112, ADR-236).

``forced_progressive`` runs every structured turn of a block under ``delivery = progressive``
(a simultaneous one stays ``whole``, as the pipeline runs it) and records each primary's beats
as it settled (``progressive.observe_settles``). ``Probe.check`` then asserts the invariant of
#1112: for every committed turn, the beats each primary had at its settle are its beats in the
committed turn, event for event (kind, actor, and the stored payload but for the mentions the
commit resolves), with no beat of a settled part dropped or added. ``lead=True`` (#1164) forces
``early_delivery = lead`` too: a first primary may settle as two parts (its lead, then the
rest), both checked.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.core.events.types import BEAT_TYPES
from epistrel.core.settings_schema import StorySettings
from epistrel.core.turns.beats import beat_payload, event_type_of
from epistrel.orchestrator.structured import progressive
from tests.event_support import rows

TIMES = ("first_beat_ms", "ttft_ms")
"""#1177: ``multi.lead``'s times under ``stream`` (from the request's acceptance; null when the
first render did not stream)."""


def lead_codes(lead: dict[str, Any]) -> dict[str, Any]:
    """``multi.lead`` without #1177's times, each checked to be a whole number of ms or null:
    null unless the first render streamed (``stream`` ``used``), and then ``ttft_ms`` set and
    no later than ``first_beat_ms`` (null only for a reply with no beat streamed)."""
    for key in TIMES:
        value = lead.get(key)
        assert value is None or (isinstance(value, int) and value >= 0), (key, lead)
        if key in lead and lead.get("stream") != "used":
            assert value is None, lead
    if "mode" in lead and lead.get("stream") == "used":
        assert lead["ttft_ms"] is not None, lead
        assert lead["first_beat_ms"] is None or lead["ttft_ms"] <= lead["first_beat_ms"], lead
    return {k: v for k, v in lead.items() if k not in TIMES}


UNCOMPARED = frozenset({"mentions"})
"""Payload keys the commit fills in after the settle (the mentions it resolves, #220)."""


def _comparable(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    dumped = BEAT_TYPES[kind].model_validate(payload).model_dump(mode="json")
    return {k: v for k, v in dumped.items() if k not in UNCOMPARED}


def _first(part: progressive.Part) -> int:
    return min(int(b.beat) for b in part.beats)


@dataclass
class Probe:
    """Each operation's parts as its last attempt settled them."""

    parts: dict[str, list[progressive.Part]] = field(default_factory=dict)

    def observe(self, operation_id: str, part: progressive.Part) -> None:
        found = self.parts.setdefault(operation_id, [])
        # A new attempt (a rebase or a regeneration) settles again from the part it starts at
        # (#1113: a progressive turn's committed stages are not settled again). #1164: a first
        # primary's second part (the rest after its lead) keeps its lead part.
        found[:] = [
            p
            for p in found
            if p.index < part.index
            or (p.index == part.index and p.beats and part.beats and p.last < _first(part))
        ]
        found.append(part)

    @property
    def settled(self) -> int:
        return sum(len(p) for p in self.parts.values())

    async def check(self, engine: AsyncEngine) -> int:
        """Assert the invariant over every committed turn the probe saw; answers how many
        parts it compared."""
        compared = 0
        for operation_id, parts in self.parts.items():
            status = await rows(
                engine,
                "SELECT status FROM operations WHERE operation_id = :o",
                o=operation_id,
            )
            if not status or status[0].status != "committed":
                continue
            events = await rows(
                engine,
                "SELECT type, beat, character_id, payload FROM events "
                "WHERE operation_id = :o AND type LIKE 'beat_%' AND beat IS NOT NULL",
                o=operation_id,
            )
            committed: dict[int, list[Any]] = {}
            for e in events:
                committed.setdefault(int(e.beat), []).append(e)
            for part in parts:
                for beat in part.beats:
                    if beat.beat <= 1:
                        continue
                    found = committed.get(beat.beat, [])
                    assert len(found) == 1, (operation_id, part.character_id, beat.beat, found)
                    (event,) = found
                    assert event.type == event_type_of(beat.kind), (beat.beat, event.type)
                    actor = None if beat.kind == "narration" else beat.character_id
                    assert event.character_id == actor, (beat.beat, event.character_id)
                    assert _comparable(beat.kind, dict(event.payload)) == _comparable(
                        beat.kind, beat_payload(beat)
                    ), (operation_id, part.character_id, beat.beat)
                settled = {b.beat for b in part.beats}
                low = min(settled, default=0)
                high = max(settled, default=0)
                extra = [
                    n
                    for n, found in committed.items()
                    if low <= n <= high
                    and n not in settled
                    and any(e.character_id == part.character_id for e in found)
                ]
                assert not extra, (operation_id, part.character_id, extra)
                compared += 1
        return compared


@contextmanager
def forced_progressive(
    monkeypatch: pytest.MonkeyPatch, *, lead: bool = False, early: str | None = None
) -> Iterator[Probe]:
    """Every structured turn in the block runs ``progressive`` (never a simultaneous one), its
    settles recorded in the answered ``Probe``; with ``lead`` (#1164) under ``early_delivery =
    lead``, with ``early`` (#1174) under that ``early_delivery`` (``stream``)."""

    def forced(story: StorySettings, *, simultaneous: bool) -> bool:
        return not simultaneous

    monkeypatch.setattr(progressive, "is_progressive", forced)
    chosen = early if early is not None else progressive.LEAD if lead else None
    if chosen is not None:
        monkeypatch.setattr(progressive, "early_delivery_of", lambda *_: chosen)
    probe = Probe()
    with progressive.observe_settles(probe.observe):
        yield probe
