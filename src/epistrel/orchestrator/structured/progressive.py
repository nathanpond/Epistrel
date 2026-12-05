"""Progressive delivery: a primary's beats are final when it settles (#1112; ADR-236; FR-RESP-1,
FR-MULTI-11).

The story setting ``delivery`` (``whole``, the default, or ``progressive``) chooses how a
structured turn is delivered. Under ``whole`` nothing changes: one finished message, polished
when the profile polishes. Under ``progressive`` each primary's beats are final when it settles,
so a later stage (#1113) can commit and deliver them then. ``orchestrator.structured.pipeline``
makes that true by construction:

- **Per-primary settlement.** The whole-turn steps that could still change an earlier primary's
  beats run per primary, over that primary's beats, at its settle (the last primary's included,
  before the follow-up renders): its due-event cut (``time_stops``/``reach_stops``), its repair
  (``repair_turn``, whose drop rule, ``drop_fallbacks``, counts the earlier primaries' beats and
  never drops one), its reconciliation against the earlier ones, its State settlement
  (``settle_states``) and its perception validation (``validate_perception``). The turn-wide
  steps after the follow-up run over the follow-up's beats only.
- **A fixed overlay.** The settled beats of earlier primaries stand: a later beat (a later
  primary's, or the follow-up narrator's) that conflicts with one is the one reconciled away
  (``reconcile.reconcile_turn``'s ``fixed``), even where the author rule would let a narrator
  beat override a character's.
- **A forward-only audience filter** (``forward_filter``): each part is filtered with the
  channels and barriers declared by the beats up to its own end, so a later beat's barrier
  never re-filters an earlier beat.
- **No polish.** The message is the deterministic assembly of the delivered parts
  (``message_parts``: each part's own assembly, joined).

``progressive`` is valid only with ``interaction_mode = sequential`` (422 ``validation_error``,
``reason: delivery_mode_conflict``; ``core.settings_schema``, and a request overriding
``interaction_mode`` to ``simultaneous``, ``multi.check``); a turn that renders simultaneously
all the same runs ``whole``.

``observe_settles`` is a test hook: it collects each primary's beats at its settle, for the
invariant that they equal its beats in the committed turn. Pure apart from it; logs nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from epistrel.core.epistemic import audience as audience_rules
from epistrel.core.epistemic import perception
from epistrel.core.settings_schema import (
    DEFAULT_DELIVERY,
    PROGRESSIVE_DELIVERY,
    StorySettings,
)
from epistrel.core.turns.assembly import SEPARATOR, Beat, deterministic_assembly

WHOLE = DEFAULT_DELIVERY
PROGRESSIVE = PROGRESSIVE_DELIVERY


def delivery_of(story: StorySettings) -> str:
    """The story's ``delivery`` (``whole`` when unset)."""
    return str(story.delivery or WHOLE)


def refuses_simultaneous(story: StorySettings) -> bool:
    """Whether the story's delivery refuses a ``simultaneous`` turn (a request override)."""
    return delivery_of(story) == PROGRESSIVE


def is_progressive(story: StorySettings, *, simultaneous: bool) -> bool:
    """Whether a turn of ``story`` runs progressive (never when it renders simultaneously)."""
    return delivery_of(story) == PROGRESSIVE and not simultaneous


@dataclass(frozen=True, slots=True)
class Part:
    """One settled part of a progressive turn: its place in settle order (0: the first
    primary's, which an attempt starts again from), the primary (``None``: the follow-up
    narrator's) and its beats as they settled."""

    index: int
    character_id: str | None
    beats: tuple[Any, ...]

    @property
    def last(self) -> int:
        """The part's last beat number (0 when every beat of it was dropped)."""
        return max((int(b.beat) for b in self.beats), default=0)


Observer = Callable[[str, Part], None]
_observers: list[Observer] = []


@contextmanager
def observe_settles(observer: Observer) -> Iterator[None]:
    """Test hook: ``observer(operation_id, part)`` is called as each primary settles."""
    _observers.append(observer)
    try:
        yield
    finally:
        _observers.remove(observer)


