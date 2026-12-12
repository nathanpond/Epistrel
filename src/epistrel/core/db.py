"""Database engine construction, and what a database error means (``transaction_conflict``)."""

from __future__ import annotations

from sqlalchemy import Engine, create_engine, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from epistrel.config import DATABASE_URL_SCHEME, Settings

CONNECT_TIMEOUT_SECONDS = 2
"""libpq connect timeout; keeps `/health` and start-up failures fast when the database is away."""
SESSION_OPTIONS = "-c plan_cache_mode=force_custom_plan"
"""Every connection plans each statement with its parameters (#784, ADR-188). psycopg prepares
a statement it has run five times, and Postgres may then plan it generically, as it may the
cached plan of a foreign key's check: a generic plan of a statement on partitioned ``memories``
cannot prune to the story's partition when planned, and locks every partition and its indexes
when run (16 locks a story), which exhausts the shared lock table once a deployment holds
about a thousand stories."""


def session_options(url: str) -> str:
    """``SESSION_OPTIONS`` after any ``options`` the DSN already carries (libpq's
    ``options``: ``connect_args`` would replace them, not add to them)."""
    given = make_url(url).query.get("options")
    if isinstance(given, tuple):
        given = " ".join(given)
    return f"{given} {SESSION_OPTIONS}" if given else SESSION_OPTIONS


def database_url(settings: Settings) -> str:
    """Return the configured DSN as a plain string (the only place the secret is unwrapped)."""
    return settings.database_url.get_secret_value()


def normalize_url(url: str) -> str:
    """Rewrite a bare ``postgresql://`` DSN to the ``postgresql+psycopg://`` form we use."""
    if url.startswith("postgresql://"):
        return DATABASE_URL_SCHEME + url.removeprefix("postgresql://")
    return url


def make_engine(
    settings: Settings,
    *,
    pool_size: int | None = None,
    connect_timeout: int = CONNECT_TIMEOUT_SECONDS,
) -> AsyncEngine:
    """Create a new async engine on psycopg 3. Each call is a fresh engine; callers dispose it.
    ``pool_size`` keeps that many connections open (SQLAlchemy's default otherwise), for a bulk
    writer whose concurrency is known: an overflow connection is closed when it is returned, so
    a writer busier than the pool opens a backend per transaction (P-04's seeders, #587)."""
    pool: dict[str, int] = {} if pool_size is None else {"pool_size": pool_size}
    url = database_url(settings)
    return create_async_engine(
        url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": connect_timeout, "options": session_options(url)},
        **pool,
    )


def make_sync_engine(url: str, **kwargs: object) -> Engine:
    """Create a blocking engine on the same psycopg 3 dialect (Alembic, test fixtures)."""
    return create_engine(normalize_url(url), pool_pre_ping=True, **kwargs)


TRANSACTION_CONFLICT = frozenset({"40P01", "40001"})
"""``deadlock_detected``, ``serialization_failure``: Postgres rolled the transaction back to
let a concurrent one through (#1124). A turn's commit is retried once on one (#1126, ADR-276,
``core.events.operation``); REST answers one that remains 503 ``database_unavailable`` with
``details.reason`` ``conflict`` (``api.errors``)."""


def conflict_sqlstate(exc: BaseException) -> str | None:
    """The SQLSTATE of ``exc`` when it is a deadlock or a serialization failure
    (``TRANSACTION_CONFLICT``), else ``None``."""
    sqlstate = getattr(getattr(exc, "orig", None), "sqlstate", None)
    return str(sqlstate) if sqlstate is not None and str(sqlstate) in TRANSACTION_CONFLICT else None


def transaction_conflict(exc: BaseException) -> bool:
    """Whether ``exc`` is a deadlock or a serialization failure (``TRANSACTION_CONFLICT``)."""
    return conflict_sqlstate(exc) is not None
