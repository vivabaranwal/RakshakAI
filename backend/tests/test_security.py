"""Body limits, rate limits, CORS, headers and error leakage."""
import pytest
from fastapi.testclient import TestClient

from app import main, security

from . import samples


def test_oversized_upload_is_rejected_before_it_is_read(client):
    response = client.post(
        "/api/v1/analyze", content=b"x",
        headers={"Content-Length": str(50 * 1024 * 1024), "Content-Type": "multipart/form-data"},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "FILE_TOO_LARGE"


def test_oversized_upload_without_a_length_header(client):
    def chunks():
        yield (
            b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n'
            b"Content-Type: application/pdf\r\n\r\n%PDF-"
        )
        for _ in range(17):
            yield b"0" * 1024 * 1024
        yield b"\r\n--b--\r\n"

    response = client.post(
        "/api/v1/analyze", content=chunks(),
        headers={"Content-Type": "multipart/form-data; boundary=b"},
    )
    assert response.status_code == 413


def test_file_just_over_the_limit(upload):
    response = upload(b"%PDF-" + b"0" * main.MAX_UPLOAD_BYTES)
    assert response.status_code == 413


def test_oversized_json_is_rejected(client):
    response = client.post("/api/v1/chat/abc", json={"query": "x" * 100_000})
    assert response.status_code == 413


def test_upload_rate_limit(upload, monkeypatch):
    monkeypatch.setattr(main.limit_analyze, "limit", 2)
    assert [upload(b"text").status_code for _ in range(3)] == [400, 400, 429]
    response = upload(b"text")
    assert response.json()["error"]["code"] == "RATE_LIMITED"
    assert int(response.headers["retry-after"]) > 0


def test_chat_rate_limit(client):
    codes = [
        client.post("/api/v1/chat/abc", json={"query": "hi"}).status_code
        for _ in range(main.limit_chat.limit + 1)
    ]
    assert codes[-1] == 429 and set(codes[:-1]) == {404}


def test_rate_limit_is_per_ip_and_ignores_forged_headers(client, monkeypatch):
    monkeypatch.setattr(main.limit_delete, "limit", 1)

    def delete(headers):
        return client.delete("/api/v1/document/abc", headers=headers).status_code

    assert delete({"X-Forwarded-For": "1.1.1.1"}) == 404
    assert delete({"X-Forwarded-For": "2.2.2.2"}) == 429

    monkeypatch.setattr(security, "TRUST_PROXY_HEADERS", True)
    assert delete({"CF-Connecting-IP": "3.3.3.3"}) == 404
    assert delete({"CF-Connecting-IP": "3.3.3.3", "X-Forwarded-For": "4.4.4.4"}) == 429
    assert delete({"CF-Connecting-IP": "5.5.5.5"}) == 404


@pytest.mark.parametrize("origin,allowed", [
    ("https://rakshak.example.com", True),
    ("https://rakshak-ai-five.vercel.app", True),
    ("https://rakshak-ai-git-main-viva.vercel.app", True),
    ("https://evil.example.com", False),
    ("https://rakshak-ai-five.vercel.app.evil.com", False),
    ("http://rakshak-ai-five.vercel.app", False),
])
def test_cors(client, origin, allowed):
    headers = client.get("/api/v1/health", headers={"Origin": origin}).headers
    assert headers.get("access-control-allow-origin") == (origin if allowed else None)
    assert "access-control-allow-credentials" not in headers


def test_errors_are_readable_across_origins(client):
    """Without CORS headers the browser would hide the message from the UI."""
    response = client.post(
        "/api/v1/analyze", content=b"x",
        headers={"Content-Length": "99999999", "Origin": "http://localhost:5173"},
    )
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_security_headers(client):
    headers = client.get("/api/v1/health").headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert "default-src 'none'" in headers["content-security-policy"]


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_docs_are_off_by_default(client, path):
    response = client.get(path)
    assert response.status_code == 404
    assert "error" in response.json()


def test_unexpected_errors_do_not_leak(upload, monkeypatch):
    def explode(*args):
        raise RuntimeError(r"secret detail in C:\server\path")

    monkeypatch.setattr(main.sandbox, "prepare_upload", explode)
    response = upload(samples.text_pdf())
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    for leak in ("secret detail", "Traceback", "server\\path", "RuntimeError"):
        assert leak not in response.text


def test_database_outage_is_a_clear_503(monkeypatch):
    from app import database

    monkeypatch.setattr(database, "_ready", False)
    monkeypatch.setattr(database, "engine", None)
    client = TestClient(main.app)
    assert client.get("/api/v1/health").status_code == 200
    response = client.get("/api/v1/status/abc")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DATABASE_UNAVAILABLE"
