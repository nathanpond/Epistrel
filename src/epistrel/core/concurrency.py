"""Optimistic concurrency: revisions, the Lite read set, and the commit decision (FR-CONC-1,2,4).

Every story-scoped ``Operation`` captures the story's ``timeline_revision`` as its
``base_revision`` when it begins. Work that generates (a turn) also captures a **read set**: a
dict of named SHA-256 hashes of its prompt inputs (``LiteReadSet``). Model calls run with no
lock held. At commit, under the story row lock, ``Operation.commit(decide=...)`` builds a
``RevalidationState`` and the synchronous ``decide`` returns the FR-CONC-4 outcome:

- revision unchanged → ``Commit``;
- a control action (truncate, untruncate, swap, regenerate) committed since the base →
  ``Abandon``: nothing is written and the caller gets 409 ``timeline_changed``;
- the read set was touched → ``Regenerate``: nothing is written, and the same operation
  (same id, new base) generates again, up to the story's ``regenerate_retry_budget``, then
  409 ``revision_conflict``;
- an interpretive setting the operation depends on changed since its capture (FR-CONC-16,
  #64; ``core.config_dependencies``) → ``ConfigRecheck``: nothing is written; the loop
  re-captures the configuration, re-runs the policy checks on the staged output outside the
  lock (``config_recheck``), and commits again if they pass, else regenerates — each round
  within the same ``regenerate_retry_budget``, then 409 ``revision_conflict``;
- otherwise → ``Rebase``: the deterministic re-checks run and the operation commits.

The order is abandon > regenerate > configuration re-check: a prospective change moves no
dependency, so it never reaches the re-check.

``run_with_revalidation`` drives that loop; the respond pipeline (#57) calls it.

A **structured** turn's read set (``KeyedReadSetSource``: ``core.readset.StructuredReadSet``,
#136) adds query keys to the Lite members: a change since the base that matches one touches it
too (FR-CONC-11,12), its rebase re-runs ``core.readset.REBASE_CHECKS``, and a configuration
re-check runs them as well, under the new configuration (FR-CONC-16, M4).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from epistrel.core import own_predicates, summary, turn_memo
from epistrel.core.enums import Membership, OperationKind, OperationStatus
from epistrel.core.errors import (
    ErasedSubjectReferenced,
    RevisionConflict,
    StoryNotFound,
    TimelineChanged,
)
from epistrel.core.tables import (
    characters,
    content_rating_versions,
    content_ratings,
    events,
    operations,
    stories,
    story_texts,
)

if TYPE_CHECKING:
    from epistrel.core.events.operation import Operation

ReadSet = dict[str, str]
"""Read-set member name → SHA-256 hex digest of the member's canonical JSON."""

READ_SET_MEMBERS: tuple[str, ...] = (
    "window",
    "segments",
    "pins",
    "instructions",
    "definitions",
    "guidance_text",
    "scenario_text",
    "director_notes",
    "time",
    "tracked_values",
    "author_facts",
    "author_direction",
)
"""The Lite read set (FR-CONC-4: the assembled prompt's inputs); a story created from a
scenario adds its two rendered blocks (``scenario_text``, ``director_notes``: each the block's
text, hashed; #122); the prompt-only clock and States add what their sections show (``time``,
``tracked_values``: #662, read by ``core.lite_context``, the prompt's own reader; empty unless
the story runs the Lite pipeline with that module on); #699 adds the author blocks
(``author_facts``: the ``directive_applied`` events on the active chain, ids and texts, a Lite
fact or a downgraded durable directive; ``author_direction``: the unconsumed nudges), so a fact
or a nudge landing while a turn generates makes it regenerate. Members are appended, never
reordered. Guardrail and policy sets are
not members: they belong to #64's configuration dependency set, which is re-checked. Neither is
the configuration (the generation settings, the window): a turn captures it at its start and
runs under it, so a change of the profile, the overrides or the defaults is prospective and
never touches a turn in flight (FR-CONC-15; #113 dropped M2's ``generation_settings``)."""


