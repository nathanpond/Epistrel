"""Restatements: a committed turn's claims that repeated canon about an object (FR-VERIFY-16;
ADR-255; #1160).

A claim that only repeats canon (verdict ``supported``) writes no fact, yet it mentions the
object as surely as a new fact does, so it restarts the object's lapse window
(``core.resolution.lapse``). The record of it is the turn's own: each committed turn's
``turn_report`` lists its verdicts (``verify`` and ``verify_follow_up``), and a ``supported``
verdict's ``evidence_ids`` are the propositions it matched, which name the object. No new table.

The read follows the timeline: only ``active`` committed ``turn`` operations count, so a
truncated or swapped-out turn (``dormant``, ``discarded``) drops its restatements, and a fork
carries its copied operations with their ids remapped (``core.fork``). Reached only through
``KeyedLookup.restatements``, which records each row in the turn's read set. Ids only: no story
text is read or logged (invariant 3).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import Text, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncConnection

from epistrel.core import membership

VERDICT_SECTIONS: tuple[str, ...] = ("verify", "verify_follow_up")
"""The ``turn_report`` sections that list a turn's verdicts (the orchestrator's
``eval_hooks.VERDICT_SECTIONS``; Core does not import the orchestrator)."""

RESTATING_KINDS: tuple[str, ...] = ("supported",)
"""The verdict kinds that restate canon: their evidence is the matched proposition itself."""


@dataclass(frozen=True, slots=True)
class Restatement:
    """One active committed turn whose verdicts restated canon naming ``names``."""

    operation_id: str
    narrative_turn: int
    version: str
    """What the row's membership rests on (a read-set version: a truncation or swap since
    changes it)."""
    names: tuple[str, ...]


_QUERY = text(
    "SELECT o.operation_id, o.narrative_turn, o.membership, o.membership_tx, o.committed_at, "
    "p.subject_id, p.object_id, p.object_set "
    "FROM operations o "
    "CROSS JOIN LATERAL jsonb_array_elements("
    "CASE WHEN jsonb_typeof(o.turn_report->'verify'->'verdicts') = 'array' "
    "THEN o.turn_report->'verify'->'verdicts' ELSE '[]'::jsonb END || "
    "CASE WHEN jsonb_typeof(o.turn_report->'verify_follow_up'->'verdicts') = 'array' "
    "THEN o.turn_report->'verify_follow_up'->'verdicts' ELSE '[]'::jsonb END"
    ") AS v(verdict) "
    "CROSS JOIN LATERAL jsonb_array_elements_text("
    "CASE WHEN jsonb_typeof(v.verdict->'evidence_ids') = 'array' "
    "THEN v.verdict->'evidence_ids' ELSE '[]'::jsonb END) AS e(pid) "
    "JOIN propositions p ON p.id = e.pid "
    "WHERE o.story_id = :story AND o.kind = 'turn' AND o.status = 'committed' "
    "AND o.narrative_turn >= :since AND o.narrative_turn < :turn "
    "AND v.verdict->>'kind' = ANY(:kinds) "
    "AND (p.subject_id = ANY(:ids) OR p.object_id = ANY(:ids) OR p.object_set ?| :ids) "
    "ORDER BY o.narrative_turn, o.operation_id"
).bindparams(
    bindparam("ids", type_=ARRAY(Text)),
    bindparam("kinds", type_=ARRAY(Text)),
)


async def restatements(
    conn: AsyncConnection,
    story_id: str,
    entity_ids: Sequence[str],
    *,
    before_turn: int,
    since_turn: int = 0,
) -> list[Restatement]:
    """The active committed turns from ``since_turn`` up to (not including) ``before_turn``
    whose ``supported`` verdicts cite a proposition naming one of ``entity_ids`` (its subject,
    object or a set member): one statement, one entry per turn, in turn order. ``since_turn``
    bounds the scan (a turn before it cannot move a lapse decision; ``core.resolution.lapse``)."""
    if not entity_ids:
        return []
    wanted = sorted(set(entity_ids))
    keep = set(wanted)
    rows = await conn.execute(
        _QUERY,
        {
            "story": story_id,
            "turn": before_turn,
            "since": since_turn,
            "ids": wanted,
            "kinds": list(RESTATING_KINDS),
        },
    )
    by_op: dict[str, tuple[int, str, set[str]]] = {}
    for row in rows:
        if not membership.row_active(row.operation_id, row.membership):
            continue  # a truncated or swapped-out turn (read through the helper, #130)
        named = {str(row.subject_id)}
        if row.object_id is not None:
            named.add(str(row.object_id))
        named.update(str(m) for m in row.object_set or ())
        stamp = row.membership_tx or row.committed_at
        entry = by_op.setdefault(
            str(row.operation_id),
            (int(row.narrative_turn), "" if stamp is None else stamp.isoformat(), set()),
        )
        entry[2].update(named & keep)
    return [
        Restatement(op, turn, version, tuple(sorted(names)))
        for op, (turn, version, names) in sorted(by_op.items(), key=lambda kv: (kv[1][0], kv[0]))
    ]


__all__ = ["RESTATING_KINDS", "VERDICT_SECTIONS", "Restatement", "restatements"]
