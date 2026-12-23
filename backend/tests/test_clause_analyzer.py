"""
Tests for the clause analysis service.

The Groq call is always mocked with unittest.mock.patch, so nothing here
touches the network. What is being tested is our own parsing and normalisation
logic: how an LLM response becomes the clause list the API returns, and how the
failure modes are classified.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from groq import RateLimitError

from app.services import clause_analyzer
from app.services.clause_analyzer import AnalysisError, analyze_contract_clauses

# Two blocks long enough to clear MIN_BLOCK_CHARS (40), so _select_blocks keeps
# them. A shorter block would be filtered out before the LLM is ever called.
TEXT_BLOCKS = [
    {
        "text": (
            "1. NON-COMPETE. Upon termination the Employee shall not engage in "
            "any similar business anywhere in India for three (3) years."
        ),
        "page": 1,
        "bbox": {"x1": 50, "y1": 100, "x2": 545, "y2": 160, "width": 595, "height": 842},
    },
    {
        "text": (
            "2. NOTICE. Either party may terminate this agreement by giving "
            "thirty (30) days written notice to the other party."
        ),
        "page": 1,
        "bbox": {"x1": 50, "y1": 200, "x2": 545, "y2": 240, "width": 595, "height": 842},
    },
]


def _groq_response(payload):
    """Build the response shape the Groq SDK returns: choices[0].message.content."""
    body = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=body))]
    )


def _patch_groq(response=None, side_effect=None):
    """Patch AsyncGroq so client.chat.completions.create is fully controlled."""
    client = SimpleNamespace(
        close=AsyncMock(),
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=AsyncMock(return_value=response, side_effect=side_effect)
            )
        )
    )
    return patch("app.services.llm.AsyncGroq", return_value=client)


# -- Success ------------------------------------------------------------------

async def test_parses_flagged_clause_and_derives_risk_score():
    """A well-formed LLM response becomes a clause carrying its source text."""
    llm_payload = {
        "clauses": [
            {
                "block_index": 0,
                "type": "NON_COMPETE",
                "severity": "FRAUD",
                "legal_basis": "s.27 of the Indian Contract Act, 1872",
                "explanation": "A blanket post-employment non-compete is void in India.",
                "suggested_clause": "The Employee shall not solicit clients for six (6) months.",
                "fairness_score": 10,
            }
        ]
    }

    with _patch_groq(_groq_response(llm_payload)):
        result = await analyze_contract_clauses(TEXT_BLOCKS, mode="Personal")

    assert len(result["clauses"]) == 1
    clause = result["clauses"][0]

    assert clause["type"] == "NON_COMPETE"
    assert clause["severity"] == "FRAUD"
    assert clause["fairness_score"] == 10
    assert "s.27" in clause["legal_basis"]

    # block_index must resolve back to the real block, since the highlight drawn
    # on the PDF comes from this text and bbox.
    assert clause["text"] == TEXT_BLOCKS[0]["text"]
    assert clause["bbox"] == TEXT_BLOCKS[0]["bbox"]
    assert clause["page"] == 1

    # risk_score is the inverse of mean fairness: 100 - 10.
    assert result["risk_score"] == 90
    assert "1 risky clause(s)" in result["analysis_summary"]


async def test_normalises_inconsistent_severity_and_unknown_type():
    """
    The model sometimes returns a severity contradicting its own score, or a
    type outside our vocabulary. Both are corrected so the UI never mislabels a
    clause or renders an unknown token.
    """
    llm_payload = {
        "clauses": [
            {
                "block_index": 0,
                "type": "UNILATERAL_VARIATION",   # not in VALID_TYPES
                "severity": "CAUTION",            # contradicts a score of 5
                "explanation": "Heavily one-sided.",
                "fairness_score": 5,
                # legal_basis deliberately omitted
            }
        ]
    }

    with _patch_groq(_groq_response(llm_payload)):
        result = await analyze_contract_clauses(TEXT_BLOCKS, mode="Enterprise")

    clause = result["clauses"][0]
    assert clause["severity"] == "FRAUD", "severity must be re-derived from the score"
    assert clause["type"] == "OTHER", "unknown types fold into OTHER"
    assert clause["legal_basis"] == "General principles of Indian contract law"


async def test_skips_hallucinated_block_index():
    """
    An out-of-range block_index points at no real text, so there is nothing to
    highlight. Those clauses are dropped rather than surfaced with empty text.
    """
    llm_payload = {
        "clauses": [
            {"block_index": 99, "type": "PENALTY", "fairness_score": 20,
             "explanation": "Refers to a block that does not exist."},
            {"block_index": 1, "type": "TERMINATION", "fairness_score": 60,
             "explanation": "Real clause."},
        ]
    }

    with _patch_groq(_groq_response(llm_payload)):
        result = await analyze_contract_clauses(TEXT_BLOCKS)

    assert len(result["clauses"]) == 1
    assert result["clauses"][0]["text"] == TEXT_BLOCKS[1]["text"]


# -- Failure ------------------------------------------------------------------

async def test_malformed_json_raises_bad_response():
    """Non-JSON output is a bad response, not an unreachable service."""
    with _patch_groq(_groq_response("This is prose, not JSON at all.")):
        with pytest.raises(AnalysisError) as exc_info:
            await analyze_contract_clauses(TEXT_BLOCKS)

    assert exc_info.value.code == "LLM_BAD_RESPONSE"
    # The message reaches a user, so it must not leak parser internals.
    assert "unreadable response" in str(exc_info.value).lower()


async def test_unexpected_json_shape_raises_bad_response():
    """Valid JSON of the wrong type (a bare list) is rejected, not crashed on."""
    with _patch_groq(_groq_response([{"clauses": []}])):
        with pytest.raises(AnalysisError) as exc_info:
            await analyze_contract_clauses(TEXT_BLOCKS)

    assert exc_info.value.code == "LLM_BAD_RESPONSE"


async def test_api_failure_is_classified_unavailable_without_leaking_details():
    """
    A transport failure maps to LLM_UNAVAILABLE, and the upstream error text --
    which can carry request ids or key fragments -- stays out of the message.
    """
    boom = RuntimeError("Connection refused: api-key=sk-secret-12345")

    with _patch_groq(side_effect=boom):
        with pytest.raises(AnalysisError) as exc_info:
            await analyze_contract_clauses(TEXT_BLOCKS)

    assert exc_info.value.code == "LLM_UNAVAILABLE"
    assert "sk-secret-12345" not in str(exc_info.value)


async def test_timeout_is_classified_separately_from_unavailable():
    """A timeout must be distinguishable so the client can offer a retry."""
    with _patch_groq(side_effect=asyncio.TimeoutError()):
        with pytest.raises(AnalysisError) as exc_info:
            await analyze_contract_clauses(TEXT_BLOCKS)

    assert exc_info.value.code == "LLM_TIMEOUT"
    assert "too long" in str(exc_info.value).lower()


async def test_scanned_pdf_fails_before_calling_the_llm():
    """
    Blocks below MIN_BLOCK_CHARS (a scanned/image PDF) yield no candidates, so
    the request is rejected without spending an API call.
    """
    short_blocks = [{"text": "Page 1", "page": 1, "bbox": None}]

    with _patch_groq(_groq_response({"clauses": []})) as mock_groq:
        with pytest.raises(AnalysisError) as exc_info:
            await analyze_contract_clauses(short_blocks)

    assert exc_info.value.code == "UNREADABLE_PDF"
    mock_groq.assert_not_called()


async def test_missing_api_key_fails_without_calling_the_llm(monkeypatch):
    """Without a key configured, fail clearly rather than attempting a call."""
    monkeypatch.setattr("app.services.clause_analyzer.GROQ_API_KEY", "")

    with _patch_groq(_groq_response({"clauses": []})) as mock_groq:
        with pytest.raises(AnalysisError) as exc_info:
            await analyze_contract_clauses(TEXT_BLOCKS)

    assert exc_info.value.code == "LLM_NOT_CONFIGURED"
    mock_groq.assert_not_called()


def _rate_limited(retry_after):
    request = httpx.Request("POST", "https://api.groq.com")
    response = httpx.Response(429, headers={"retry-after": retry_after}, request=request)
    return RateLimitError("limit reached for org_123", response=response, body=None)


async def test_exhausted_quota_is_reported_as_busy():
    with _patch_groq(side_effect=_rate_limited("3000")):
        with pytest.raises(AnalysisError) as exc_info:
            await analyze_contract_clauses(TEXT_BLOCKS)

    assert exc_info.value.code == "LLM_BUSY"
    assert str(exc_info.value) == "The free AI quota is busy, please try again in a minute."


async def test_short_quota_wait_is_retried_once():
    effects = [_rate_limited("0"), _groq_response({"clauses": []})]
    with _patch_groq(side_effect=effects):
        result = await analyze_contract_clauses(TEXT_BLOCKS)
    assert result["clauses"] == []


async def test_long_document_is_trimmed_and_says_so(monkeypatch):
    monkeypatch.setattr(clause_analyzer, "MAX_ANALYSIS_CHARS", len(TEXT_BLOCKS[0]["text"]))
    with _patch_groq(_groq_response({"clauses": []})):
        result = await analyze_contract_clauses(TEXT_BLOCKS)
    assert "only the 1 longest of 2 sections" in result["analysis_summary"]


async def test_junk_items_in_the_response_are_skipped():
    with _patch_groq(_groq_response({"clauses": ["text", None, 5]})):
        result = await analyze_contract_clauses(TEXT_BLOCKS)
    assert result["clauses"] == []