UNVERSIONED_MEMBERS: tuple[str, ...] = ("author_direction",)
"""#716: the Lite read-set members a write changes without moving the revision (a nudge,
#226: ``steer_queued`` moves none). A Lite turn compares them at its commit even when the
revision has not moved, so a nudge landing while the turn generates makes it regenerate
with the nudge (#244's Lite read set). A structured turn's read set is keyed and keeps #226's
rule: the nudge attaches to the next turn whose assembly starts after it."""


# -- outcomes ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Commit:
    """The revision is the one the operation read: commit as is."""

    name: str = "commit"


@dataclass(frozen=True, slots=True)
class Rebase:
    """The story moved but nothing the operation read changed; the re-checks passed."""

    name: str = "rebase"


ERASED_SUBJECT = "erased_subject_referenced"
"""``Regenerate.reason`` when a turn's output names a subject erased since its context was
built (#127's resurrection guard, ``core.erasure.guard``): it regenerates within the budget, then
the guard's 409 ``erased_subject_referenced`` is the answer."""


@dataclass(frozen=True, slots=True)
class Regenerate:
    """Something the operation read changed (or a re-check failed): generate again."""

    reason: str
    touched: tuple[str, ...] = ()
    name: str = "regenerate"


@dataclass(frozen=True, slots=True)
class Abandon:
    """A control action changed the timeline since the base: the result is no longer wanted."""

    control_operation_id: str | None
    name: str = "abandon"


@dataclass(frozen=True, slots=True)
class ConfigRecheck:
    """An interpretive setting the operation depends on changed (FR-CONC-16): re-check the
    staged output under the new configuration before committing."""

    changed: tuple[str, ...]
    name: str = "recheck"


Decision = Commit | Rebase | Regenerate | Abandon | ConfigRecheck


@dataclass(frozen=True, slots=True)
class RevalidationState:
    """What ``decide`` sees, read under the story lock inside the commit transaction."""

    attempt: int
    base_revision: int
    current_revision: int
    control_since_base: bool
    control_operation_id: str | None
    touched: tuple[str, ...]
    config_changed: tuple[str, ...] = ()
    """Dependency members whose value changed since the operation's capture (#64)."""

    @property
    def moved(self) -> bool:
        return self.current_revision != self.base_revision


Decide = Callable[[RevalidationState], Decision]
"""Synchronous by construction: it runs under the story row lock."""

Recheck = Callable[[], bool]
"""A deterministic re-check run at rebase (policy checks, #64/#68); ``False`` regenerates."""


def decide(state: RevalidationState, *, recheck: Recheck | None = None) -> Decision:
    """The FR-CONC-4 decision. Bind ``recheck`` with ``functools.partial`` to add re-checks."""
    if state.control_since_base:
        return Abandon(control_operation_id=state.control_operation_id)
    if not state.moved and not state.config_changed and not state.touched:
        return Commit()
    if state.touched:
        return Regenerate(reason="read_set_touched", touched=state.touched)
    if state.config_changed:
        return ConfigRecheck(changed=state.config_changed)
    if recheck is not None and not recheck():
        return Regenerate(reason="rebase_failed")
    return Rebase()


class RevalidationRequired(Exception):
    """Raised by ``Operation.commit(decide=...)`` for ``Regenerate``, ``Abandon`` and
    ``ConfigRecheck``.

    The commit transaction has rolled back (no event exists) and the attempt is recorded on
    ``operations.attempts``; the operation is still ``in_flight``.
    """

    def __init__(
        self, outcome: Regenerate | Abandon | ConfigRecheck, state: RevalidationState
    ) -> None:
        super().__init__(outcome.name)
        self.outcome = outcome
        self.state = state


class RebaseCheckFailed(Exception):
    """Raised by a turn's commit step whose deterministic check no longer holds against the
    state it is committing over (#187: a State effect a concurrent change made violate its
    bounds; never repaired inside the commit). ``Operation.commit`` turns it into a
    ``Regenerate`` (``rebase_failed``) within the turn's budget, as a failed ``REBASE_CHECKS``
    entry does; outside a revalidating turn it is the failure it is."""


