"""Idempotent mutating requests: keys, request hashes, the result window and tombstones
(FR-CONC-6, NFR-REL-4, FR-RESP-6; #61).

Every mutating Engine call runs as one ``IdempotentCall`` under an ``Idempotency-Key`` (the
caller's, or a server-generated ULID: the key is optional everywhere). The call:

1. **claims** the key after the call's cheap prechecks: an ``in_flight`` row in
   ``idempotency_keys`` written in its own short transaction, with the request hash, an
   ``owner_token`` and a lease the running call renews. When the key already exists:

   - a different request hash is 409 ``idempotency_conflict`` (nothing written), unless a
     story-scope erasure of the key's story committed after the original: it changed what the
     hash resolved (a turn's cast), so a retry of the same request gets the reference
     (``ReferenceReplay``, #365). "The same request" is judged by ``sent_hash``, the hash of the
     request as sent, before anything was resolved (#375): a different one is still 409. A key
     written before ``sent_hash`` existed (null) cannot show it is the same request, so it is
     409 too (#389, the owner's decision);
   - ``done`` within the result window replays the stored result (``Replayed``), never
     re-executing; after it (or once #71's sweep purged the result) the retry gets a reference
     to the original operation (``ReferenceReplay``), never a re-execution;
   - ``in_flight`` waits for the original (polling the row, 50 ms backing off to 250 ms) up to
     the turn deadline + 5 s, then 503 ``original_in_flight_timeout``. A dead original (its
     lease expired) is taken over under a new ``owner_token`` and re-executed — unless its
     operation already committed, in which case the retry gets the reference. #213
     (FR-EXT-17): a ``respond`` whose committed operation is a staged turn still open (short of
     its completion, or completed with no response stored: ``staged_open``) is taken over too,
     and the retry raises ``StagedOriginal``: the Engine resumes the turn from its last
     committed stage and answers its finished response, never a second turn.

2. **binds** its operation inside the operation's commit transaction (``Operation`` calls
   ``bind``; configuration writes call ``bind_configuration`` with the ``control``
   operation ``config_changes`` records for them). A late original whose token was taken over
   is refused there, so a key never maps to two committed operations. A call may store its
   result in the same transaction (``result_in_commit``: the Lite turn does).

3. **finishes**: ``done`` with the result ``{status, body}`` and ``expires_at`` (the result
   window in force when the call started, ``idempotency_result_window`` hours). A failure
   (any error) deletes the row, so the key is free for a retry: failures are never stored.
   A failure after the operation committed leaves a tombstone, except (#213) under a staged
   turn still open: the key stays ``in_flight`` with its lease ended, so a retry resumes it.

The request hash covers the operation name, the validated request (the model dump, defaults
filled, keys sorted), the path ids, the acting character, the *resolved* output viewpoint and
the expected revision; never the principal. A replay therefore answers before the
expected-revision check (#44's order), and a key reused for another viewpoint conflicts
(FR-RESP-12).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from types import SimpleNamespace
from typing import Any

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from epistrel.core import clock
from epistrel.core.enums import (
    PROGRESSIVE_INCOMPLETE_STAGE,
    UNFINISHED_TURN_STAGES,
    OperationStatus,
    StagedTurnStage,
)
from epistrel.core.erasure.index import drop_many, index_records
from epistrel.core.erasure.records import idempotency_id, idempotency_record
from epistrel.core.errors import IdempotencyConflict, InvalidRequest, OriginalInFlightTimeout
from epistrel.core.ids import random_ulid
from epistrel.core.settings_schema import IdempotencySettings
from epistrel.core.tables import (
    deployment_state,
    erasure_ledger,
    idempotency_keys,
    operations,
)
from epistrel.core.tables.deployment import DEPLOYMENT_ROW_ID

logger = logging.getLogger(__name__)

IDEMPOTENCY_HEADER = "Idempotency-Key"
IDEMPOTENT_REPLAY_HEADER = "Idempotent-Replay"

KEY_MAX = 255
KEY_PATTERN = re.compile(r"[A-Za-z0-9._:-]{1,255}")
"""A key: 1 to 255 of ``A-Z a-z 0-9 . _ : -`` (anything else is 422)."""

DEPLOYMENT_SCOPE_ID = "deployment"
"""``scope_id`` of every deployment-scoped key."""

QUEUE_OWNER_PREFIX = "queue:"
"""An ``owner_token`` naming a queued turn (``queue:<operation id>``, #63)."""

LEASE_S = 60.0
"""How long a claim lives without renewal; the running call renews it every third of it."""
POLL_FIRST_S = 0.05
POLL_MAX_S = 0.25
WAIT_SLACK_S = 5.0
"""A duplicate waits for the original up to the turn deadline plus this."""

OPERATIONS_PATH = "/operations/{}"


class Scope(StrEnum):
    STORY = "story"
    DEPLOYMENT = "deployment"


class KeyStatus(StrEnum):
    IN_FLIGHT = "in_flight"
    DONE = "done"


def validate_key(key: str, *, field: str = f"headers.{IDEMPOTENCY_HEADER}") -> str:
    """``key`` when it follows the key rule; else 422 ``validation_error`` at ``field``."""
    if not KEY_PATTERN.fullmatch(key):
        raise InvalidRequest(
            f"{IDEMPOTENCY_HEADER} must be 1 to {KEY_MAX} characters of A-Z, a-z, 0-9, '.', "
            "'_', ':' or '-'",
            {"field": field},
        )
    return key


def canonical(value: Any) -> str:
    """Canonical JSON: sorted keys, no whitespace, UTF-8 kept."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def request_hash(operation: str, material: Mapping[str, Any]) -> str:
    """SHA-256 of the operation name and the request material, as canonical JSON."""
    return hashlib.sha256(
        canonical({"operation": operation, "request": material}).encode()
    ).hexdigest()


# -- settings ------------------------------------------------------------------------------------


def idempotency_settings(document: Mapping[str, Any] | None) -> IdempotencySettings:
    """The result window in a ``deployment_state.settings`` document; an invalid stored value
    falls back to the default (a warning names only the key)."""
    values = {k: v for k, v in (document or {}).items() if k in IdempotencySettings.model_fields}
    try:
        return IdempotencySettings.model_validate(values)
    except ValidationError:
        logger.warning("invalid idempotency settings %s; using the defaults", sorted(values))
        return IdempotencySettings()


async def read_idempotency_settings(db: AsyncEngine | AsyncConnection) -> IdempotencySettings:
    query = select(deployment_state.c.settings).where(deployment_state.c.id == DEPLOYMENT_ROW_ID)
    if isinstance(db, AsyncConnection):
        return idempotency_settings(await db.scalar(query))
    async with db.connect() as conn:
        return idempotency_settings(await conn.scalar(query))


# -- results ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StoredResult:
    """What a key keeps for the result window: the response status and body."""

    status: int
    body: Any

    def to_json(self) -> dict[str, Any]:
        return {"status": self.status, "body": self.body}

    @classmethod
    def from_json(cls, value: Mapping[str, Any]) -> StoredResult:
        return cls(status=int(value["status"]), body=value["body"])


class Replayed(Exception):
    """Internal: the key's stored result answers this call (``IdempotentCall.claim``)."""

    def __init__(self, stored: StoredResult) -> None:
        super().__init__("replayed")
        self.stored = stored


class QueuedOriginal(Exception):
    """Internal: the key's original request waits in its story's turn queue (#63); the retry
    waits for that queued turn too (and is answered 202 like it when the wait runs out)."""

    def __init__(self, operation_id: str) -> None:
        super().__init__(f"queued as {operation_id}")
        self.operation_id = operation_id


class StagedOriginal(Exception):
    """#213 (FR-EXT-17): the key's original request committed a staged turn that is still open
    (``staged_open``) and is no longer run by anyone (its lease lapsed): this call took the key
    over and resumes the turn (the Engine calls ``orchestrator.structured.staged``), storing its
    finished response under the key."""

    def __init__(self, operation_id: str) -> None:
        super().__init__(f"staged turn {operation_id} resumes")
        self.operation_id = operation_id


STAGED_OPERATIONS = frozenset({"respond"})
"""The Engine calls whose committed operation may be a staged turn (#212) a retry resumes."""
RESPONSE_STAGE = "response"
"""The staged turn's last ``stage_log`` entry: its response stored (#212's stage 5)."""


async def staged_open(conn: AsyncConnection, operation_id: str) -> bool:
    """#213: whether ``operation_id`` is a committed staged turn short of its completion, or
    completed with no response stored yet (no ``response`` stage logged); #1113: or a
    progressive turn that ended incomplete with no response stored yet (a retry answers what
    its stages committed)."""
    row = (
        await conn.execute(
            select(operations.c.turn_stage, operations.c.stage_log).where(
                operations.c.operation_id == operation_id,
                operations.c.status == OperationStatus.COMMITTED.value,
                operations.c.turn_stage.is_not(None),
            )
        )
    ).one_or_none()
    if row is None:
        return False
    stage = StagedTurnStage(row.turn_stage)
    if stage in UNFINISHED_TURN_STAGES:
        return True
    logged = row.stage_log or []
    ended = stage is StagedTurnStage.ABANDONED and any(
        isinstance(e, Mapping) and e.get("stage") == PROGRESSIVE_INCOMPLETE_STAGE for e in logged
    )
    return (stage is StagedTurnStage.COMPLETED or ended) and not any(
        isinstance(e, Mapping) and e.get("stage") == RESPONSE_STAGE for e in logged
    )


class ReferenceReplay(Exception):
    """A retry after the result window (or after the original's result was lost): the original
    request completed and is **not** re-executed (FR-CONC-6, NFR-REL-4). REST answers 200
    ``{operation_id, reference, <revision field>, idempotency_key}`` with
    ``Idempotent-Replay: true``; the library raises this, because the call's own result type
    cannot hold a reference. ``reference`` is ``/operations/{id}`` (``None`` when the original
    changed nothing and so recorded no operation)."""

    def __init__(
        self,
        *,
        key: str,
        operation_id: str | None,
        revision: int | None,
        revision_field: str,
    ) -> None:
        super().__init__(f"the request under this key already completed ({operation_id})")
        self.key = key
        self.operation_id = operation_id
        self.reference = OPERATIONS_PATH.format(operation_id) if operation_id else None
        self.revision = revision
        self.revision_field = revision_field

    def body(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "reference": self.reference,
            self.revision_field: self.revision,
            "idempotency_key": self.key,
        }


def jsonb_ordered(value: Any) -> Any:
    """#614: ``value`` (JSON data) with every object's keys in the order Postgres JSONB keeps
    them (shorter keys first, then bytewise), so a result read back from ``idempotency_keys``
    has the order it was stored with and a replay's body is byte-identical to the original."""
    if isinstance(value, dict):
        ordered = sorted(value, key=lambda k: (len(str(k).encode()), str(k).encode()))
        return {k: jsonb_ordered(value[k]) for k in ordered}
    if isinstance(value, list):
        return [jsonb_ordered(v) for v in value]
    return value


def mark_replayed[T](value: T) -> T:
    """``value`` with ``replayed=True`` (every mutating result dataclass has the field)."""
    if (
        dataclasses.is_dataclass(value)
        and not isinstance(value, type)
        and any(f.name == "replayed" for f in dataclasses.fields(value))
    ):
        return dataclasses.replace(value, replayed=True)
    return value


def revision_of(value: Any) -> int | None:
    for name in ("timeline_revision", "config_revision"):
        found = getattr(value, name, None)
        if isinstance(found, int):
            return found
    return None


@dataclass(frozen=True, slots=True)
class ResultCodec[T]:
    """How one Engine method's result is stored and replayed: its type (``TypeAdapter``), the
    REST status it answers with, and how a replay is marked (``replayed=True``)."""

    adapter: TypeAdapter[T]
    status: Callable[[T], int] = lambda _: 200
    mark: Callable[[T], T] = mark_replayed
    revision_field: str = "timeline_revision"

    @classmethod
    def of(
        cls,
        type_: Any,
        *,
        status: Callable[[T], int] | int = 200,
        mark: Callable[[T], T] = mark_replayed,
        revision_field: str = "timeline_revision",
    ) -> ResultCodec[T]:
        fixed = status
        status_of: Callable[[T], int] = (lambda _: fixed) if isinstance(fixed, int) else fixed
        return cls(TypeAdapter(type_), status_of, mark, revision_field)

    def store(self, value: T) -> StoredResult:
        return StoredResult(
            self.status(value), jsonb_ordered(self.adapter.dump_python(value, mode="json"))
        )

    def settle(self, value: T) -> T:
        """#614: ``value`` as its replay reads it back (stored and loaded, unmarked): a keyed
        call answers this, so the original and the replay answer the same bytes."""
        return self.adapter.validate_python(self.store(value).body)

    def load(self, stored: StoredResult) -> T:
        return self.mark(self.adapter.validate_python(stored.body))


ResultInCommit = Callable[[AsyncConnection, Any], Awaitable[Any]]
"""``build(conn, operation) -> result``: the call's result, built inside the commit
transaction of its operation so ``done`` and the result commit with it."""


# -- the call ----------------------------------------------------------------------------------

_CURRENT: ContextVar[IdempotentCall | None] = ContextVar("epistrel_idempotent_call", default=None)


def current_call() -> IdempotentCall | None:
    """The idempotent call this task runs under, if any."""
    return _CURRENT.get()


@contextlib.contextmanager
def calling(call: IdempotentCall) -> Iterator[IdempotentCall]:
    token = _CURRENT.set(call)
    try:
        yield call
    finally:
        _CURRENT.reset(token)


@contextlib.contextmanager
def detached() -> Iterator[None]:
    """Run work that commits operations of its own (#145's auto-quarantine, inside a turn) under
    no idempotent call: they never bind the request's key, so the key keeps the turn's
    operation and its stored result (#150)."""
    token = _CURRENT.set(None)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def waiting_on_original(call: IdempotentCall) -> None:
    """Called each time ``claim`` finds the key's original in flight under its lease and is
    about to wait for it. A no-op: tests replace it to prove a duplicate really waited (#609),
    since a duplicate arriving after the original finished replays the same answer."""


class IdempotentCall:
    """One mutating request under its key; see the module docstring."""

    def __init__(
        self,
        db: AsyncEngine,
        *,
        scope: Scope,
        scope_id: str,
        key: str,
        operation: str,
        principal: str,
        codec: ResultCodec[Any],
        wait_s: float,
    ) -> None:
        self.db = db
        self.scope = scope
        self.scope_id = scope_id
        self.key = key
        self.operation = operation
        self.principal = principal
        self.codec = codec
        self.wait_s = wait_s
        self.request_hash: str | None = None
        self.sent_hash: str | None = None
        self.token = random_ulid()
        self.claimed = False
        self.window = IdempotencySettings()
        self._result_in_commit: ResultInCommit | None = None
        self._result_kept = False
        self.committed_value: Any = None
        self.stored_in_commit = False
        self._renewal: asyncio.Task[None] | None = None

    @property
    def result_in_commit(self) -> ResultInCommit | None:
        """What the committing operation stores as the call's result in its transaction (the
        Lite and structured turns'), ``None`` when the call stores its own at ``finish``."""
        return self._result_in_commit

    @result_in_commit.setter
    def result_in_commit(self, value: ResultInCommit | None) -> None:
        if not self._result_kept:
            self._result_in_commit = value

    @contextlib.contextmanager
    def keeping_result(self) -> Iterator[None]:
        """#718: a turn played inside another call (a ``directed_resolution`` session's apply
        plays its regeneration) binds its operation to the key, but the result stored is the
        outer call's, at ``finish``: the turn's ``result_in_commit`` is ignored meanwhile."""
        kept, self._result_kept = self._result_kept, True
        self._result_in_commit = None
        try:
            yield
        finally:
            self._result_kept = kept

    # -- claim ----------------------------------------------------------------------------

    def _where(self) -> Any:
        return (
            (idempotency_keys.c.scope == self.scope.value)
            & (idempotency_keys.c.scope_id == self.scope_id)
            & (idempotency_keys.c.key == self.key)
        )

    async def claim(
        self, material: Mapping[str, Any], *, sent: Mapping[str, Any] | None = None
    ) -> None:
        """Take the key for this request, or answer from it (``Replayed``/``ReferenceReplay``),
        or refuse (409), or wait for the original (then 503); see the module docstring.
        ``sent`` is the request as the client sent it, when ``material`` holds what was
        resolved from it (respond's cast and viewpoint); otherwise the two are the same."""
        if self.claimed:
            raise RuntimeError(f"key {self.key} is already claimed by this call")
        self.request_hash = request_hash(self.operation, material)
        self.sent_hash = self.request_hash if sent is None else request_hash(self.operation, sent)
        deadline = time.monotonic() + self.wait_s
        delay = POLL_FIRST_S
        while True:
            inserted, row = await self._insert_or_read()
            if inserted:
                self.claimed = True
                self._renewal = asyncio.create_task(self._renew())
                return
            if row is None:  # released between the insert and the read: try again
                continue
            if row.request_hash != self.request_hash:
                if (
                    row.status == KeyStatus.DONE.value
                    and row.sent_hash == self.sent_hash
                    and await self._erased_since(row)
                ):
                    self._answer_reference(row)
                raise IdempotencyConflict(
                    "this Idempotency-Key was used for a different request",
                    {"reason": "request_hash"},
                )
            if row.status == KeyStatus.DONE.value:
                self._answer(row)
            if row.owner_token.startswith(QUEUE_OWNER_PREFIX):
                # Owned by the queue, not by a process: no lease applies.
                raise QueuedOriginal(row.owner_token.removeprefix(QUEUE_OWNER_PREFIX))
            if row.lease_until <= clock.now():
                if row.operation_id is not None and await self._resumes(row.operation_id):
                    # #213: a staged turn still open is resumed by this retry, never re-run.
                    if await self._take_over(row.owner_token, bound=row.operation_id):
                        self.claimed = True
                        self._renewal = asyncio.create_task(self._renew())
                        raise StagedOriginal(str(row.operation_id))
                    continue
                if row.operation_id is not None:
                    await self._settle_dead(row)
                    self._answer_reference(row)
                if await self._take_over(row.owner_token):
                    self.claimed = True
                    self._renewal = asyncio.create_task(self._renew())
                    return
                continue
            if time.monotonic() >= deadline:
                raise OriginalInFlightTimeout(
                    "the original request under this Idempotency-Key is still running",
                    {"operation_id": row.operation_id or await self._running_operation()},
                )
            waiting_on_original(self)
            await asyncio.sleep(delay)
            delay = min(delay * 2, POLL_MAX_S)

    async def _insert_or_read(self) -> tuple[bool, Any]:
        """``(True, None)`` when this call inserted the ``in_flight`` row; else ``(False, the
        existing row)`` (``None`` if it vanished meanwhile)."""
        now = clock.now()
        async with self.db.begin() as conn:
            self.window = await read_idempotency_settings(conn)
            inserted = await conn.scalar(
                pg_insert(idempotency_keys)
                .values(
                    scope=self.scope.value,
                    scope_id=self.scope_id,
                    key=self.key,
                    request_hash=self.request_hash,
                    sent_hash=self.sent_hash,
                    status=KeyStatus.IN_FLIGHT.value,
                    owner_token=self.token,
                    lease_until=now + timedelta(seconds=LEASE_S),
                )
                .on_conflict_do_nothing()
                .returning(idempotency_keys.c.key)
            )
            if inserted is not None:
                return True, None
            found = await conn.execute(select(idempotency_keys).where(self._where()))
            return False, found.one_or_none()

    async def _erased_since(self, row: Any) -> bool:
        """Whether a story-scope erasure of this key's story committed after its original
        (#365). The hash covers the *resolved* request (a turn's cast and viewpoint), which the
        erasure changed, so a replay of the same request as sent (``sent_hash``, #375) gets the
        reference, as a purged result does (#124), never a re-execution."""
        if self.scope is not Scope.STORY:
            return False
        el, op = erasure_ledger.c, operations.c
        query = (
            select(el.id)
            .join(operations, op.operation_id == el.operation_id)
            .where(el.scope == Scope.STORY.value, el.story_ref == self.scope_id)
            .where(op.story_id == self.scope_id)
            .limit(1)
        )
        if row.revision is not None:
            query = query.where(op.timeline_revision > row.revision)
        async with self.db.connect() as conn:
            return await conn.scalar(query) is not None

    def _answer(self, row: Any) -> None:
        if row.result is not None and row.expires_at is not None and row.expires_at > clock.now():
            raise Replayed(StoredResult.from_json(row.result))
        self._answer_reference(row)

    def _answer_reference(self, row: Any) -> None:
        raise ReferenceReplay(
            key=self.key,
            operation_id=row.operation_id,
            revision=row.revision,
            revision_field=self.codec.revision_field,
        )

    async def _resumes(self, operation_id: str) -> bool:
        """#213: whether a retry of this call resumes ``operation_id`` (a staged turn still
        open) rather than answering its reference."""
        if self.operation not in STAGED_OPERATIONS:
            return False
        async with self.db.connect() as conn:
            return await staged_open(conn, operation_id)

    async def _take_over(self, dead_token: str, *, bound: str | None = None) -> bool:
        """Replace a dead original's claim (lease expired, nothing committed; #213: or its
        committed staged turn ``bound``, still open) with ours."""
        now = clock.now()
        operation = (
            idempotency_keys.c.operation_id.is_(None)
            if bound is None
            else idempotency_keys.c.operation_id == bound
        )
        async with self.db.begin() as conn:
            taken = await conn.scalar(
                update(idempotency_keys)
                .where(
                    self._where(),
                    idempotency_keys.c.owner_token == dead_token,
                    idempotency_keys.c.status == KeyStatus.IN_FLIGHT.value,
                    operation,
                    idempotency_keys.c.lease_until <= now,
                )
                .values(owner_token=self.token, lease_until=now + timedelta(seconds=LEASE_S))
                .returning(idempotency_keys.c.key)
            )
        if taken is not None:
            logger.info("idempotency key taken over from a dead original (%s)", self.operation)
        return taken is not None

    async def _settle_dead(self, row: Any) -> None:
        """A dead original committed but never stored its result: the key is ``done`` with no
        result (the tombstone), so every retry gets the reference."""
        async with self.db.begin() as conn:
            await conn.execute(
                update(idempotency_keys)
                .where(
                    self._where(),
                    idempotency_keys.c.owner_token == row.owner_token,
                    idempotency_keys.c.status == KeyStatus.IN_FLIGHT.value,
                )
                .values(status=KeyStatus.DONE.value, expires_at=clock.now())
            )

    async def _running_operation(self) -> str | None:
        """The original's in-flight operation (by its stored key), when it has begun one."""
        query = select(operations.c.operation_id).where(
            operations.c.idempotency_key == self.key,
            operations.c.status == OperationStatus.IN_FLIGHT.value,
        )
        if self.scope is Scope.STORY:
            query = query.where(operations.c.story_id == self.scope_id)
        async with self.db.connect() as conn:
            found: str | None = await conn.scalar(query.limit(1))
        return found

    async def _renew(self) -> None:
        """Keep the claim alive while the call runs (every third of the lease)."""
        while True:
            await asyncio.sleep(LEASE_S / 3)
            try:
                async with self.db.begin() as conn:
                    await conn.execute(
                        update(idempotency_keys)
                        .where(
                            self._where(),
                            idempotency_keys.c.owner_token == self.token,
                            idempotency_keys.c.status == KeyStatus.IN_FLIGHT.value,
                        )
                        .values(lease_until=clock.now() + timedelta(seconds=LEASE_S))
                    )
            except Exception as exc:  # pragma: no cover - the database went away; retry later
                logger.warning("could not renew an idempotency lease: %s", type(exc).__name__)

    async def _stop_renewal(self) -> None:
        if self._renewal is not None:
            self._renewal.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._renewal
            self._renewal = None

    # -- the turn queue (#63) ---------------------------------------------------------------

    async def hand_over(self, conn: AsyncConnection, owner: str) -> None:
        """Hand the claimed key to ``owner`` (a queued turn, ``queue:<operation id>``) in the
        caller's transaction: the turn's drainer binds and finishes it, and this call no
        longer renews, binds, stores or releases it."""
        if not self.claimed:
            return
        handed = await conn.scalar(
            update(idempotency_keys)
            .where(
                self._where(),
                idempotency_keys.c.owner_token == self.token,
                idempotency_keys.c.status == KeyStatus.IN_FLIGHT.value,
            )
            .values(owner_token=owner)
            .returning(idempotency_keys.c.key)
        )
        if handed is None:
            raise IdempotencyConflict(
                "a retry under the same Idempotency-Key took this request over; it was not queued",
                {"reason": "superseded"},
            )
        self.claimed = False
        if self._renewal is not None:
            self._renewal.cancel()
            self._renewal = None

    @classmethod
    def owned_by(
        cls,
        db: AsyncEngine,
        owner: str,
        *,
        scope: Scope,
        scope_id: str,
        key: str,
        operation: str,
        principal: str,
        codec: ResultCodec[Any],
    ) -> IdempotentCall:
        """The call a queued turn's drainer runs under: the key it was handed, already
        claimed (no lease: a queued key is owned by the queue, not a process)."""
        call = cls(
            db,
            scope=scope,
            scope_id=scope_id,
            key=key,
            operation=operation,
            principal=principal,
            codec=codec,
            wait_s=0,
        )
        call.token = owner
        call.claimed = True
        return call

    async def load_window(self) -> None:
        self.window = await read_idempotency_settings(self.db)

    # -- bind (inside the commit transaction) --------------------------------------------------

    async def hold(self, conn: AsyncConnection) -> None:
        """Lock the key's row in the caller's transaction until it ends, ahead of a later
        ``bind`` there. A ``REPEATABLE READ`` transaction that binds calls this as its first
        statement (the fork's snapshot): otherwise this call's own lease renewal, committing
        after the snapshot was taken, fails the bind with a serialization failure on every
        attempt that outlasts a renewal period (#637). The renewal waits for the transaction
        instead; a takeover cannot follow it, since the committed bind sets ``operation_id``."""
        if not self.claimed:
            return
        await conn.execute(
            select(idempotency_keys.c.key)
            .where(self._where(), idempotency_keys.c.owner_token == self.token)
            .with_for_update(key_share=True)
        )

    async def bind(self, conn: AsyncConnection, operation: Any) -> None:
        """Bind this call's committing ``operation`` to the key, in the commit transaction.

        Refuses the commit (409 ``idempotency_conflict``, ``reason: superseded``) when the
        claim was taken over: a late original never commits a second operation for a key. The
        first operation a call commits is the key's operation; later ones keep it."""
        if not self.claimed:
            return
        bound = await conn.scalar(
            update(idempotency_keys)
            .where(
                self._where(),
                idempotency_keys.c.owner_token == self.token,
                idempotency_keys.c.status == KeyStatus.IN_FLIGHT.value,
            )
            .values(
                operation_id=func.coalesce(idempotency_keys.c.operation_id, operation.operation_id)
            )
            .returning(idempotency_keys.c.operation_id)
        )
        if bound is None:
            raise IdempotencyConflict(
                "a retry under the same Idempotency-Key took this request over; it was not "
                "committed",
                {"reason": "superseded"},
            )
        if self.result_in_commit is not None and bound == operation.operation_id:
            value = await self.result_in_commit(conn, operation)
            await self._store(conn, self.codec.store(value), revision_of(value))
            self.committed_value = self.codec.settle(value)
            self.stored_in_commit = True

    async def bind_configuration(self, conn: AsyncConnection, *, operation_id: str) -> None:
        """Bind a configuration write (which runs no ``Operation``) in its own transaction to
        the write's ``control`` operation (``config_changes`` records it, committed and with
        no events for deployment scope, at the write's first change). A key already bound by an
        earlier write of the same call keeps that binding."""
        if not self.claimed:
            return
        bound = await conn.scalar(
            update(idempotency_keys)
            .where(
                self._where(),
                idempotency_keys.c.owner_token == self.token,
                idempotency_keys.c.status == KeyStatus.IN_FLIGHT.value,
            )
            .values(operation_id=func.coalesce(idempotency_keys.c.operation_id, operation_id))
            .returning(idempotency_keys.c.operation_id)
        )
        if bound is None:
            raise IdempotencyConflict(
                "a retry under the same Idempotency-Key took this request over; it was not "
                "committed",
                {"reason": "superseded"},
            )

    # -- finish ---------------------------------------------------------------------------------

    async def _store(
        self, conn: AsyncConnection, stored: StoredResult, revision: int | None
    ) -> None:
        result = stored.to_json()
        await conn.execute(
            update(idempotency_keys)
            .where(self._where(), idempotency_keys.c.owner_token == self.token)
            .values(
                status=KeyStatus.DONE.value,
                result=result,
                revision=revision,
                expires_at=clock.now() + timedelta(hours=self.window.idempotency_result_window),
            )
        )
        # A stored result can quote anything the call answered (FR-ADMIN-6; #123).
        await index_records(
            conn,
            [
                idempotency_record(
                    SimpleNamespace(
                        scope=self.scope.value, scope_id=self.scope_id, key=self.key, result=result
                    )
                )
            ],
        )

    async def store(self, conn: AsyncConnection, value: Any) -> None:
        """Store ``value`` as the key's result in ``conn``'s transaction, after the call's
        operation committed (a staged turn's response stage, #212): ``finish`` then answers it
        without storing again."""
        if self.claimed:
            await self._store(conn, self.codec.store(value), revision_of(value))
            value = self.codec.settle(value)
        self.committed_value = value
        self.stored_in_commit = True

    async def finish(self, value: Any) -> Any:
        """Store ``value`` as the key's result (unless the commit already did) and return the
        value the caller gets (the one built in the commit, when there is one)."""
        await self._stop_renewal()
        if self.stored_in_commit:
            return self.committed_value
        if not self.claimed:
            return value
        async with self.db.begin() as conn:
            await self._store(conn, self.codec.store(value), revision_of(value))
        return self.codec.settle(value)

    async def release(self) -> None:
        """The call failed: free the key (failures are never stored). If the call's operation
        committed before the failure, the key becomes a tombstone instead (``done``, no
        result), so a retry gets the reference rather than a second commit."""
        await self._stop_renewal()
        if not self.claimed or self.stored_in_commit:
            return
        try:
            async with self.db.begin() as conn:
                removed = await conn.scalar(
                    delete(idempotency_keys)
                    .where(
                        self._where(),
                        idempotency_keys.c.owner_token == self.token,
                        idempotency_keys.c.operation_id.is_(None),
                    )
                    .returning(idempotency_keys.c.key)
                )
                if removed is None:
                    bound = await conn.scalar(
                        select(idempotency_keys.c.operation_id).where(
                            self._where(), idempotency_keys.c.owner_token == self.token
                        )
                    )
                    # #213: a staged turn still open keeps its key in flight with its lease
                    # ended, so a retry resumes the turn (``StagedOriginal``).
                    resumable = (
                        bound is not None
                        and self.operation in STAGED_OPERATIONS
                        and await staged_open(conn, str(bound))
                    )
                    ended: dict[str, Any] = (
                        {"lease_until": clock.now()}
                        if resumable
                        else {"status": KeyStatus.DONE.value, "expires_at": clock.now()}
                    )
                    await conn.execute(
                        update(idempotency_keys)
                        .where(
                            self._where(),
                            idempotency_keys.c.owner_token == self.token,
                            idempotency_keys.c.status == KeyStatus.IN_FLIGHT.value,
                        )
                        .values(**ended)
                    )
        except Exception as exc:  # pragma: no cover - the database went away; the lease expires
            logger.warning("could not release an idempotency key: %s", type(exc).__name__)


# -- the sweep's helper (#71) and reads -------------------------------------------------------


async def purge_expired(db: AsyncEngine, now: Any = None) -> int:
    """Drop every stored result whose window has passed; the rows stay as tombstones (key,
    request hash, operation id). Returns the number purged. #71's sweep calls it."""
    moment = now or clock.now()
    async with db.begin() as conn:
        purged = (
            await conn.execute(
                update(idempotency_keys)
                .where(
                    idempotency_keys.c.result.is_not(None), idempotency_keys.c.expires_at <= moment
                )
                .values(result=None)
                .returning(*KEY_COLUMNS)
            )
        ).all()
        await drop_results(conn, purged)
    return len(purged)


KEY_COLUMNS = (idempotency_keys.c.scope, idempotency_keys.c.scope_id, idempotency_keys.c.key)
"""The columns that identify a key (``RETURNING`` them gives ``drop_results`` its rows)."""


async def drop_results(conn: AsyncConnection, keys: Sequence[Any]) -> int:
    """Drop the subject-index rows of the stored results of ``keys`` (rows of
    ``KEY_COLUMNS``), whose results were purged or deleted (#123)."""
    return await drop_many(
        conn, idempotency_keys.name, [idempotency_id(k.scope, k.scope_id, k.key) for k in keys]
    )


async def stored_result(conn: AsyncConnection, operation_id: str) -> StoredResult | None:
    """The result stored for ``operation_id``'s key while its window is open, else ``None``."""
    row = (
        await conn.execute(
            select(idempotency_keys.c.result, idempotency_keys.c.expires_at)
            .where(
                idempotency_keys.c.operation_id == operation_id,
                idempotency_keys.c.status == KeyStatus.DONE.value,
            )
            .limit(1)
        )
    ).one_or_none()
    if row is None or row.result is None or row.expires_at is None:
        return None
    if row.expires_at <= clock.now():
        return None
    return StoredResult.from_json(row.result)


__all__ = [
    "DEPLOYMENT_SCOPE_ID",
    "IDEMPOTENCY_HEADER",
    "IDEMPOTENT_REPLAY_HEADER",
    "KEY_COLUMNS",
    "KEY_MAX",
    "LEASE_S",
    "QUEUE_OWNER_PREFIX",
    "RESPONSE_STAGE",
    "STAGED_OPERATIONS",
    "IdempotentCall",
    "KeyStatus",
    "QueuedOriginal",
    "ReferenceReplay",
    "Replayed",
    "ResultCodec",
    "Scope",
    "StagedOriginal",
    "StoredResult",
    "calling",
    "current_call",
    "detached",
    "drop_results",
    "idempotency_settings",
    "jsonb_ordered",
    "mark_replayed",
    "purge_expired",
    "read_idempotency_settings",
    "request_hash",
    "staged_open",
    "stored_result",
    "validate_key",
    "waiting_on_original",
]
