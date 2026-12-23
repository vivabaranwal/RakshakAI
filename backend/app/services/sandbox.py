"""Runs app.worker on an uploaded file with a time limit."""
import base64
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading

from ..config import BASE_DIR, CHECK_TIMEOUT_SECONDS, EXTRACT_TIMEOUT_SECONDS, MAX_PAGES
from .file_types import PdfReadError

logger = logging.getLogger(__name__)

# The worker handles untrusted files, so it gets none of the server's secrets.
_ENV_ALLOWED = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "HOME", "LANG", "TESSDATA_PREFIX")


def _run(command: str, data: bytes, timeout: float, on_page=None) -> dict:
    env = {k: v for k, v in os.environ.items() if k.upper() in _ENV_ALLOWED}
    env["OMP_THREAD_LIMIT"] = "1"
    timed_out = threading.Event()

    with tempfile.TemporaryFile() as stdin:
        stdin.write(data)
        stdin.seek(0)
        process = subprocess.Popen(
            [sys.executable, "-m", "app.worker", command, str(MAX_PAGES)],
            stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=BASE_DIR, env=env, start_new_session=os.name == "posix",
        )

        def kill():
            timed_out.set()
            _kill(process)

        timer = threading.Timer(timeout, kill)
        timer.start()
        final = {}
        try:
            for line in process.stdout:
                message = json.loads(line)
                if "page" in message:
                    if on_page:
                        on_page(message["page"], message["total"])
                else:
                    final = message
            process.wait()
        except ValueError:
            # A killed worker can leave half a line behind.
            final = {}
        finally:
            timer.cancel()
            _kill(process)
            process.stdout.close()
            process.wait()

    if "result" in final:
        return final["result"]
    if "error" in final:
        raise PdfReadError(final["error"], final["code"])
    if timed_out.is_set():
        raise PdfReadError(
            "This file took too long to read. Try fewer pages or a clearer scan.",
            "PROCESSING_TIMEOUT",
        )
    logger.error("File worker exited with code %s during %s", process.returncode, command)
    raise PdfReadError("This file could not be read. It may be damaged.")


def _kill(process):
    """Kill the worker and any Tesseract process it started."""
    if process.poll() is not None:
        return
    if os.name == "posix":
        import signal

        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        process.kill()


def prepare_upload(data: bytes, file_type: str) -> bytes:
    """Validate an upload and return the PDF to store."""
    if file_type == "pdf":
        _run("check-pdf", data, CHECK_TIMEOUT_SECONDS)
        return data
    return base64.b64decode(_run("image-to-pdf", data, CHECK_TIMEOUT_SECONDS)["pdf"])


def extract(data: bytes, on_page=None) -> dict:
    """Extract text blocks from a stored PDF. See pdf_extractor.extract_document."""
    result = _run("extract", data, EXTRACT_TIMEOUT_SECONDS, on_page)
    if result["pdf"]:
        result["pdf"] = base64.b64decode(result["pdf"])
    return result