def attempt_record(state: RevalidationState, outcome: Decision) -> dict[str, Any]:
    """One entry of ``operations.attempts`` (exposed by ``GET /operations/{id}``, #61)."""
    record: dict[str, Any] = {
        "attempt": state.attempt,
        "base_revision": state.base_revision,
        "current_revision": state.current_revision,
        "outcome": outcome.name,
    }
    if isinstance(outcome, Regenerate):
        record["reason"] = outcome.reason
        record["touched"] = list(outcome.touched)
    elif isinstance(outcome, Abandon):
        record["control_operation_id"] = outcome.control_operation_id
    elif isinstance(outcome, ConfigRecheck):
        record["config_changed"] = list(outcome.changed)
    return record


# -- the read set -----------------------------------------------------------------------------


def hash_member(value: Any) -> str:
    """SHA-256 of ``value``'s canonical JSON (sorted keys, no insignificant whitespace)."""
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def touched_members(base: Mapping[str, str], current: Mapping[str, str]) -> tuple[str, ...]:
    """The members whose hash differs (a member missing on either side counts as touched)."""
    return tuple(
        sorted(name for name in base.keys() | current.keys() if base.get(name) != current.get(name))
    )


class ReadSetSource(Protocol):
    """Computes an operation's read set from the database (at start and again under the lock)."""

    async def hashes(self, conn: AsyncConnection, story_id: str) -> ReadSet: ...


@runtime_checkable
class KeyedReadSetSource(ReadSetSource, Protocol):
    """A structured turn's read set (``core.readset.StructuredReadSet``, #136): the Lite members
    plus the query keys and retrieved rows of the current attempt, checked at commit against the
    change index (FR-CONC-11,12)."""

    keyed: bool
    rebased_to: int | None

    def start_attempt(self) -> None: ...

    def checkpoint(self) -> Callable[[], None]: ...

    def counts(self) -> dict[str, int]: ...

    def document(self, lite: ReadSet | None) -> dict[str, Any]: ...

    async def touched(
        self, conn: AsyncConnection, story_id: str, base_revision: int
    ) -> list[str]: ...


MemberLoader = Callable[[AsyncConnection, str, "LiteReadSet"], Awaitable[Any]]
"""Loads one member's JSON value for a story; hashed by ``hash_member``."""

_MEMBER_LOADERS: dict[str, MemberLoader] = {}


def register_read_set_member(name: str, loader: MemberLoader) -> None:
    """Set the loader of a Lite read-set member (#57/#60/#72 replace the M2 defaults)."""
    if name not in READ_SET_MEMBERS:
        raise ValueError(f"{name!r} is not a Lite read-set member")
    _MEMBER_LOADERS[name] = loader


def member_loader(name: str) -> MemberLoader:
    return _MEMBER_LOADERS[name]


@dataclass(frozen=True, slots=True)
class LiteReadSet:
    """The Lite read set of a story: one hash per member of ``READ_SET_MEMBERS``.

    ``window_turns`` bounds the verbatim window to the latest N active turns (``None``: all).
    ``before_turn`` (#662): a regenerate's turn, whose ``time`` is the clock as it started.
    The same object computes the base read set at start and the current one under the lock,
    so the rebase decision is a hash compare, not a re-read of the inputs.
    """

    window_turns: int | None = None
    before_turn: int | None = None

    async def values(self, conn: AsyncConnection, story_id: str) -> dict[str, Any]:
        return {
            name: await _MEMBER_LOADERS[name](conn, story_id, self) for name in READ_SET_MEMBERS
        }

    async def hashes(self, conn: AsyncConnection, story_id: str) -> ReadSet:
        return {
            name: hash_member(value) for name, value in (await self.values(conn, story_id)).items()
        }

    async def hashes_of(
        self, conn: AsyncConnection, story_id: str, names: Sequence[str]
    ) -> ReadSet:
        """The hashes of ``names`` only (#716: the unversioned members at an unmoved commit)."""
        return {
            name: hash_member(await _MEMBER_LOADERS[name](conn, story_id, self)) for name in names
        }


def _committed_active(story_id: str) -> Any:
    return and_(
        operations.c.story_id == story_id,
        operations.c.status == OperationStatus.COMMITTED.value,
        operations.c.membership == Membership.ACTIVE.value,
    )


