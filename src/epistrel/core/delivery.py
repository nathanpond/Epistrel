"""Delivery of a progressive turn's speakers (#1115; ADR-236, ADR-242; FR-RESP-1,12,13,
FR-EXT-16, NFR-PERF-9).

A progressive turn (``delivery = progressive``) commits each primary as a speaker stage
(#1113). What it delivers is what it committed, so every read here is of committed storage
only, and a live stream, a reconnect and a stream opened after the turn finished all read the
same thing the same way:

- **Parts.** Each ``speaker`` entry of the operation's ``stage_log`` (in order) is one
  delivered part: the stage's beats (its generated beats after the previous stage's
  ``last_beat`` through its own, the player's input left out), filtered for the viewpoint
  forward-only (``core.history.delivered_parts``: over the turn's beats through the part's end
  only, so a later beat never re-filters an earlier part), their deterministic assembly
  (``message_part``) and the timeline revision the stage committed. Once the turn completed,
  the beats after the last speaker stage (the follow-up narrator's) are one more part, with
  ``character_id`` null. A part the viewpoint perceived nothing of is not delivered (its id is
  skipped), so the stream never says that a character acted where the viewpoint could not
  perceive it.
- **The viewpoint.** The one the read names (``omniscient`` or ``character:<id>``). A read
  naming none gets a character turn's parts for the turn's own output viewpoint, and none of an
  omniscient turn's (#1153, ADR-244; FR-RESP-12: omniscient output is never a default): only
  its ending, as ``GET /operations/{id}`` withholds a viewpoint-bound result from a read naming
  none.
- **Ids.** Part ``k`` (0-based) of ``n`` speaker stages has id ``k + 1``, the follow-up part
  ``n + 1`` and the ending ``n + 2``: ordinals of committed stages, stable across reads, so a
  reconnect's ``Last-Event-ID`` names exactly what the client holds.
- **The ending.** ``turn_settled`` once the turn is over and its slot given back (under #1114's
  deferred settlement, after settlement): ``degradation``, ``model_calls``, ``budget`` and
  ``elapsed_ms`` read from the operation's ``turn_report`` (a key the report lacks reads as
  ``[]`` or null), with ``time_to_first_delivery_ms``. ``turn_incomplete {reason, delivered}``
  for a turn that ended without completing: a progressive turn closed ``incomplete`` (its
  ``incomplete`` entry's reason), one a control action discarded (``timeline_changed``), or an
  operation that failed (its error code) or was abandoned. A ``whole`` turn has no parts and
  ends with ``turn_settled`` once committed.
- **Wake-ups.** ``turn_gate.progress`` wakes a waiter of this process at each commit of the
  operation and at its end; a waiter also polls a cheap marker of the operation's row every
  ``POLL_S`` and re-reads the parts only when it moved, which is how another process's commits
  reach it. Postgres only (invariant 5): no broker and no ``LISTEN`` connection.

Every waiter (a stream or a long poll) counts against ``MAX_WAITERS`` per process (503
``too_many_waiters``). Nothing here logs; the events carry the viewpoint's own beats and ids,
codes and counts otherwise (invariant 3 concerns telemetry, which sees none of it).
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import AsyncGenerator, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.core import turn_gate
from epistrel.core.enums import (
    PROGRESSIVE_INCOMPLETE_STAGE,
    PROGRESSIVE_SPEAKER_STAGE,
    OperationStatus,
    StagedTurnStage,
)
from epistrel.core.errors import EpistrelError, InvalidRequest
from epistrel.core.history import HistoryItem, delivered_parts, story_player_view
from epistrel.core.operation_view import OperationNotFound
from epistrel.core.settings_schema import OMNISCIENT
from epistrel.core.tables import operations, stories
from epistrel.core.viewpoint import is_omniscient

SPEAKER_DELIVERED = "speaker_delivered"
TURN_SETTLED = "turn_settled"
TURN_INCOMPLETE = "turn_incomplete"
SETTLED_KEYS = ("degradation", "model_calls", "budget", "elapsed_ms")
"""The turn report's final counters ``turn_settled`` carries (ADR-236)."""
FIRST_DELIVERY = "time_to_first_delivery_ms"

