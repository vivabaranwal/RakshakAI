"""
Shared test setup.

Two things must be true before `app.*` is imported, because config.py and the
service modules read these at import time:

1. A GROQ_API_KEY must exist, or every analysis test would trip the
   "not configured" guard instead of exercising the logic under test. The value
   is a placeholder — no test reaches the network; the Groq client is mocked.

2. DATABASE_URL and UPLOAD_DIR must point somewhere disposable. Without this the
   API tests write real rows and real PDFs into the developer's rakshak.db and
   uploads/ directory, which then show up in the running app.
"""

import os
import shutil
import tempfile

# A throwaway directory for this test session's database and uploads.
_TMP_ROOT = tempfile.mkdtemp(prefix="rakshak-tests-")

os.environ["GROQ_API_KEY"] = "test-key-not-a-real-credential"
os.environ["LLM_TIMEOUT_SECONDS"] = "5"
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_TMP_ROOT, 'test.db')}"
os.environ["UPLOAD_DIR"] = os.path.join(_TMP_ROOT, "uploads")
os.makedirs(os.environ["UPLOAD_DIR"], exist_ok=True)

import pytest  # noqa: E402  (must follow the env setup above)


@pytest.fixture(scope="session", autouse=True)
def _cleanup_tmp_root():
    """Remove the disposable database and uploads when the session ends."""
    yield
    shutil.rmtree(_TMP_ROOT, ignore_errors=True)