async def _window(conn: AsyncConnection, story_id: str, spec: LiteReadSet) -> Any:
    """Operation id, position and membership of the active turns in the verbatim window."""
    query = (
        select(
            operations.c.operation_id,
            operations.c.narrative_turn,
            operations.c.turn_variant,
            operations.c.membership,
        )
        .where(_committed_active(story_id), operations.c.kind == OperationKind.TURN.value)
        .order_by(operations.c.narrative_turn.desc())
    )
    if spec.window_turns is not None:
        query = query.limit(spec.window_turns)
    return [list(row) for row in (await conn.execute(query)).all()]


async def _segments(conn: AsyncConnection, story_id: str, spec: LiteReadSet) -> Any:
    """The summary segments the prompt includes (#72, ``summary.included_segments``): segment
    id and the turns it covers, oldest first. The text is fixed per segment, so the id says it;
    the covered range also fixes where the verbatim window starts."""
    return [
        [s.segment_id, s.covers_from, s.covers_to]
        for s in await summary.read_included_segments(conn, story_id)
    ]


async def _payloads(conn: AsyncConnection, story_id: str, event_type: str) -> list[Any]:
    found = await conn.scalars(
        select(events.c.payload)
        .join(operations, operations.c.operation_id == events.c.operation_id)
        .where(
            events.c.story_id == story_id, events.c.type == event_type, _committed_active(story_id)
        )
        .order_by(events.c.seq)
    )
    return list(found)


async def _pins(conn: AsyncConnection, story_id: str, spec: LiteReadSet) -> Any:
    """The pinned memories' texts in order, from the ``story_texts`` projection (#60). Texts
    only: an item's id is not a prompt input, so only a text or order change touches it."""
    pinned = await conn.scalar(
        select(story_texts.c.pinned).where(story_texts.c.story_id == story_id)
    )
    return [item["text"] for item in pinned or ()]


async def _instructions(conn: AsyncConnection, story_id: str, spec: LiteReadSet) -> Any:
    """The custom instructions' text from the ``story_texts`` projection (#60)."""
    found = await conn.scalar(
        select(story_texts.c.custom_instructions).where(story_texts.c.story_id == story_id)
    )
    return found or ""


async def _definitions(conn: AsyncConnection, story_id: str, spec: LiteReadSet) -> Any:
    """The cast's definitions as the prompt renders them: ``[id, name, definition]`` in cast
    order, read from ``characters`` (#50; the cast is fixed at creation in M2)."""
    found = await conn.execute(
        select(characters.c.id, characters.c.name, characters.c.definition)
        .where(characters.c.story_id == story_id)
        .order_by(characters.c.ordinal)
    )
    return [list(row) for row in found.all()]


async def _guidance_text(conn: AsyncConnection, story_id: str, spec: LiteReadSet) -> Any:
    """The prompt guidance of the story's rating at its current version (FR-RATE-4, #48).

    The rating's own guidance only: guidance is never inherited (FR-RATE-2).
    """
    return await conn.scalar(
        select(content_rating_versions.c.prompt_guidance)
        .join(
            content_ratings,
            content_ratings.c.current_version_id == content_rating_versions.c.version_id,
        )
        .join(stories, stories.c.content_rating_id == content_ratings.c.id)
        .where(stories.c.id == story_id)
    )


async def _scenario_text(conn: AsyncConnection, story_id: str, spec: LiteReadSet) -> Any:
    """A scenario story's ``## Scenario`` block as the prompt renders it (#122)."""
    from epistrel.core.genesis.render import read_rendered

    return (await read_rendered(conn, story_id)).scenario_text


async def _director_notes(conn: AsyncConnection, story_id: str, spec: LiteReadSet) -> Any:
    """A scenario story's ``## Author notes (not facts)`` block as the prompt renders it."""
    from epistrel.core.genesis.render import read_rendered

    return (await read_rendered(conn, story_id)).director_notes


async def _time(conn: AsyncConnection, story_id: str, spec: LiteReadSet) -> Any:
    """The Lite prompt's ``## Time`` lines (#662), as ``core.lite_context`` reads them."""
    from epistrel.core.lite_context import lite_pipeline, read_lite_context

    if not await lite_pipeline(conn, story_id):
        return []
    found = await read_lite_context(conn, story_id, before_turn=spec.before_turn)
    return list(found.time_lines)