POLL_S = 0.25
"""How often a waiter re-reads the operation's marker when nothing in this process woke it."""
KEEPALIVE_S = 15.0
"""How long a stream stays silent before it sends a comment line (proxies close idle ones)."""
MAX_STREAM_S = 600.0
"""How long one stream stays open; the client reconnects with ``Last-Event-ID`` after it."""
WAIT_MIN_S = 1
WAIT_MAX_S = 30
MAX_WAITERS = 200
TIMELINE_CHANGED = "timeline_changed"
ABANDONED = "abandoned"
FAILED = "failed"


class TooManyWaiters(EpistrelError):
    """This process already holds ``MAX_WAITERS`` delivery streams and long polls."""

    code = "too_many_waiters"
    http_status = 503


@dataclass(frozen=True, slots=True)
class Part:
    """One delivered part (``speaker_delivered``): its event id, the primary (``None``: the
    follow-up narrator's), its beats for the viewpoint, their assembly and the revision its
    stage committed."""

    id: int
    character_id: str | None
    beats: list[HistoryItem]
    message_part: str
    timeline_revision: int | None
    continues: bool = False
    """#1164 (ADR-258): the part is its primary's second, after its delivered lead."""


@dataclass(frozen=True, slots=True)
class Ending:
    """How the turn ended: ``turn_settled`` or ``turn_incomplete``, its id and its data."""

    id: int
    event: str
    data: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Delivery:
    """What the turn has delivered to the viewpoint so far, and its ending once it has one."""

    operation_id: str
    viewpoint: str
    progressive: bool
    parts: list[Part] = field(default_factory=list)
    ending: Ending | None = None

    @property
    def last_id(self) -> int:
        """The id of the last part delivered (0: none)."""
        return max((p.id for p in self.parts), default=0)


# -- reading -------------------------------------------------------------------------------------


async def _row(db: AsyncEngine, operation_id: str, *, report: bool = False) -> Any:
    columns = [
        operations.c.story_id,
        operations.c.status,
        operations.c.turn_stage,
        operations.c.stage_log,
        operations.c.timeline_revision,
        operations.c.viewpoint,
        operations.c.error_code,
        stories.c.in_flight_turn,
    ]
    if report:
        columns.append(operations.c.turn_report)
    async with db.connect() as conn:
        row = (
            await conn.execute(
                select(*columns)
                .select_from(operations.outerjoin(stories, stories.c.id == operations.c.story_id))
                .where(operations.c.operation_id == operation_id)
            )
        ).one_or_none()
    if row is None:
        raise OperationNotFound(
            f"operation {operation_id} does not exist", {"operation_id": operation_id}
        )
    return row


def _logged(stage_log: Any) -> list[Mapping[str, Any]]:
    return [e for e in (stage_log or []) if isinstance(e, Mapping)]


def _speakers(stage_log: Any) -> list[Mapping[str, Any]]:
    return [e for e in _logged(stage_log) if e.get("stage") == PROGRESSIVE_SPEAKER_STAGE]


def _marker(row: Any, operation_id: str) -> tuple[Any, ...]:
    """What moves when the turn delivers or ends: its status, stage, logged stages and whether
    it holds its story's slot."""
    return (
        str(row.status),
        None if row.turn_stage is None else str(row.turn_stage),
        len(_logged(row.stage_log)),
        row.in_flight_turn == operation_id,
    )


def _value(found: Any) -> str | None:
    return None if found is None else str(getattr(found, "value", found))


def _ending(row: Any, operation_id: str, speakers: Sequence[Mapping[str, Any]]) -> Ending | None:
    """The turn's ending (see the module docstring), ``None`` while it runs."""
    status, stage = _value(row.status), _value(row.turn_stage)
    # #1164: a first speaker's second stage (``continues``) is the same primary's, named once.
    delivered = [
        str(e["character_id"])
        for e in speakers
        if e.get("character_id") is not None and not e.get("continues")
    ]
    ending_id = len(speakers) + 2

    def incomplete(reason: str) -> Ending:
        return Ending(ending_id, TURN_INCOMPLETE, {"reason": reason, "delivered": delivered})

    if status in (OperationStatus.QUEUED.value, OperationStatus.IN_FLIGHT.value):
        return None
    if status == OperationStatus.FAILED.value:
        return incomplete(str(row.error_code or FAILED))
    if status != OperationStatus.COMMITTED.value:
        return incomplete(ABANDONED)
    if stage == StagedTurnStage.ABANDONED.value:
        entry = next(
            (e for e in _logged(row.stage_log) if e.get("stage") == PROGRESSIVE_INCOMPLETE_STAGE),
            None,
        )
        return incomplete(TIMELINE_CHANGED if entry is None else str(entry.get("status")))
    if stage is not None and stage != StagedTurnStage.COMPLETED.value:
        return None  # a stage is still to come
    if row.in_flight_turn == operation_id:
        return None  # completed, its settlement still holding the slot (#1114)
    return Ending(ending_id, TURN_SETTLED, {})


