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
  (``repair_turn``, whose drop rule, ``drop_fallbacks``, counts the earlier primaries' beats),
  its reconciliation against the earlier ones, its State settlement (``settle_states``) and its
  perception validation (``validate_perception``). The turn-wide steps after the follow-up run
  over the follow-up's beats only.
- **A held fallback line** (ADR-243, FR-REPAIR-5). The drop rule never drops a delivered beat,
  and a speaker with a real line in the turn never also keeps its safe fallback line
  ("X changes the subject."). So a settled primary whose part keeps a fallback line that a
  later line of the same speaker could still drop (``pipeline.holds_fallback``) is **held**:
  it is not committed or delivered, and neither is any primary after it. At each later
  primary's settle, and after the follow-up's repair, the drop rule runs over the turn with
  only the delivered beats fixed, so the later line drops the held fallback line. Once no held
  part keeps an undecided fallback line, or the turn has rendered everything (the follow-up
  repaired, or a deadline or budget stop), the held primaries commit, each as its own speaker
  stage in order, without the dropped lines. A turn with no fallback line is never held.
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

**Stage commits** (#1113, FR-EXT-16,19): a progressive turn is a staged turn whose stages
are its primaries (``orchestrator.structured.staged``). Each primary, once settled, commits as
a speaker stage (its beats, introductions, State effects and clock advances, one revision);
the story's slot stays held until the completion (the follow-up, the message and the turn's
commit hooks). A failure after a stage ends the turn ``incomplete`` there (``reason_of``; a
deadline or a budget refusal between stages is ``Stopped``, and the request then answers what
the stages committed); a rebase while a later stage runs regenerates from that stage only.
``progressive`` is refused (422 ``validation_error``, ``reason: delivery_effects_conflict``;
ADR-239) on a story with a ``synchronous`` write-capable provider's State, whose effects stage
a turn of their own (``effects_conflict``).

``observe_settles`` is a test hook: it collects each primary's beats at its settle, for the
invariant that they equal its beats in the committed turn. Pure apart from it; logs nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any

from epistrel.core.epistemic import audience as audience_rules
from epistrel.core.epistemic import perception
from epistrel.core.errors import InvalidRequest
from epistrel.core.settings_schema import (
    DEFAULT_DELIVERY,
    DELIVERY_EFFECTS_CONFLICT,
    PROGRESSIVE_DELIVERY,
    StorySettings,
)
from epistrel.core.turns.assembly import SEPARATOR, Beat, deterministic_assembly
from epistrel.core.world_clock.timing import TurnTiming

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


# -- stage commits (#1113) -----------------------------------------------------------------------

DEADLINE = "deadline"
BUDGET = "budget"


class Stopped(Exception):
    """#1113 (ADR-236): the turn stops after a committed speaker stage, its later primaries not
    rendered: the deadline passed (``deadline``) or a render could not be afforded
    (``budget``). The turn ends ``incomplete`` and the request answers what was committed."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def reason_of(error: BaseException) -> str:
    """Why a progressive turn ended incomplete, as a code (never content): a ``Stopped``
    reason, else the error's code (``model_unavailable``, ``timeline_changed``,
    ``revision_conflict``, ...), else ``failed``."""
    if isinstance(error, Stopped):
        return error.reason
    return str(getattr(error, "code", None) or "failed")


def advances_between(timing: TurnTiming, low: int, high: int) -> TurnTiming:
    """``timing`` with only the advances written at beats ``low < beat <= high`` (a speaker
    stage's: ``low`` the last beat an earlier stage committed, 0 for the first)."""
    return replace(
        timing, advances=tuple(a for a in timing.advances if low < a.beat_position <= high)
    )


def advances_after(timing: TurnTiming, low: int) -> TurnTiming:
    """``timing`` with only the advances after beat ``low`` (the completion's, after the
    speaker stages'; ``low`` 0: every one, as a ``whole`` turn records them)."""
    if low <= 0:
        return timing
    return replace(timing, advances=tuple(a for a in timing.advances if a.beat_position > low))


def effects_conflict(states: Sequence[str]) -> InvalidRequest:
    """#1113 (ADR-239): 422 ``validation_error`` (``reason: delivery_effects_conflict``) for a
    progressive turn on a story whose States include a ``synchronous`` write-capable
    provider's (``states``: their names): such an effect makes the turn a staged turn of its
    own (FR-EXT-16), whose outcome narration and message come after every primary."""
    message = (
        "delivery 'progressive' cannot run a turn on a story with a synchronous provider's "
        "State; set delivery 'whole'"
    )
    return InvalidRequest(
        message,
        {
            "field": "body.delivery",
            "reason": DELIVERY_EFFECTS_CONFLICT,
            "states": list(states),
            "errors": [
                {"field": "body.delivery", "message": message, "type": DELIVERY_EFFECTS_CONFLICT}
            ],
        },
    )


__all__ = [
    "BUDGET",
    "DEADLINE",
    "PROGRESSIVE",
    "WHOLE",
    "Part",
    "Stopped",
    "advances_after",
    "advances_between",
    "assembled",
    "boundaries",
    "delivery_of",
    "effects_conflict",
    "forward_filter",
    "is_progressive",
    "message_parts",
    "observe_settles",
    "reason_of",
    "refuses_simultaneous",
    "settled",
]