async def _tracked_values(conn: AsyncConnection, story_id: str, spec: LiteReadSet) -> Any:
    """The Lite prompt's ``## Tracked values`` lines (#662), as ``core.lite_context`` reads
    them."""
    from epistrel.core.lite_context import lite_pipeline, read_lite_context

    if not await lite_pipeline(conn, story_id):
        return []
    found = await read_lite_context(conn, story_id, before_turn=spec.before_turn)
    return list(found.tracked_values)


async def _author_facts(conn: AsyncConnection, story_id: str, spec: LiteReadSet) -> Any:
    """#699: the lasting author facts a Lite prompt carries (``directive_applied`` events on
    the active chain): ``[event id, text]`` in narrative order."""
    o, e = operations.c, events.c
    found = await conn.execute(
        select(e.id, e.payload)
        .join(operations, o.operation_id == e.operation_id)
        .where(e.story_id == story_id, e.type == "directive_applied", _committed_active(story_id))
        .order_by(o.narrative_turn, o.slot_k, e.seq)
    )
    return [[str(r.id), str(dict(r.payload or {}).get("text", ""))] for r in found]


async def _author_direction(conn: AsyncConnection, story_id: str, spec: LiteReadSet) -> Any:
    """#699: the unconsumed nudges (``steer_queued`` directives) the next prompt carries."""
    from epistrel.core.tables import directives

    d = directives.c
    found = await conn.execute(
        select(d.id)
        .where(
            d.story_id == story_id,
            d.disposition == "steer_queued",
            d.consumed_by_operation_id.is_(None),
        )
        .order_by(d.created_at, d.id)
    )
    return [str(r.id) for r in found]


for _name, _loader in (
    ("window", _window),
    ("segments", _segments),
    ("pins", _pins),
    ("instructions", _instructions),
    ("definitions", _definitions),
    ("guidance_text", _guidance_text),
    ("scenario_text", _scenario_text),
    ("director_notes", _director_notes),
    ("time", _time),
    ("tracked_values", _tracked_values),
    ("author_facts", _author_facts),
    ("author_direction", _author_direction),
):
    register_read_set_member(_name, _loader)


# -- the expected-revision precondition (FR-RESP-6) -------------------------------------------


async def check_expected_revision(
    db: AsyncEngine | AsyncConnection, story_id: str, expected: int | None
) -> int:
    """The story's current revision; 409 ``revision_conflict`` when ``expected`` differs.

    A start-time precondition only, checked before anything is written; ``None`` checks
    nothing but the story's existence.
    """
    query = select(stories.c.timeline_revision).where(stories.c.id == story_id)
    if isinstance(db, AsyncConnection):
        current = await db.scalar(query)
        if db.in_transaction():
            await db.rollback()
    else:
        async with db.connect() as conn:
            current = await conn.scalar(query)
    if current is None:
        raise StoryNotFound(f"story {story_id} does not exist", {"story_id": story_id})
    if expected is not None and expected != current:
        raise RevisionConflict(
            f"expected timeline revision {expected}, the story is at {current}",
            {"current_revision": int(current), "attempts": 0, "reason": "expected_revision"},
        )
    return int(current)


# -- the regenerate loop ----------------------------------------------------------------------

Begin = Callable[[AsyncConnection], Awaitable[Any]]
"""The read phase: reads the prompt inputs inside the operation's REPEATABLE READ snapshot."""

Generate = Callable[["Operation", Any], Awaitable[None]]
"""The model call(s): stages the operation's events from the inputs. Holds no lock."""

ConfigRecheckFn = Callable[["Operation", tuple[str, ...]], Awaitable[bool]]
"""``config_recheck(op, changed)``: the policy checks on ``op``'s staged output under the
configuration just re-captured (FR-CONC-16); ``False`` regenerates. Runs with no lock held."""


@dataclass
class RevalidationResult:
    """How ``run_with_revalidation`` ended: the committed operation and its attempts."""

    operation: Operation
    attempts: list[dict[str, Any]] = field(default_factory=list)