def _bounds(speakers: Sequence[Mapping[str, Any]], completed: bool) -> list[int | None]:
    """Each speaker stage's ``last_beat`` (non-decreasing), then ``None`` (every later beat:
    the follow-up's) once the turn completed."""
    found: list[int | None] = []
    low = 0
    for entry in speakers:
        last = entry.get("last_beat")
        low = max(low, int(last)) if isinstance(last, int) else low
        found.append(low)
    if completed:
        found.append(None)
    return found


async def read(db: AsyncEngine, operation_id: str, viewpoint: str | None) -> Delivery:
    """What the operation has delivered to ``viewpoint`` and its ending; 404 for an unknown
    operation. ``None`` (the read names none): a character turn's own output viewpoint, and
    nothing of an omniscient turn (see ``withheld``)."""
    row = await _row(db, operation_id)
    return await _read(db, operation_id, viewpoint, row)


def withheld(viewpoint: str | None, own: str | None) -> bool:
    """#1153 (ADR-244, FR-RESP-12: omniscient "is never a default"): whether a read naming
    ``viewpoint`` gets none of the parts of a turn produced for ``own``. A read naming no
    viewpoint of an omniscient turn (or one that recorded none) gets the turn's ending only,
    as ``GET /operations/{id}`` withholds a viewpoint-bound result from a read naming none;
    a character turn's parts go to such a read for its own viewpoint, as before."""
    return viewpoint is None and (own is None or is_omniscient(own))


async def _read(db: AsyncEngine, operation_id: str, viewpoint: str | None, row: Any) -> Delivery:
    own = _text(row.viewpoint)
    seen = str(viewpoint or own or OMNISCIENT)
    speakers = _speakers(row.stage_log)
    ending = _ending(row, operation_id, speakers)
    if ending is not None and ending.event == TURN_SETTLED:
        reported = await _row(db, operation_id, report=True)
        ending = Ending(ending.id, ending.event, settled_of(reported.turn_report))
    if not speakers or row.story_id is None:
        return Delivery(operation_id, seen, False, [], ending)
    if withheld(viewpoint, own):
        return Delivery(operation_id, seen, True, [], ending)
    completed = _value(row.turn_stage) == StagedTurnStage.COMPLETED.value
    bounds = _bounds(speakers, completed)
    view = await story_player_view(db, str(row.story_id))
    found = await delivered_parts(
        db, str(row.story_id), operation_id, seen, bounds, player_view=view
    )
    parts: list[Part] = []
    for index, delivered in enumerate(found):
        if not delivered.items:
            continue  # the viewpoint perceived nothing of it
        speaker = speakers[index] if index < len(speakers) else None
        parts.append(
            Part(
                id=index + 1,
                character_id=None if speaker is None else _text(speaker.get("character_id")),
                beats=delivered.items,
                message_part=delivered.text,
                timeline_revision=_revision(
                    row.timeline_revision if speaker is None else speaker.get("revision")
                ),
                continues=speaker is not None and bool(speaker.get("continues")),
            )
        )
    return Delivery(operation_id, seen, True, parts, ending)


def _text(found: Any) -> str | None:
    return None if found is None else str(found)


def _revision(found: Any) -> int | None:
    return int(found) if isinstance(found, int) else None


def settled_of(report: Any) -> dict[str, Any]:
    """``turn_settled``'s data from the turn report: the final ``degradation``,
    ``model_calls``, ``budget`` and ``elapsed_ms`` (#1114 writes them once settlement ends;
    before it, the completion's report has them), and the turn's time to first delivery. A key
    the report lacks reads as ``[]`` (a list) or null."""
    found = report if isinstance(report, Mapping) else {}
    return {
        "degradation": list(found.get("degradation") or []),
        "model_calls": list(found.get("model_calls") or []),
        "budget": found.get("budget"),
        "elapsed_ms": found.get("elapsed_ms"),
        FIRST_DELIVERY: found.get(FIRST_DELIVERY),
    }


# -- waiting -------------------------------------------------------------------------------------


