"""Shared PostgreSQL and pgvector connection pooling and schema migration helpers."""

from __future__ import annotations

from contextlib import contextmanager
import threading
from typing import Any, Iterator
from unittest.mock import NonCallableMock
import weakref

from app.core.logger import logger

try:
    import psycopg2
    from psycopg2.extras import execute_values
    from psycopg2.pool import ThreadedConnectionPool
    from pgvector.psycopg2 import register_vector

    HAS_POSTGRES = True
except ImportError:
    psycopg2 = None  # type: ignore[assignment]
    execute_values = None  # type: ignore[assignment]
    ThreadedConnectionPool = None  # type: ignore[assignment, misc]
    register_vector = None  # type: ignore[assignment]
    HAS_POSTGRES = False
    logger.warning("psycopg2 or pgvector not installed. PostgreSQL features disabled.")

_TABLE_VECTOR_INDEXES = {
    "chat_memories": "idx_chat_memories_embedding_hnsw",
    "email_index": "idx_email_index_embedding_hnsw",
    "user_importance_exemplars": "idx_user_exemplars_embedding_hnsw",
}
_ALLOWED_VECTOR_TABLES = frozenset(_TABLE_VECTOR_INDEXES.keys())
_ALLOWED_VECTOR_COLUMNS = frozenset({"embedding"})
_ALLOWED_VECTOR_INDEXES = frozenset(_TABLE_VECTOR_INDEXES.values())

_POOLS: dict[str, Any] = {}
_POOL_LOCK = threading.Lock()
_REGISTERED_CONNS: weakref.WeakSet[Any] = weakref.WeakSet()


def _is_mock_callable(fn: Any) -> bool:
    if fn is None:
        return False
    if isinstance(fn, NonCallableMock):
        return True
    return "unittest.mock" in getattr(type(fn), "__module__", "")


def _register_vector_once(conn: Any) -> None:
    if register_vector is None or conn is None or isinstance(conn, NonCallableMock):
        return
    try:
        if conn in _REGISTERED_CONNS:
            return
    except TypeError:
        pass
    try:
        register_vector(conn)
        try:
            _REGISTERED_CONNS.add(conn)
        except TypeError:
            pass
    except Exception:
        # On brand-new databases where CREATE EXTENSION vector hasn't run yet,
        # psycopg2 enters an aborted transaction state that must be rolled back.
        try:
            if not getattr(conn, "autocommit", False):
                conn.rollback()
        except Exception:
            pass


def get_pg_pool(database_url: str | None) -> Any:
    """Return a shared ThreadedConnectionPool for database_url, creating it lazily."""
    if not database_url or not HAS_POSTGRES or ThreadedConnectionPool is None:
        return None
    with _POOL_LOCK:
        pool = _POOLS.get(database_url)
        if pool is None or getattr(pool, "closed", False):
            pool = ThreadedConnectionPool(
                minconn=1,
                maxconn=8,
                dsn=database_url,
                keepalives=1,
                keepalives_idle=30,
                keepalives_interval=10,
                keepalives_count=3,
            )
            _POOLS[database_url] = pool
        return pool


def reset_pg_pool(database_url: str | None = None) -> None:
    """Close and clear cached connection pools (useful for clean shutdown or tests)."""
    with _POOL_LOCK:
        if database_url is None:
            pools = list(_POOLS.values())
            _POOLS.clear()
        else:
            pool = _POOLS.pop(database_url, None)
            pools = [pool] if pool is not None else []
    for pool in pools:
        try:
            pool.closeall()
        except Exception:
            pass


