"""Shared PostgreSQL and pgvector connection and schema migration helpers."""

from __future__ import annotations

from typing import Any

from app.core.logger import logger

try:
    import psycopg2
    from psycopg2.extras import execute_values
    from pgvector.psycopg2 import register_vector

    HAS_POSTGRES = True
except ImportError:
    psycopg2 = None  # type: ignore[assignment]
    execute_values = None  # type: ignore[assignment]
    register_vector = None  # type: ignore[assignment]
    HAS_POSTGRES = False
    logger.warning("psycopg2 or pgvector not installed. PostgreSQL features disabled.")

_ALLOWED_VECTOR_TABLES = frozenset({"chat_memories", "email_index"})
_ALLOWED_VECTOR_COLUMNS = frozenset({"embedding"})


def open_pg_connection(database_url: str | None) -> Any:
    """Open a psycopg2 connection with pgvector type registration."""
    if not database_url or not HAS_POSTGRES or psycopg2 is None:
        return None
    conn = psycopg2.connect(database_url)
    if register_vector is not None:
        try:
            register_vector(conn)
        except Exception:
            pass
    return conn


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
        cur.execute(f"UPDATE {table_name} SET {column_name} = NULL;")
        cur.execute(f"ALTER TABLE {table_name} ALTER COLUMN {column_name} TYPE {expected_type};")
        return previous_type
    return None