class _Waiters:
    """How many delivery waiters this process holds (at most ``MAX_WAITERS``)."""

    def __init__(self) -> None:
        self.count = 0

    @contextlib.contextmanager
    def held(self) -> Iterator[None]:
        if self.count >= MAX_WAITERS:
            raise TooManyWaiters(
                "too many delivery streams and long polls are waiting", {"limit": MAX_WAITERS}
            )
        self.count += 1
        try:
            yield
        finally:
            self.count -= 1


waiters = _Waiters()


def check_wait(wait: int | None) -> None:
    """422 ``validation_error`` for a ``wait`` outside ``WAIT_MIN_S``..``WAIT_MAX_S``."""
    if wait is not None and not WAIT_MIN_S <= wait <= WAIT_MAX_S:
        raise InvalidRequest(
            f"wait must be {WAIT_MIN_S} to {WAIT_MAX_S} seconds", {"field": "query.wait"}
        )


def parse_last_event_id(value: str | None) -> int:
    """A ``Last-Event-ID`` as the id of the last event the client holds (0: none). A value
    that is not a non-negative integer is 422 ``validation_error``."""
    if value is None or not value.strip():
        return 0
    text = value.strip()
    if not text.isdigit() or len(text) > 9:
        raise InvalidRequest(
            "Last-Event-ID must be the id of an event of this stream",
            {"field": "header.Last-Event-ID"},
        )
    return int(text)


async def long_poll(
    db: AsyncEngine,
    operation_id: str,
    viewpoint: str | None,
    *,
    wait: int,
    since: int | None = None,
) -> Delivery:
    """Wait up to ``wait`` seconds until the turn delivers a part after the ``since``-th
    (default: the last delivered when the read began) or ends; then what it delivered."""
    check_wait(wait)
    with waiters.held():
        row = await _row(db, operation_id)
        found = await _read(db, operation_id, viewpoint, row)
        baseline = found.last_id if since is None else since
        marker = _marker(row, operation_id)
        deadline = time.monotonic() + wait
        while found.ending is None and found.last_id <= baseline:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            await turn_gate.progress.wait(operation_id, min(POLL_S, left))
            row = await _row(db, operation_id)
            if _marker(row, operation_id) != marker:
                marker = _marker(row, operation_id)
                found = await _read(db, operation_id, viewpoint, row)
        return found


@dataclass(frozen=True, slots=True)
class Event:
    """One server-sent event: ``id`` and ``event`` name with its ``data``; ``event`` ``None``
    is a keep-alive comment."""

    id: int | None
    event: str | None
    data: Any = None


async def stream(
    db: AsyncEngine, operation_id: str, viewpoint: str | None, *, after: int = 0
) -> AsyncGenerator[Event]:
    """The operation's delivery as events (see the module docstring): every part and the
    ending whose id is above ``after`` (a reconnect's ``Last-Event-ID``), as they commit; it
    ends after the ending, or after ``MAX_STREAM_S``. Every read is of committed storage."""
    with waiters.held():
        sent = after
        marker: tuple[Any, ...] | None = None
        quiet_since = time.monotonic()
        closes = quiet_since + MAX_STREAM_S
        while True:
            row = await _row(db, operation_id)
            if _marker(row, operation_id) != marker:
                marker = _marker(row, operation_id)
                found = await _read(db, operation_id, viewpoint, row)
                for part in found.parts:
                    if part.id > sent:
                        sent = part.id
                        quiet_since = time.monotonic()
                        yield Event(part.id, SPEAKER_DELIVERED, part)
                if found.ending is not None:
                    if found.ending.id > after:
                        yield Event(found.ending.id, found.ending.event, found.ending.data)
                    return
            now = time.monotonic()
            if now >= closes:
                return
            if now - quiet_since >= KEEPALIVE_S:
                quiet_since = now
                yield Event(None, None)
            await turn_gate.progress.wait(operation_id, POLL_S)


__all__ = [
    "FIRST_DELIVERY",
    "KEEPALIVE_S",
    "MAX_STREAM_S",
    "MAX_WAITERS",
    "POLL_S",
    "SETTLED_KEYS",
    "SPEAKER_DELIVERED",
    "TURN_INCOMPLETE",
    "TURN_SETTLED",
    "WAIT_MAX_S",
    "WAIT_MIN_S",
    "Delivery",
    "Ending",
    "Event",
    "Part",
    "TooManyWaiters",
    "check_wait",
    "long_poll",
    "parse_last_event_id",
    "read",
    "settled_of",
    "stream",
    "waiters",
    "withheld",
]
