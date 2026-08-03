"""Runtime configuration.

One switch that matters: which backend holds the action ledger. SQLite is the
default and is what dev, the demos and the eval harness run on. Postgres is
opt-in for production, where the ledger has to outlive a single machine.

Both backends implement the same LangGraph checkpointer interface, so nothing
above this module knows which one it is talking to. That is the point: the
containment story (node-level stop, ledger reconstruction, resumable review
interrupt) must not depend on the storage engine.

    INTAKE_CHECKPOINTER   sqlite (default) | postgres
    INTAKE_POSTGRES_URL   required when the backend is postgres
    INTAKE_LEDGER_DB      optional sqlite path override

Usage:
    from config import open_checkpointer
    with open_checkpointer() as ckpt:
        app = build_graph(ckpt)
"""
import os
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).parent
DEFAULT_LEDGER_DB = ROOT / "data" / "ledger.db"

SQLITE = "sqlite"
POSTGRES = "postgres"
BACKENDS = (SQLITE, POSTGRES)


def checkpointer_backend():
    """Selected backend, normalized. Unknown values fail loudly rather than
    silently falling back to SQLite: a production run that quietly wrote its
    ledger to a local file would be worse than a crash."""
    raw = os.environ.get("INTAKE_CHECKPOINTER", SQLITE).strip().lower()
    if raw not in BACKENDS:
        raise ValueError(
            f"INTAKE_CHECKPOINTER={raw!r} is not a known backend. "
            f"Use one of {', '.join(BACKENDS)}.")
    return raw


def ledger_db_path():
    return Path(os.environ.get("INTAKE_LEDGER_DB", str(DEFAULT_LEDGER_DB)))


def postgres_url():
    url = os.environ.get("INTAKE_POSTGRES_URL", "").strip()
    if not url:
        raise ValueError(
            "INTAKE_CHECKPOINTER=postgres requires INTAKE_POSTGRES_URL, "
            "e.g. postgresql://user:pass@host:5432/intake_ledger")
    return url


def describe():
    """One line for logs and demos, safe to print: no credentials."""
    backend = checkpointer_backend()
    if backend == SQLITE:
        return f"ledger: sqlite at {ledger_db_path()}"
    url = os.environ.get("INTAKE_POSTGRES_URL", "")
    host = url.split("@")[-1] if "@" in url else "(url set)"
    return f"ledger: postgres at {host}"


@contextmanager
def open_checkpointer(backend=None, sqlite_path=None):
    """Yield a LangGraph checkpointer for the configured backend.

    Context-managed because Postgres holds a real connection that must be
    released. SQLite is managed the same way so callers have one shape to
    learn and no branch of their own.

    sqlite_path overrides the configured location for one call. It exists for
    the public demo, where each browser session needs its own sandbox inside a
    single container, and env vars are process-global so cannot express that.
    """
    backend = backend or checkpointer_backend()

    if backend == SQLITE:
        import sqlite3
        from langgraph.checkpoint.sqlite import SqliteSaver
        path = Path(sqlite_path) if sqlite_path else ledger_db_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), check_same_thread=False)
        try:
            yield SqliteSaver(conn)
        finally:
            conn.close()
        return

    # Postgres. Imported lazily so the default path never needs the driver.
    try:
        from langgraph.checkpoint.postgres import PostgresSaver
    except ImportError as e:
        raise ImportError(
            "Postgres checkpointer selected but langgraph-checkpoint-postgres "
            "is not installed. pip install -r requirements.txt") from e
    with PostgresSaver.from_conn_string(postgres_url()) as saver:
        saver.setup()  # idempotent: creates the checkpoint tables on first use
        yield saver
