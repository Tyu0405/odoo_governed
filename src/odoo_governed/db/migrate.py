"""Migration runner don gian: chay migrations/*.sql theo thu tu, bang psycopg 3."""

from __future__ import annotations

from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"


def _ensure_table(cur: psycopg.Cursor) -> None:
    cur.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "  version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
        ")"
    )


def pending_migrations(conninfo: str, migrations_dir: Path | None = None) -> list[Path]:
    """Tra ve cac file migration chua ap dung, theo thu tu ten file."""
    d = migrations_dir or MIGRATIONS_DIR
    files = sorted(d.glob("*.sql"))
    with psycopg.connect(conninfo) as conn, conn.cursor() as cur:
        _ensure_table(cur)
        cur.execute("SELECT version FROM schema_migrations")
        applied = {r[0] for r in cur.fetchall()}
    return [f for f in files if f.name not in applied]


def apply_migrations(conninfo: str, migrations_dir: Path | None = None) -> list[str]:
    """Ap dung cac migration chua chay; tra ve danh sach version da ap dung."""
    applied_now: list[str] = []
    for path in pending_migrations(conninfo, migrations_dir):
        sql = path.read_text(encoding="utf-8")
        with psycopg.connect(conninfo, autocommit=True) as conn, conn.cursor() as cur:
            _ensure_table(cur)
            cur.execute(sql)
            cur.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (path.name,))
        applied_now.append(path.name)
    ensure_checkpointer(conninfo)
    return applied_now


_CHECKPOINT_TABLES = (
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
    "checkpoint_migrations",
)


def ensure_checkpointer(conninfo: str) -> None:
    """Tao bang checkpoint LangGraph (PostgresSaver.setup) + grant mcp_app_role.

    Idempotent, goi sau apply_migrations va khi serve bootstrap. Bang
    checkpoint thuoc so huu cua role chay migrate/serve; app role duoc
    GRANT SELECT/INSERT/UPDATE/DELETE de checkpointer hoat dong duoi
    least-privilege.
    """
    from langgraph.checkpoint.postgres import PostgresSaver

    with PostgresSaver.from_conn_string(conninfo) as saver:
        saver.setup()

    grant_cols = ", ".join(_CHECKPOINT_TABLES)
    with psycopg.connect(conninfo, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'mcp_app_role'")
        if cur.fetchone() is None:
            return  # test/dev DB khong co role rieng -> bo qua grants
        cur.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {grant_cols} TO mcp_app_role")
