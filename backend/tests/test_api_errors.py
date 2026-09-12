"""
Tests for the HTTP error contract.

Every failure must come back in the same envelope so the frontend can branch on
a stable code rather than parsing prose:

    {"error": {"code": "...", "message": "...", "status": <int>}}
"""

import io
from unittest.mock import patch

import fitz  # PyMuPDF
import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _valid_pdf_bytes(text="1. NON-COMPETE. " + "A substantive contract clause. " * 4):
    """A real, readable one-page PDF."""
    doc = fitz.open()
    page = doc.new_page()
    page.insert_textbox(fitz.Rect(50, 60, 545, 200), text, fontsize=11, fontname="helv")
    data = doc.tobytes()
    doc.close()
    return data


def _assert_error_shape(response, status, code):
    """Every error response carries the same three fields."""
    assert response.status_code == status
    body = response.json()
    assert "error" in body, f"expected an error envelope, got {body}"
    assert body["error"]["code"] == code
    assert body["error"]["status"] == status
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]


# -- Upload validation: 400 ---------------------------------------------------

def test_non_pdf_extension_rejected():
    r = client.post(
        "/api/v1/analyze",
        files={"file": ("notes.txt", io.BytesIO(b"hello"), "text/plain")},
        data={"mode": "Personal"},
    )
    _assert_error_shape(r, 400, "INVALID_FILE_TYPE")


def test_pdf_extension_but_not_a_pdf_rejected():
    """A renamed file has the right extension but the wrong magic bytes."""
    r = client.post(
        "/api/v1/analyze",
        files={"file": ("fake.pdf", io.BytesIO(b"PK\x03\x04 this is a zip"), "application/pdf")},
        data={"mode": "Personal"},
    )
    _assert_error_shape(r, 400, "INVALID_PDF")


def test_empty_file_rejected():
    r = client.post(
        "/api/v1/analyze",
        files={"file": ("empty.pdf", io.BytesIO(b""), "application/pdf")},
        data={"mode": "Personal"},
    )
    _assert_error_shape(r, 400, "EMPTY_FILE")


def test_invalid_mode_rejected():
    r = client.post(
        "/api/v1/analyze",
        files={"file": ("c.pdf", io.BytesIO(_valid_pdf_bytes()), "application/pdf")},
        data={"mode": "Klingon"},
    )
    _assert_error_shape(r, 400, "INVALID_MODE")


# -- Corrupt / unreadable PDF: 422 --------------------------------------------

def test_corrupted_pdf_rejected_with_422():
    """
    Valid header, garbage body. This is caught at upload time rather than in the
    background task, so the client gets a status code it can act on.
    """
    r = client.post(
        "/api/v1/analyze",
        files={"file": ("corrupt.pdf", io.BytesIO(b"%PDF-1.4\ngarbage"), "application/pdf")},
        data={"mode": "Personal"},
    )
    _assert_error_shape(r, 422, "UNREADABLE_PDF")


def test_image_only_pdf_rejected_with_422():
    """A scanned PDF opens fine but has no text to analyse."""
    doc = fitz.open()
    doc.new_page()
    blank = doc.tobytes()
    doc.close()

    r = client.post(
        "/api/v1/analyze",
        files={"file": ("scanned.pdf", io.BytesIO(blank), "application/pdf")},
        data={"mode": "Personal"},
    )
    _assert_error_shape(r, 422, "UNREADABLE_PDF")
    assert "scanned" in r.json()["error"]["message"].lower()


# -- Missing document: 404 ----------------------------------------------------

@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/api/v1/status/999999"),
        ("get", "/api/v1/file/999999"),
        ("delete", "/api/v1/document/999999"),
    ],
)
def test_unknown_document_id_returns_404(method, path):
    r = getattr(client, method)(path)
    _assert_error_shape(r, 404, "DOCUMENT_NOT_FOUND")


def test_chat_on_unknown_document_returns_404():
    r = client.post("/api/v1/chat/999999", json={"query": "Is this fair?"})
    _assert_error_shape(r, 404, "DOCUMENT_NOT_FOUND")


def test_non_integer_document_id_returns_validation_error():
    """FastAPI's path coercion failure gets the same envelope as everything else."""
    r = client.get("/api/v1/status/not-a-number")
    _assert_error_shape(r, 422, "VALIDATION_ERROR")


def test_empty_chat_query_returns_validation_error():
    r = client.post("/api/v1/chat/1", json={"query": ""})
    _assert_error_shape(r, 422, "VALIDATION_ERROR")


# -- Upstream LLM failures: 502 / 504 -----------------------------------------

def _make_document():
    """Upload a real PDF and return its id, so chat has something to talk to."""
    r = client.post(
        "/api/v1/analyze",
        files={"file": ("c.pdf", io.BytesIO(_valid_pdf_bytes()), "application/pdf")},
        data={"mode": "Personal"},
    )
    assert r.status_code == 202, r.text
    return r.json()["doc_id"]


def test_chat_maps_llm_failure_to_502():
    doc_id = _make_document()

    with patch("app.main.AsyncGroq", side_effect=RuntimeError("upstream exploded")):
        r = client.post(f"/api/v1/chat/{doc_id}", json={"query": "Is this fair?"})

    _assert_error_shape(r, 502, "LLM_UNAVAILABLE")
    # The upstream message must not reach the client.
    assert "exploded" not in r.json()["error"]["message"]


def test_chat_maps_timeout_to_504():
    doc_id = _make_document()

    with patch("app.main.AsyncGroq", side_effect=TimeoutError()):
        r = client.post(f"/api/v1/chat/{doc_id}", json={"query": "Is this fair?"})

    _assert_error_shape(r, 504, "LLM_TIMEOUT")


def test_chat_without_api_key_returns_503(monkeypatch):
    monkeypatch.setattr("app.main.GROQ_API_KEY", "")
    r = client.post("/api/v1/chat/1", json={"query": "Is this fair?"})
    _assert_error_shape(r, 503, "LLM_NOT_CONFIGURED")


# -- Success path still works -------------------------------------------------

def test_health_endpoint_is_unaffected():
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_valid_upload_is_accepted_with_202():
    """The error handling must not have broken the happy path."""
    r = client.post(
        "/api/v1/analyze",
        files={"file": ("good.pdf", io.BytesIO(_valid_pdf_bytes()), "application/pdf")},
        data={"mode": "Personal"},
    )
    assert r.status_code == 202
    body = r.json()
    assert isinstance(body["doc_id"], int)
    assert body["mode"] == "Personal"