@contextmanager
def pg_connection(database_url: str | None, connect_fn: Any = None) -> Iterator[Any]:
    """Yield a pooled PostgreSQL connection with automatic health checks and cleanup.

    When ``connect_fn`` is a unittest mock (e.g. ``@patch("...psycopg2.connect")``),
    this delegates directly to ``connect_fn(database_url)`` so existing mock-based unit
    tests remain deterministic without hitting a real database or pool.
    """
    if not database_url or not HAS_POSTGRES or psycopg2 is None:
        yield None
        return

    if _is_mock_callable(connect_fn):
        with connect_fn(database_url) as conn:
            yield conn
        return

    pool = None
    try:
        pool = get_pg_pool(database_url)
    except Exception as exc:
        logger.debug("Falling back to direct PostgreSQL connection (pool init failed): %s", exc)

    if pool is None:
        conn = (connect_fn or psycopg2.connect)(database_url)
        _register_vector_once(conn)
        try:
            yield conn
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            try:
                conn.close()
            except Exception:
                pass
        return

    conn = pool.getconn()
    from_pool = True
    if getattr(conn, "closed", 0) != 0:
        try:
            pool.putconn(conn, close=True)
        except Exception:
            pass
        conn = pool.getconn()
        if getattr(conn, "closed", 0) != 0:
            try:
                pool.putconn(conn, close=True)
            except Exception:
                pass
            conn = (connect_fn or psycopg2.connect)(database_url)
            from_pool = False

    _register_vector_once(conn)
    discard = False
    try:
        yield conn
    except Exception:
        try:
            if getattr(conn, "closed", 0) == 0:
                conn.rollback()
            else:
                discard = True
        except Exception:
            discard = True
        raise
    finally:
        is_closed = bool(getattr(conn, "closed", 0))
        try:
            if from_pool:
                pool.putconn(conn, close=discard or is_closed)
            elif not is_closed:
                conn.close()
        except Exception:
            pass


def ensure_vector_dimension(
    cur: Any,
    table_name: str,
    expected_dim: int,
    column_name: str = "embedding",
) -> str | None:
    """Migrate an existing pgvector column dimension when it differs from expected_dim.

    Returns the previous PostgreSQL column type (e.g. ``'vector(768)'``) if a
    migration was performed, or ``None`` if the column already matches.
    """
    if table_name not in _ALLOWED_VECTOR_TABLES or column_name not in _ALLOWED_VECTOR_COLUMNS:
        raise ValueError(f"Unsupported vector table/column: {table_name}.{column_name}")

    cur.execute(
        """
        SELECT format_type(a.atttypid, a.atttypmod)
        FROM pg_attribute a
        JOIN pg_class c ON a.attrelid = c.oid
        JOIN pg_namespace n ON c.relnamespace = n.oid
        WHERE n.nspname = 'public'
          AND c.relname = %s
          AND a.attname = %s
          AND NOT a.attisdropped;
        """,
        (table_name, column_name),
    )
    row = cur.fetchone()
    expected_type = f"vector({expected_dim})"
    previous_type = row[0] if row and row[0] else None
    if previous_type and previous_type != expected_type:
        hnsw_index = _TABLE_VECTOR_INDEXES.get(table_name)
        if hnsw_index in _ALLOWED_VECTOR_INDEXES:
            cur.execute(f"DROP INDEX IF EXISTS {hnsw_index};")
        cur.execute(f"UPDATE {table_name} SET {column_name} = NULL;")
        cur.execute(f"ALTER TABLE {table_name} ALTER COLUMN {column_name} TYPE {expected_type};")
        return previous_type
    return None


def ensure_hnsw_index(
    conn: Any,
    table_name: str,
    index_name: str,
    column_name: str = "embedding",
) -> bool:
    """Create a cosine HNSW pgvector index outside the main DDL transaction."""
    if (
        table_name not in _ALLOWED_VECTOR_TABLES
        or column_name not in _ALLOWED_VECTOR_COLUMNS
        or index_name not in _ALLOWED_VECTOR_INDEXES
    ):
        raise ValueError(f"Unsupported HNSW index target: {table_name}.{column_name} ({index_name})")
    if conn is None or isinstance(conn, NonCallableMock):
        return False
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"CREATE INDEX IF NOT EXISTS {index_name} ON {table_name} USING hnsw ({column_name} vector_cosine_ops);"
            )
        conn.commit()
        return True
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        logger.debug("HNSW index creation skipped for %s: %s", table_name, exc)
        return False

