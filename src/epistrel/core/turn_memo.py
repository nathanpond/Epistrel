"""A per-turn memo for story-constant reads (#615, #619): within ``scope()``, a read keyed by
what it depends on is computed once and shared by every stage of the turn attempt (each
render's check, the composed message's detection, the commit). Outside a scope nothing is
remembered. ``clear()`` drops everything (a rebase restart reads the story as it now stands).

Only data that cannot change within the attempt belongs here: the story's private records as
the turn's snapshot holds them, the erasure ledger, the cast. A write that would change a
memoized read clears it (``forget``).

#1137: an **operation-bound** read (``bound``) is one the turn may share only while nothing it
depends on can have moved: configuration the operation captured at its start, and the story
as its last commit left it. ``core.events.Operation`` forgets every one (``forget_bound``) once
its start (or a restart) has captured the configuration, after it re-captures it (FR-CONC-16)
and after each commit (a progressive turn's speaker stage), so a read shared after that point
is one taken after it. A read that was in flight when they were forgotten is not kept."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Hashable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_MEMO: ContextVar[dict[Hashable, Any] | None] = ContextVar("epistrel_turn_memo", default=None)

MISSING = object()
"""``get``'s answer for a key the memo does not hold (or no scope is active)."""

BOUND = "operation_bound"
"""#1137: the key prefix of the operation-bound reads (``bound``)."""

_EPOCH = (BOUND, "epoch")


@contextmanager
def scope() -> Iterator[None]:
    """Remember reads until the scope ends (nested: the outer scope's memo stands)."""
    if _MEMO.get() is not None:
        yield
        return
    token = _MEMO.set({})
    try:
        yield
    finally:
        _MEMO.reset(token)


def active() -> bool:
    return _MEMO.get() is not None


def get(key: Hashable) -> Any:
    found = _MEMO.get()
    return MISSING if found is None else found.get(key, MISSING)


def put(key: Hashable, value: Any) -> None:
    found = _MEMO.get()
    if found is not None:
        found[key] = value


def forget(prefix: Hashable) -> None:
    """Drop every key whose first element is ``prefix`` (a write that changes that read)."""
    found = _MEMO.get()
    if found is not None:
        for key in [k for k in found if isinstance(k, tuple) and k and k[0] == prefix]:
            del found[key]


def in_transaction(conn: Any, key: Hashable) -> Any:
    """``get`` for a read that is constant only within one database transaction (#620): the
    value remembered under ``key`` by ``put_in_transaction`` on ``conn``'s current transaction,
    or ``MISSING`` (none, or another transaction's)."""
    found = get(key)
    if found is MISSING or found[0] is not _transaction(conn):
        return MISSING
    return found[1]


def put_in_transaction(conn: Any, key: Hashable, value: Any) -> None:
    """Remember ``value`` under ``key`` for ``conn``'s current transaction only."""
    put(key, (_transaction(conn), value))


def _transaction(conn: Any) -> Any:
    sync = getattr(conn, "sync_connection", None) or conn
    return sync.get_transaction()


async def bound[T](key: tuple[Hashable, ...], read: Callable[[], Awaitable[T]]) -> T:
    """``read()``'s answer, shared under ``key`` with the rest of the turn until the operation
    forgets its operation-bound reads (see the module docstring); outside a scope, read every
    time. An answer whose read was in flight when they were forgotten is returned, not kept."""
    found = _MEMO.get()
    if found is None:
        return await read()
    full = (BOUND, *key)
    if full in found:
        value: T = found[full]
        return value
    epoch = found.get(_EPOCH)
    if epoch is None:
        epoch = found[_EPOCH] = object()
    value = await read()
    if found.get(_EPOCH) is epoch:
        found[full] = value
    return value


def forget_bound() -> None:
    """Drop every operation-bound read (and start a new epoch: a read in flight is not kept)."""
    forget(BOUND)


def checkpoint() -> Callable[[], None]:
    """#1126 (ADR-276): the memo as it is now; the callable puts it back (a no-op outside a
    scope). A turn commit attempt Postgres rolled back may have remembered rows only it
    wrote (a character it introduced); unlike ``clear`` this keeps what the turn's
    generation remembered for its commit (``preconditions.reads_at``)."""
    found = _MEMO.get()
    if found is None:
        return lambda: None
    kept = dict(found)

    def restore() -> None:
        found.clear()
        found.update(kept)

    return restore


def clear() -> None:
    found = _MEMO.get()
    if found is not None:
        found.clear()


__all__ = [
    "BOUND",
    "MISSING",
    "active",
    "bound",
    "checkpoint",
    "clear",
    "forget",
    "forget_bound",
    "get",
    "in_transaction",
    "put",
    "put_in_transaction",
    "scope",
]
