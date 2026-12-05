from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import psycopg
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.api.errors import connection_lost, database_error_handler
from epistrel.core.db import (
    CONNECT_TIMEOUT_SECONDS,
    SESSION_OPTIONS,
    make_engine,
    make_sync_engine,
    normalize_url,
    session_options,
)
from tests.auth_support import auth_settings


def test_normalize_url_adds_the_psycopg_driver() -> None:
    assert normalize_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"


def test_normalize_url_leaves_a_driver_url_alone() -> None:
    assert normalize_url("postgresql+psycopg://u:p@h/db") == "postgresql+psycopg://u:p@h/db"


async def test_make_engine_builds_an_async_psycopg_engine(dummy_dsn: str) -> None:
    engine = make_engine(auth_settings(dummy_dsn))
    try:
        assert isinstance(engine, AsyncEngine)
        assert engine.url.drivername == "postgresql+psycopg"
        assert engine.url.database == "epistrel_test"
        assert engine.pool._pre_ping is True
    finally:
        await engine.dispose()


def test_make_sync_engine_uses_the_same_dialect(dummy_dsn: str) -> None:
    engine = make_sync_engine(dummy_dsn)
    try:
        assert engine.url.drivername == "postgresql+psycopg"
    finally:
        engine.dispose()


def test_every_connection_plans_custom_after_the_dsn_s_own_options() -> None:
    """#784 (ADR-188): every connection runs with ``plan_cache_mode = force_custom_plan``,
    appended to any ``options`` the DSN already carries rather than replacing them."""
    assert SESSION_OPTIONS == "-c plan_cache_mode=force_custom_plan"
    assert session_options("postgresql+psycopg://u:p@h/d") == SESSION_OPTIONS
    assert session_options("postgresql+psycopg://u:p@h/d?options=-csearch_path%3Dx") == (
        f"-csearch_path=x {SESSION_OPTIONS}"
    )


def test_connect_timeout_is_short() -> None:
    assert CONNECT_TIMEOUT_SECONDS <= 2


class _Pool:
    def __init__(self) -> None:
        self.disposed = 0

    async def dispose(self) -> None:
        self.disposed += 1


def _request(pool: _Pool) -> Any:
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine=pool)))


async def test_a_lost_connection_disposes_the_pool_and_a_lock_timeout_does_not() -> None:
    """NFR-REL-3 (#75, #452): a lost connection (no SQLSTATE, class 08, a server shutdown, an
    interface error) is 503 ``database_unavailable`` and the pool is disposed. A lock or
    statement timeout the server sent on a live connection is the same 503, but the pool is
    kept: disposing it under load drops every healthy connection and makes each request
    connect again."""
    lost = [
        OperationalError("SELECT 1", {}, psycopg.OperationalError("connection timeout expired")),
        OperationalError("SELECT 1", {}, psycopg.errors.AdminShutdown("terminating")),
        OperationalError("SELECT 1", {}, psycopg.errors.ConnectionFailure("gone")),
        InterfaceError("SELECT 1", {}, psycopg.InterfaceError("closed")),
    ]
    alive = [
        OperationalError("SELECT 1", {}, psycopg.errors.LockNotAvailable("lock timeout")),
        OperationalError("SELECT 1", {}, psycopg.errors.QueryCanceled("statement timeout")),
    ]
    for exc, disposed in [(e, 1) for e in lost] + [(e, 0) for e in alive]:
        pool = _Pool()
        answer = await database_error_handler(_request(pool), exc)
        assert answer.status_code == 503
        assert json.loads(bytes(answer.body))["error"]["code"] == "database_unavailable"
        assert pool.disposed == disposed, exc
        assert connection_lost(exc) is bool(disposed)


async def test_a_deadlock_or_serialization_failure_is_a_conflict_not_a_lost_connection() -> None:
    """#1124: a transaction Postgres rolled back for a deadlock (40P01) or a serialization
    failure (40001) is 503 ``database_unavailable`` with ``details.reason`` ``conflict``, the
    pool kept, and never ``model_unavailable``. Complement: a lost connection and a statement
    timeout keep ``reason`` ``connection``."""
    conflicts = [
        OperationalError("UPDATE", {}, psycopg.errors.DeadlockDetected("deadlock detected")),
        OperationalError("UPDATE", {}, psycopg.errors.SerializationFailure("could not")),
    ]
    others = [
        OperationalError("SELECT 1", {}, psycopg.errors.ConnectionFailure("gone")),
        OperationalError("SELECT 1", {}, psycopg.errors.QueryCanceled("statement timeout")),
    ]
    for exc, reason in [(e, "conflict") for e in conflicts] + [(e, "connection") for e in others]:
        pool = _Pool()
        answer = await database_error_handler(_request(pool), exc)
        error = json.loads(bytes(answer.body))["error"]
        assert (answer.status_code, error["code"], error["details"]) == (
            503,
            "database_unavailable",
            {"reason": reason},
        ), exc
        if reason == "conflict":
            assert pool.disposed == 0