async def run_with_revalidation(
    op: Operation,
    *,
    begin: Begin,
    generate: Generate,
    decide: Decide = decide,
    budget: int | None = None,
    read_set: ReadSetSource | None = None,
    config_recheck: ConfigRecheckFn | None = None,
) -> RevalidationResult:
    """Begin ``op``, generate, and commit under FR-CONC-4/16, regenerating within ``budget``.

    ``budget`` defaults to the story's ``regenerate_retry_budget`` (read at start). Every
    attempt is the same operation (same id) with a new base. Raises ``TimelineChanged`` on
    ``Abandon`` and ``RevisionConflict`` once the budget is spent; either way the operation
    ends ``abandoned`` with no events. Any other failure marks it ``failed``.

    A ``ConfigRecheck`` (FR-CONC-16) re-captures the configuration and runs ``config_recheck``
    on the staged output with no lock held (none given: nothing to re-check, it passes); a
    pass commits again without generating, a failure regenerates. The regenerated output is
    checked by ``generate`` itself, which reads the configuration as it then is (the Lite turn's
    output gate, #68), so no reply produced after a tightening commits unchecked and none is
    checked twice. Up to ``budget + 1`` re-check rounds run (one always may) and regenerations
    spend ``budget``; past either bound the call is 409 ``revision_conflict``. #1113: a
    ``RevalidationRequired`` that ``generate`` raises (a progressive turn's speaker stage the
    revalidation refused; ``generate`` re-checks a ``ConfigRecheck`` itself) is decided the same
    way, so a ``Regenerate`` restarts it and an ``Abandon`` ends it.
    """
    op.use_read_set(read_set if read_set is not None else LiteReadSet())
    inputs = await op.begin(read=begin)
    limit = budget if budget is not None else op.story_settings.regenerate_retry_budget
    regenerations = 0
    rechecks = 0
    generate_next = True

    async def conflict(current_revision: int, reason: str) -> RevisionConflict:
        await op.abandon()
        return RevisionConflict(
            "the story kept changing under the turn; regeneration budget spent",
            {"current_revision": current_revision, "attempts": len(op.attempts), "reason": reason},
        )

    try:
        while True:
            try:
                if generate_next:
                    with own_predicates.recording(op.own_predicates):
                        # #1113: a progressive turn commits its speaker stages inside generate
                        # (``Operation.reopen`` between them); a stage the revalidation refused
                        # is decided here like the last commit's (``generate`` then starts again
                        # from that stage).
                        await generate(op, inputs)
                generate_next = True
                await op.commit(decide=decide)
            except RevalidationRequired as signal:
                # #619: the story moved under the turn: its per-turn memo reads it again.
                turn_memo.clear()
                outcome, state = signal.outcome, signal.state
                if isinstance(outcome, Abandon):
                    await op.abandon()
                    raise TimelineChanged(
                        "a control action changed the timeline while the turn was generating",
                        {
                            "current_revision": state.current_revision,
                            "control_operation_id": outcome.control_operation_id,
                        },
                    ) from None
                if isinstance(outcome, ConfigRecheck):
                    if rechecks > limit:
                        raise await conflict(state.current_revision, "config_changed") from None
                    rechecks += 1
                    await op.recapture_config()
                    with own_predicates.recording(op.own_predicates):
                        passed = (
                            True
                            if config_recheck is None
                            else await config_recheck(op, outcome.changed)
                        )
                        if passed and isinstance(op.read_set_source, KeyedReadSetSource):
                            # A structured turn's verification and permission checks re-run
                            # under the new configuration too (FR-CONC-16, M4; #136).
                            passed = await op.rebase_recheck()
                    op.attempts[-1]["recheck"] = "passed" if passed else "failed"
                    if passed:
                        generate_next = False
                        continue
                    reason = "rebase_failed"
                else:
                    reason = outcome.reason
                if regenerations >= limit:
                    refusal = signal.__cause__
                    if reason == ERASED_SUBJECT and isinstance(refusal, ErasedSubjectReferenced):
                        # The output keeps naming an erased subject: the guard's refusal.
                        await op.abandon()
                        raise refusal from None
                    raise await conflict(state.current_revision, reason) from None
                regenerations += 1
                inputs = await op.restart(read=begin)
                continue
            return RevalidationResult(operation=op, attempts=list(op.attempts))
    except RevisionConflict:
        # A structured turn whose read set outgrew ``readset_max_keys`` (#136): a conflict,
        # not a failure.
        if op.in_flight:
            await op.abandon()
        raise
    except BaseException as exc:
        if op.in_flight:
            await op.fail(exc)
        raise