def settled(operation_id: str, part: Part) -> None:
    """Tell the observers ``part`` settled (nothing without one)."""
    for observer in list(_observers):
        observer(operation_id, part)


def boundaries(parts: Sequence[Part]) -> list[int]:
    """The last beat number of each part, increasing (an empty part leaves none)."""
    found: list[int] = []
    for part in parts:
        last = part.last
        if last and (not found or last > found[-1]):
            found.append(last)
    return found


def forward_filter(
    heard: Sequence[audience_rules.AudienceBeat],
    viewpoint: str,
    *,
    scene: perception.SceneState,
    declared: Mapping[int, Sequence[Any]],
    bounds: Sequence[int],
    level: perception.Level,
    names: Mapping[str, str],
    places: Mapping[str, str] | None = None,
    player_view: audience_rules.PlayerView = audience_rules.CHARACTER_VIEW,
    mode: str = perception.SEQUENTIAL,
) -> audience_rules.Filtered:
    """The forward-only audience filter (``core.epistemic.audience.filter_for_viewpoint`` per
    part): each part (beats up to each of ``bounds``, then the rest) is filtered over the beats
    up to its end and ``scene`` with the channels and barriers ``declared`` by those beats
    (``declared``: the topology propositions by beat), so a later beat's declaration never
    re-filters an earlier beat. Pure."""
    seen: list[audience_rules.Seen] = []
    withheld: list[audience_rules.AudienceBeat] = []
    last: audience_rules.Filtered | None = None
    low = 0
    for high in [*bounds, None]:
        prefix = [h for h in heard if high is None or h.beat <= high]
        state = perception.with_declared(
            scene,
            [
                p
                for n, props in sorted(declared.items())
                if high is None or n <= high
                for p in props
            ],
        )
        last = audience_rules.filter_for_viewpoint(
            prefix,
            viewpoint,
            scene=state,
            level=level,
            names=names,
            places=places,
            player_view=player_view,
            mode=mode,
        )

        def mine(number: int, low_: int = low, high_: int | None = high) -> bool:
            return number > low_ and (high_ is None or number <= high_)

        seen += [s for s in last.seen if mine(s.beat.beat)]
        withheld += [b for b in last.withheld if mine(b.beat)]
        if high is not None:
            low = high
    assert last is not None  # noqa: S101 - the loop runs at least once
    stated = last.audience_filter
    if stated == audience_rules.NOTHING_PERCEIVED and seen:
        stated = audience_rules.audience_filter_of(viewpoint, level, player_view)
    elif (
        seen == []
        and stated not in ("none", audience_rules.NOTHING_PERCEIVED)
        and player_view != audience_rules.STORY_VIEW
    ):
        stated = audience_rules.NOTHING_PERCEIVED
    return audience_rules.Filtered(tuple(seen), tuple(withheld), stated)


def message_parts(
    shown: Sequence[Beat], bounds: Sequence[int], names: Mapping[str, str], viewpoint: str
) -> list[str]:
    """Each delivered part's message (its beats' deterministic assembly; the follow-up's last),
    the empty ones left out. Joined by the assembly's separator they are the turn's message."""
    found: list[str] = []
    low = 0
    for high in [*bounds, None]:
        part = [b for b in shown if b.beat > low and (high is None or b.beat <= high)]
        text = deterministic_assembly(part, names, viewpoint)
        if text:
            found.append(text)
        if high is not None:
            low = high
    return found


def assembled(parts: Sequence[str]) -> str:
    """The turn's message from its parts' messages."""
    return SEPARATOR.join(parts)


__all__ = [
    "PROGRESSIVE",
    "WHOLE",
    "Part",
    "assembled",
    "boundaries",
    "delivery_of",
    "forward_filter",
    "is_progressive",
    "message_parts",
    "observe_settles",
    "refuses_simultaneous",
    "settled",
]
