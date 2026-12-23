import logging
import threading

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker

from .config import DATABASE_URL
from .errors import ApiError, ErrorCode

logger = logging.getLogger(__name__)


def _create_engine():
    if DATABASE_URL.startswith("sqlite"):
        return create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
    # Neon closes idle connections after five minutes.
    return create_engine(
        DATABASE_URL,
        connect_args={"connect_timeout": 15},
        pool_pre_ping=True,
        pool_recycle=300,
    )


try:
    engine = _create_engine()
except Exception as exc:
    # A malformed DATABASE_URL must not stop the server from booting. The value
    # can hold a password, so only the error type is logged.
    logger.error("DATABASE_URL is not usable (%s)", type(exc).__name__)
    engine = None

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

_init_lock = threading.Lock()
_ready = False


def run_migrations(target=None):
    """Add columns introduced after the first release to existing databases."""
    target = target or engine
    blob = "BYTEA" if target.dialect.name == "postgresql" else "BLOB"
    added = {
        "documents": {
            "mode": "TEXT DEFAULT 'Personal'",
            "error_message": "TEXT",
            "analysis_summary": "TEXT",
            # SQLite cannot add a column with a non-constant default, so this
            # is NULL on existing rows.
            "created_at": "TIMESTAMP",
            "public_id": "VARCHAR(32)",
            "pdf_bytes": blob,
            "extracted_text": "TEXT",
            "progress": "TEXT",
            "ocr_pages": "INTEGER DEFAULT 0",
            "ocr_confidence": "FLOAT",
        },
        "clauses": {
            "page": "INTEGER DEFAULT 1",
            "fairness_score": "INTEGER DEFAULT 50",
            "severity": "TEXT DEFAULT 'CAUTION'",
            "legal_basis": "TEXT",
            "suggested_clause": "TEXT",
        },
    }
    inspector = inspect(target)
    existing_tables = set(inspector.get_table_names())

    # Identifiers and types all come from the constants above, never from input.
    with target.begin() as conn:
        for table, columns in added.items():
            if table not in existing_tables:
                continue
            present = {c["name"] for c in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in present:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                    logger.info("Migration: added %s.%s", table, name)

        if "documents" in existing_tables:
            from .models import new_public_id

            rows = conn.execute(text("SELECT id FROM documents WHERE public_id IS NULL"))
            for (row_id,) in rows.fetchall():
                conn.execute(
                    text("UPDATE documents SET public_id = :pid WHERE id = :id"),
                    {"pid": new_public_id(), "id": row_id},
                )
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_documents_public_id "
                "ON documents (public_id)"
            ))


def init_db():
    """Create and migrate the schema once. Raises ApiError if the DB is unreachable."""
    global _ready
    if _ready:
        return
    with _init_lock:
        if _ready:
            return
        try:
            if engine is None:
                raise RuntimeError("engine could not be created from DATABASE_URL")
            from . import models  # noqa: F401  (registers the tables)

            Base.metadata.create_all(bind=engine)
            run_migrations()
        except Exception as exc:
            logger.error("Database is not available (%s)", type(exc).__name__)
            raise ApiError(
                503, ErrorCode.DATABASE_UNAVAILABLE,
                "The database is not reachable right now. Please try again in a minute.",
            ) from exc
        _ready = True


def is_ready() -> bool:
    return _ready


def get_db():
    init_db()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
