"""
Shared test setup.

config.py reads the environment at import time, so everything is set before
`app.*` is imported: a placeholder Groq key (no test reaches the network) and a
throwaway database, so tests never touch the developer's rakshak.db.
"""
import os
import shutil
import tempfile

_TMP_ROOT = tempfile.mkdtemp(prefix="rakshak-tests-")

os.environ["GROQ_API_KEY"] = "test-key-not-a-real-credential"
os.environ["LLM_TIMEOUT_SECONDS"] = "5"
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_TMP_ROOT, 'test.db')}"
os.environ["ALLOWED_ORIGINS"] = "http://localhost:5173,https://rakshak.example.com"
os.environ["ENABLE_DOCS"] = "false"
os.environ["TRUST_PROXY_HEADERS"] = "false"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import main, models  # noqa: E402
from app.database import SessionLocal, engine, init_db  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _cleanup_tmp_root():
    yield
    engine.dispose()
    shutil.rmtree(_TMP_ROOT, ignore_errors=True)


@pytest.fixture(autouse=True)
def _clean_state():
    """Every test starts with an empty database and unused rate limits."""
    init_db()
    with SessionLocal() as db:
        db.query(models.Clause).delete()
        db.query(models.Document).delete()
        db.commit()
    for limiter in (main.limit_analyze, main.limit_chat, main.limit_delete):
        limiter.reset()


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def analyzer(monkeypatch):
    """Replace the LLM analysis: the first two blocks of the document get flagged."""
    seen = {}

    async def fake(blocks, mode):
        seen["blocks"] = blocks
        seen["mode"] = mode
        clauses = [
            {
                "type": "PENALTY", "severity": severity, "fairness_score": score,
                "legal_basis": "s.74 of the Indian Contract Act, 1872",
                "explanation": "Harsh.", "suggested_clause": "Fairer.",
                "text": block["text"], "page": block["page"], "bbox": block["bbox"],
            }
            for block, severity, score in zip(blocks, ("FRAUD", "ALERT"), (10, 40))
        ]
        return {"risk_score": 75, "analysis_summary": "2 risks.", "clauses": clauses}

    monkeypatch.setattr(main, "analyze_contract_clauses", fake)
    return seen


@pytest.fixture
def upload(client):
    def _upload(data, name="contract.pdf", mode="Personal", content_type="application/pdf"):
        return client.post(
            "/api/v1/analyze",
            files={"file": (name, data, content_type)}, data={"mode": mode},
        )
    return _upload
