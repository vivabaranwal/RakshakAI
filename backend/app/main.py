import asyncio
import logging
import os
import uuid

from fastapi import (
    FastAPI, Request, UploadFile, File, Form, BackgroundTasks, Depends,
    HTTPException, status,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text, inspect as sa_inspect
from sqlalchemy.orm import Session
from groq import AsyncGroq

from . import models
from .config import (
    ALLOWED_ORIGINS, GROQ_API_KEY, GROQ_MODEL, LLM_TIMEOUT_SECONDS,
    MAX_UPLOAD_BYTES, UPLOAD_DIR, VALID_MODES,
)
from .database import engine, get_db, SessionLocal
from .services.clause_analyzer import analyze_contract_clauses, AnalysisError
from .services.indian_law import build_chat_prompt
from .services.pdf_extractor import extract_text_with_bounding_boxes, PdfReadError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("rakshak")

models.Base.metadata.create_all(bind=engine)


def run_migrations():
    """Add columns introduced after the first release to existing databases."""
    added = {
        "documents": {
            "file_path": "TEXT",
            "mode": "TEXT DEFAULT 'Personal'",
            "error_message": "TEXT",
            "analysis_summary": "TEXT",
            # SQLite cannot add a column with a non-constant default, so this
            # backfills as NULL on existing rows; new rows get server_default.
            "created_at": "TIMESTAMP",
        },
        "clauses": {
            "page": "INTEGER DEFAULT 1",
            "fairness_score": "INTEGER DEFAULT 50",
            "severity": "TEXT DEFAULT 'CAUTION'",
            "legal_basis": "TEXT",
            "suggested_clause": "TEXT",
        },
    }
    inspector = sa_inspect(engine)
    existing_tables = set(inspector.get_table_names())

    for table, columns in added.items():
        if table not in existing_tables:
            continue
        present = {c["name"] for c in inspector.get_columns(table)}
        for name, ddl in columns.items():
            if name in present:
                continue
            try:
                with engine.connect() as conn:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                    conn.commit()
                logger.info("Migration: added %s.%s", table, name)
            except Exception:
                # One failed column shouldn't abort the rest.
                logger.exception("Migration failed for %s.%s", table, name)


run_migrations()

app = FastAPI(title="Rakshak AI API", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# --- Structured error responses --------------------------------------------
# Every failure leaves the API in the same shape, so the frontend can branch on
# a stable `error.code` instead of pattern-matching prose that may be reworded:
#
#   {"error": {"code": "INVALID_PDF", "message": "...", "status": 400}}


class ErrorCode:
    """Stable machine-readable codes. The message may change; these must not."""

    INVALID_MODE = "INVALID_MODE"
    INVALID_FILE_TYPE = "INVALID_FILE_TYPE"
    EMPTY_FILE = "EMPTY_FILE"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    INVALID_PDF = "INVALID_PDF"
    UNREADABLE_PDF = "UNREADABLE_PDF"
    DOCUMENT_NOT_FOUND = "DOCUMENT_NOT_FOUND"
    FILE_NOT_FOUND = "FILE_NOT_FOUND"
    STORAGE_ERROR = "STORAGE_ERROR"
    LLM_UNAVAILABLE = "LLM_UNAVAILABLE"
    LLM_TIMEOUT = "LLM_TIMEOUT"
    LLM_NOT_CONFIGURED = "LLM_NOT_CONFIGURED"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ApiError(HTTPException):
    """An HTTPException that also carries a stable error code."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(status_code=status_code, detail=message)
        self.code = code


def _error_body(code: str, message: str, status_code: int) -> dict:
    return {"error": {"code": code, "message": message, "status": status_code}}


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError):
    return JSONResponse(
        status_code=exc.status_code,
        content=_error_body(exc.code, exc.detail, exc.status_code),
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """Give plain HTTPExceptions (and FastAPI's own 404/405) the same envelope."""
    fallback = {
        400: ErrorCode.VALIDATION_ERROR,
        404: ErrorCode.DOCUMENT_NOT_FOUND,
        413: ErrorCode.FILE_TOO_LARGE,
        422: ErrorCode.UNREADABLE_PDF,
        502: ErrorCode.LLM_UNAVAILABLE,
        503: ErrorCode.LLM_NOT_CONFIGURED,
        504: ErrorCode.LLM_TIMEOUT,
    }.get(exc.status_code, ErrorCode.INTERNAL_ERROR)
    return JSONResponse(
        status_code=exc.status_code,
        content=_error_body(fallback, str(exc.detail), exc.status_code),
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Pydantic/form validation failures, in the same envelope as everything else."""
    first = exc.errors()[0] if exc.errors() else {}
    field = ".".join(str(p) for p in first.get("loc", []) if p != "body")
    message = first.get("msg", "Request validation failed.")
    if field:
        message = f"{field}: {message}"
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content=_error_body(ErrorCode.VALIDATION_ERROR, message, 422),
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Last resort: log the traceback, never leak internals to the client."""
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content=_error_body(
            ErrorCode.INTERNAL_ERROR,
            "An unexpected server error occurred. Please try again.",
            500,
        ),
    )


def _resolve_upload(stored_name: str) -> str:
    """
    Resolve a stored filename to an absolute path inside UPLOAD_DIR.

    Legacy rows hold absolute paths from the dev machine; newer rows hold a
    bare filename. Normalising here keeps old documents working after deploy,
    and confines every lookup to UPLOAD_DIR so a crafted value can't escape it.
    """
    if not stored_name:
        return ""
    candidate = os.path.abspath(os.path.join(UPLOAD_DIR, os.path.basename(stored_name)))
    if os.path.commonpath([candidate, UPLOAD_DIR]) != UPLOAD_DIR:
        return ""
    return candidate


def _probe_pdf(contents: bytes) -> list:
    """
    Open the uploaded bytes with PyMuPDF before accepting the upload.

    Analysis itself runs in a background task, which cannot return an HTTP
    status. Probing here lets a corrupted, encrypted or image-only PDF fail
    with a 422 the client can act on, instead of a 202 followed by a FAILED
    poll several seconds later.

    Returns the extracted blocks (so the caller can tell "opened but empty"
    apart from "could not open"); raises PdfReadError if unreadable.
    """
    tmp_path = os.path.join(UPLOAD_DIR, f".probe_{uuid.uuid4().hex}.pdf")
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(contents)
        return extract_text_with_bounding_boxes(tmp_path)
    except OSError as exc:
        # Can't write scratch space — a storage problem, not a bad PDF.
        logger.exception("Could not write probe file")
        raise ApiError(
            500, ErrorCode.STORAGE_ERROR,
            "The document could not be saved on the server. Please try again.",
        ) from exc
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


async def process_document_task(doc_id: int, file_path: str, mode: str):
    """Background analysis. Records FAILED with a reason instead of failing silently."""
    db: Session = SessionLocal()
    try:
        blocks = extract_text_with_bounding_boxes(file_path)
        result = await analyze_contract_clauses(blocks, mode)

        doc = db.query(models.Document).filter(models.Document.id == doc_id).first()
        if not doc:
            logger.warning("Document %s vanished before analysis completed", doc_id)
            return

        doc.status = "COMPLETED"
        doc.risk_score = float(result.get("risk_score", 0.0))
        doc.analysis_summary = result.get("analysis_summary", "")
        doc.error_message = None

        for c in result.get("clauses", []):
            db.add(models.Clause(
                document_id=doc.id,
                clause_type=c.get("type", "OTHER"),
                severity=c.get("severity", "CAUTION"),
                content=c.get("text", ""),
                legal_basis=c.get("legal_basis", ""),
                suggested_clause=c.get("suggested_clause", ""),
                bounding_box=c.get("bbox"),
                page=c.get("page", 1),
                fairness_score=int(c.get("fairness_score", 50)),
                plain_explanation=c.get("explanation", ""),
                is_red_flag=c.get("severity") in ("FRAUD", "ALERT"),
            ))
        db.commit()
        logger.info("Document %s analysed: %s clause(s)", doc_id, len(result.get("clauses", [])))

    except AnalysisError as exc:
        db.rollback()
        _mark_failed(db, doc_id, str(exc), getattr(exc, "code", "ANALYSIS_FAILED"))
    except PdfReadError as exc:
        db.rollback()
        _mark_failed(db, doc_id, str(exc), ErrorCode.UNREADABLE_PDF)
    except (FileNotFoundError, ValueError) as exc:
        db.rollback()
        _mark_failed(db, doc_id, str(exc), ErrorCode.INTERNAL_ERROR)
    except Exception:
        db.rollback()
        # Full traceback goes to the logs; the user gets a safe message.
        logger.exception("Unexpected failure analysing document %s", doc_id)
        _mark_failed(
            db, doc_id,
            "An unexpected error occurred while analysing this document. Please try again.",
            ErrorCode.INTERNAL_ERROR,
        )
    finally:
        db.close()


def _mark_failed(db: Session, doc_id: int, message: str, code: str = "ANALYSIS_FAILED"):
    """Record why analysis failed so /status can report it with a stable code."""
    try:
        doc = db.query(models.Document).filter(models.Document.id == doc_id).first()
        if doc:
            doc.status = "FAILED"
            # The column stores one string; prefix the code so the reason
            # survives without a schema migration.
            doc.error_message = f"[{code}] {message}"[:500]
            db.commit()
        logger.error("Document %s failed (%s): %s", doc_id, code, message)
    except Exception:
        logger.exception("Could not record failure for document %s", doc_id)


def _split_error(stored: str) -> tuple:
    """Split a stored '[CODE] message' back into (code, message)."""
    if stored and stored.startswith("[") and "] " in stored:
        code, _, message = stored[1:].partition("] ")
        return code, message
    return "ANALYSIS_FAILED", stored or "Analysis failed."


@app.get("/api/v1/health")
def health():
    return {"status": "ok", "llm_configured": bool(GROQ_API_KEY)}


@app.post("/api/v1/analyze", status_code=202)
async def analyze_pdf(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    mode: str = Form("Personal"),
    db: Session = Depends(get_db),
):
    if mode not in VALID_MODES:
        raise ApiError(
            400, ErrorCode.INVALID_MODE,
            f"Invalid mode. Expected one of {', '.join(VALID_MODES)}.",
        )

    filename = file.filename or "document.pdf"
    if not filename.lower().endswith(".pdf"):
        raise ApiError(400, ErrorCode.INVALID_FILE_TYPE, "Only PDF files are supported.")

    try:
        contents = await file.read()
    except Exception as exc:
        logger.exception("Failed to read uploaded file %s", filename)
        raise ApiError(
            400, ErrorCode.INVALID_FILE_TYPE,
            "The uploaded file could not be read. Please try again.",
        ) from exc

    if not contents:
        raise ApiError(400, ErrorCode.EMPTY_FILE, "The uploaded file is empty.")
    if len(contents) > MAX_UPLOAD_BYTES:
        raise ApiError(
            413, ErrorCode.FILE_TOO_LARGE,
            f"File too large. Maximum size is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
        )
    if not contents.startswith(b"%PDF"):
        raise ApiError(
            400, ErrorCode.INVALID_PDF,
            "This file is not a valid PDF. It may be renamed or corrupted.",
        )

    # Reject a structurally broken PDF here, while we can still answer with a
    # status code. Once analysis is backgrounded the client only sees FAILED,
    # so a file PyMuPDF cannot open at all is far more useful caught now.
    try:
        probe_blocks = _probe_pdf(contents)
    except PdfReadError as exc:
        raise ApiError(422, ErrorCode.UNREADABLE_PDF, str(exc)) from exc

    if not probe_blocks:
        raise ApiError(
            422, ErrorCode.UNREADABLE_PDF,
            "No readable text found in this PDF. It may be a scanned image — "
            "please upload a text-based PDF.",
        )

    doc = models.Document(title=filename, mode=mode, status="PROCESSING")
    db.add(doc)
    db.commit()
    db.refresh(doc)

    # Store only the basename; the directory comes from config at read time so
    # the same row works on any machine or dyno.
    stored_name = f"{doc.id}_{uuid.uuid4().hex[:8]}.pdf"
    abs_path = os.path.join(UPLOAD_DIR, stored_name)
    try:
        with open(abs_path, "wb") as fh:
            fh.write(contents)
    except OSError as exc:
        # The row would otherwise point at a file that was never written.
        logger.exception("Could not write upload for document %s", doc.id)
        db.delete(doc)
        db.commit()
        raise ApiError(
            500, ErrorCode.STORAGE_ERROR,
            "The document could not be saved on the server. Please try again.",
        ) from exc

    doc.file_path = stored_name
    db.commit()

    background_tasks.add_task(process_document_task, doc.id, abs_path, mode)

    return {
        "status": "success",
        "doc_id": doc.id,
        "mode": mode,
        "message": "Document analysis started.",
    }


@app.get("/api/v1/status/{doc_id}")
def check_status(doc_id: int, db: Session = Depends(get_db)):
    doc = db.query(models.Document).filter(models.Document.id == doc_id).first()
    if not doc:
        raise ApiError(
            404, ErrorCode.DOCUMENT_NOT_FOUND,
            f"No document found with id {doc_id}.",
        )

    if doc.status == "FAILED":
        code, message = _split_error(doc.error_message)
        return {
            "status": "FAILED",
            "error": message,
            "error_code": code,
        }

    if doc.status != "COMPLETED":
        return {"status": doc.status}

    clauses = (
        db.query(models.Clause)
        .filter(models.Clause.document_id == doc_id)
        .order_by(models.Clause.fairness_score.asc())
        .all()
    )
    return {
        "status": "COMPLETED",
        "data": {
            "risk_score": doc.risk_score,
            "mode": doc.mode,
            "title": doc.title,
            "analysis_summary": doc.analysis_summary or f"{len(clauses)} risk(s) detected.",
            "clauses": [
                {
                    "id": c.id,
                    "type": c.clause_type,
                    "severity": c.severity or "CAUTION",
                    "text": c.content,
                    "bbox": c.bounding_box,
                    "legal_basis": c.legal_basis or "",
                    "suggested_clause": c.suggested_clause or "",
                    "explanation": c.plain_explanation or "",
                    "fairness_score": (
                        c.fairness_score if c.fairness_score is not None else 50
                    ),
                    "page": c.page or 1,
                }
                for c in clauses
            ],
        },
    }


@app.get("/api/v1/file/{doc_id}")
def get_document_file(doc_id: int, db: Session = Depends(get_db)):
    doc = db.query(models.Document).filter(models.Document.id == doc_id).first()
    if not doc:
        raise ApiError(
            404, ErrorCode.DOCUMENT_NOT_FOUND,
            f"No document found with id {doc_id}.",
        )

    path = _resolve_upload(doc.file_path)
    if not path or not os.path.exists(path):
        raise ApiError(
            404, ErrorCode.FILE_NOT_FOUND,
            "The document file is no longer available on the server.",
        )

    return FileResponse(path, media_type="application/pdf", filename=doc.title or "document.pdf")


@app.delete("/api/v1/document/{doc_id}", status_code=204)
def delete_document(doc_id: int, db: Session = Depends(get_db)):
    doc = db.query(models.Document).filter(models.Document.id == doc_id).first()
    if not doc:
        raise ApiError(
            404, ErrorCode.DOCUMENT_NOT_FOUND,
            f"No document found with id {doc_id}.",
        )

    path = _resolve_upload(doc.file_path)
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            logger.exception("Could not delete file for document %s", doc_id)

    db.delete(doc)
    db.commit()
    return None


class ChatRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)


@app.post("/api/v1/chat/{doc_id}")
async def chat_with_document(
    doc_id: int, request: ChatRequest, db: Session = Depends(get_db)
):
    if not GROQ_API_KEY:
        raise ApiError(
            503, ErrorCode.LLM_NOT_CONFIGURED,
            "The legal assistant is not configured on this server.",
        )

    doc = db.query(models.Document).filter(models.Document.id == doc_id).first()
    if not doc:
        raise ApiError(
            404, ErrorCode.DOCUMENT_NOT_FOUND,
            f"No document found with id {doc_id}.",
        )

    path = _resolve_upload(doc.file_path)
    if not path or not os.path.exists(path):
        raise ApiError(
            404, ErrorCode.FILE_NOT_FOUND,
            "The document file is no longer available for chat.",
        )

    try:
        blocks = extract_text_with_bounding_boxes(path)
    except PdfReadError as exc:
        raise ApiError(422, ErrorCode.UNREADABLE_PDF, str(exc)) from exc
    except Exception as exc:
        logger.exception("Text extraction failed during chat for document %s", doc_id)
        raise ApiError(
            422, ErrorCode.UNREADABLE_PDF,
            "Could not read the text of this document.",
        ) from exc

    full_text = "\n".join(b["text"] for b in blocks)[:24000]

    # Ground the assistant in the analysis already produced, so answers about
    # risk stay consistent with what the user sees in the risk feed.
    clauses = db.query(models.Clause).filter(models.Clause.document_id == doc_id).all()
    if clauses:
        findings = "\n".join(
            f"- [{c.severity}] {c.clause_type}: {c.plain_explanation} "
            f"(Basis: {c.legal_basis})"
            for c in clauses
        )
        full_text += f"\n\nPREVIOUSLY IDENTIFIED RISKS IN THIS DOCUMENT:\n{findings}"

    try:
        client = AsyncGroq(api_key=GROQ_API_KEY, timeout=LLM_TIMEOUT_SECONDS)
        response = await asyncio.wait_for(
            client.chat.completions.create(
                model=GROQ_MODEL,
                messages=[
                    {"role": "system",
                     "content": build_chat_prompt(doc.mode or "Personal", full_text)},
                    {"role": "user", "content": request.query},
                ],
                temperature=0.2,
            ),
            timeout=LLM_TIMEOUT_SECONDS,
        )
    except (asyncio.TimeoutError, TimeoutError) as exc:
        # 504: the upstream model did not answer in time.
        logger.warning("Chat completion timed out for document %s", doc_id)
        raise ApiError(
            504, ErrorCode.LLM_TIMEOUT,
            "The legal assistant took too long to respond. Please try again.",
        ) from exc
    except Exception as exc:
        # 502: we reached the upstream service but it failed.
        logger.exception("Chat completion failed for document %s", doc_id)
        raise ApiError(
            502, ErrorCode.LLM_UNAVAILABLE,
            "The legal assistant is temporarily unavailable. Please try again.",
        ) from exc

    try:
        return {"answer": response.choices[0].message.content}
    except (AttributeError, IndexError, TypeError) as exc:
        # The SDK returned a shape we don't recognise.
        logger.exception("Unexpected chat response shape for document %s", doc_id)
        raise ApiError(
            502, ErrorCode.LLM_UNAVAILABLE,
            "The legal assistant returned an unreadable response. Please try again.",
        ) from exc
