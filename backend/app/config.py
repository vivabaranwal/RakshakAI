"""Central configuration. Everything env-driven so deploys don't need code edits."""
import os

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _flag(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes")


# --- Database ----------------------------------------------------------
# Postgres on deploy, SQLite locally. SQLAlchemy 2.x needs postgresql://, and
# only the scheme is rewritten so Neon's ?sslmode=require is kept.
_db_url = os.getenv("DATABASE_URL", "").strip()
if _db_url.startswith("postgres://"):
    _db_url = _db_url.replace("postgres://", "postgresql://", 1)
DATABASE_CONFIGURED = bool(_db_url)
DATABASE_URL = _db_url or f"sqlite:///{os.path.join(BASE_DIR, 'rakshak.db')}"

# Uploads are stored in the database and deleted after this many hours.
RETENTION_HOURS = float(os.getenv("RETENTION_HOURS", "24"))
# Neon's free plan holds 1 GB. Refuse new uploads before it fills up.
MAX_STORED_BYTES = int(os.getenv("MAX_STORED_BYTES", 400 * 1024 * 1024))

# --- LLM ---------------------------------------------------------------
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
# Hard ceiling on any single LLM call. Without this the SDK can hang far longer
# than a client is willing to wait.
LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "60"))
# Groq's free plan allows about 8,000 tokens a minute for this model, and a
# larger request is always refused. These caps keep one request under that.
MAX_ANALYSIS_CHARS = int(os.getenv("MAX_ANALYSIS_CHARS", "12000"))
MAX_CHAT_CHARS = int(os.getenv("MAX_CHAT_CHARS", "12000"))

# --- CORS --------------------------------------------------------------
_origins = os.getenv("ALLOWED_ORIGINS", "").strip()
if _origins:
    ALLOWED_ORIGINS = [o.strip().rstrip("/") for o in _origins.split(",") if o.strip()]
else:
    ALLOWED_ORIGINS = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:4173",
    ]
# Vercel gives every preview deployment its own subdomain.
ALLOWED_ORIGIN_REGEX = r"https://rakshak-ai-[a-z0-9-]*\.vercel\.app"

# --- Upload limits -----------------------------------------------------
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", 15 * 1024 * 1024))
MAX_PAGES = int(os.getenv("MAX_PAGES", "30"))
CHECK_TIMEOUT_SECONDS = float(os.getenv("CHECK_TIMEOUT_SECONDS", "60"))
EXTRACT_TIMEOUT_SECONDS = float(os.getenv("EXTRACT_TIMEOUT_SECONDS", "1500"))
MAX_ACTIVE_DOCUMENTS = int(os.getenv("MAX_ACTIVE_DOCUMENTS", "5"))

# --- Rate limits (per IP) ----------------------------------------------
ANALYZE_LIMIT_PER_HOUR = int(os.getenv("ANALYZE_LIMIT_PER_HOUR", "10"))
CHAT_LIMIT_PER_MINUTE = int(os.getenv("CHAT_LIMIT_PER_MINUTE", "10"))
DELETE_LIMIT_PER_MINUTE = int(os.getenv("DELETE_LIMIT_PER_MINUTE", "20"))
# Only enable behind a proxy that sets these headers itself, such as Render.
TRUST_PROXY_HEADERS = _flag("TRUST_PROXY_HEADERS")

# --- Misc --------------------------------------------------------------
ENABLE_DOCS = _flag("ENABLE_DOCS")
VALID_MODES = ("Personal", "Enterprise", "Govt")
