import asyncio
import logging
import re
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import (
    FastAPI, Request, UploadFile, File, Form, BackgroundTasks, Depends, Response, status,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import database, models
from .config import (
    ALLOWED_ORIGIN_REGEX, ALLOWED_ORIGINS, ANALYZE_LIMIT_PER_HOUR, CHAT_LIMIT_PER_MINUTE,
    DATABASE_CONFIGURED, DELETE_LIMIT_PER_MINUTE, ENABLE_DOCS, GROQ_API_KEY,
    MAX_ACTIVE_DOCUMENTS, MAX_CHAT_CHARS, MAX_STORED_BYTES, MAX_UPLOAD_BYTES,
    RETENTION_HOURS, VALID_MODES,
)
from .database import SessionLocal, get_db, init_db
from .errors import ApiError, ErrorCode, error_body
from .security import GuardMiddleware, RateLimiter
from .services import llm, sandbox
from .services.clause_analyzer import analyze_contract_clauses
from .services.file_types import PdfReadError, detect_type
from .services.indian_law import build_chat_prompt, wrap_document
from .services.llm import AnalysisError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("rakshak")

DB_RETRY_SECONDS = 30
LOW_OCR_CONFIDENCE = 60


def delete_expired(db: Session) -> int:
    """Delete documents past the retention period, with their clauses."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=RETENTION_HOURS)
    # Rows without a date come from old versions of the app.
    expired = (models.Document.created_at < cutoff) | (models.Document.created_at.is_(None))
    expired_ids = select(models.Document.id).where(expired)
    db.query(models.Clause).filter(models.Clause.document_id.in_(expired_ids)).delete(
        synchronize_session=False
    )
    count = db.query(models.Document).filter(expired).delete(synchronize_session=False)
    db.commit()
    if count:
        logger.info("Deleted %s expired document(s)", count)
    return count


def fail_interrupted(db: Session):
    """Analysis runs in this process, so anything still running at startup is dead."""
    db.query(models.Document).filter(
        models.Document.status.in_(("PENDING", "PROCESSING"))
    ).update({
        "status": "FAILED",
        "error_message": "[INTERNAL_ERROR] The server restarted while reading this "
                         "document. Please upload it again.",
    }, synchronize_session=False)
    db.commit()


def prepare_database():
    init_db()
    with SessionLocal() as db:
        fail_interrupted(db)
        delete_expired(db)


async def _keep_trying_database():
    while True:
        await asyncio.sleep(DB_RETRY_SECONDS)
        try:
            await asyncio.to_thread(prepare_database)
            return
        except Exception:
            logger.warning("Database still unavailable, retrying in %ss", DB_RETRY_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # A missing or wrong setting is reported on /health instead of stopping the server.
    if not GROQ_API_KEY:
        logger.warning("GROQ_API_KEY is not set: analysis and chat are disabled")
    if not DATABASE_CONFIGURED:
        logger.warning("DATABASE_URL is not set: using a local SQLite file")
    retry = None
    try:
        await asyncio.to_thread(prepare_database)
    except Exception:
        retry = asyncio.create_task(_keep_trying_database())
    yield
    if retry:
        retry.cancel()


app = FastAPI(
    title="Rakshak AI API",
    version="2.1.0",
    lifespan=lifespan,
    docs_url="/docs" if ENABLE_DOCS else None,
    redoc_url="/redoc" if ENABLE_DOCS else None,
    openapi_url="/openapi.json" if ENABLE_DOCS else None,
)

# The last one added runs first, so CORS headers are set on every response.
app.add_middleware(GuardMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=ALLOWED_ORIGIN_REGEX,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type"],
)

limit_analyze = RateLimiter(
    ANALYZE_LIMIT_PER_HOUR, 3600,
    "You have uploaded a lot of documents recently. Please try again later.",
)
limit_chat = RateLimiter(
    CHAT_LIMIT_PER_MINUTE, 60,
    "You are sending questions too quickly. Please wait a minute.",
)
limit_delete = RateLimiter(
    DELETE_LIMIT_PER_MINUTE, 60, "Too many requests. Please wait a minute.",
)


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError):
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(exc.code, exc.detail, exc.status_code),
        headers=exc.headers,
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """Give plain HTTPExceptions (and FastAPI's own 404/405) the same envelope."""
    fallback = {
        400: ErrorCode.VALIDATION_ERROR,
        404: ErrorCode.DOCUMENT_NOT_FOUND,
        405: ErrorCode.VALIDATION_ERROR,
    }.get(exc.status_code, ErrorCode.INTERNAL_ERROR)
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(fallback, str(exc.detail), exc.status_code),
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
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content=error_body(ErrorCode.VALIDATION_ERROR, message, 422),
    )


# One file is read at a time: OCR would not fit in 512 MB twice.
_extract_lock = threading.Lock()


def process_document(doc_id: int):
    """Background analysis. Records FAILED with a reason instead of failing silently."""
    try:
        with SessionLocal() as db:
            doc = db.get(models.Document, doc_id)
            if not doc:
                return
            data, mode = doc.pdf_bytes, doc.mode

        def on_page(number, total):
            _set_progress(doc_id, f"Reading page {number} of {total}")

        with _extract_lock:
            extracted = sandbox.extract(data, on_page)
        del data

        _set_progress(doc_id, "Checking clauses against Indian law")
        blocks = extracted["blocks"]
        result = asyncio.run(analyze_contract_clauses(blocks, mode))

        with SessionLocal() as db:
            doc = db.get(models.Document, doc_id)
            if not doc:
                logger.warning("Document %s was deleted before analysis completed", doc_id)
                return
            doc.status = "COMPLETED"
            doc.progress = None
            doc.risk_score = float(result.get("risk_score", 0.0))
            doc.analysis_summary = result.get("analysis_summary", "")
            # Postgres text columns reject NUL characters.
            doc.extracted_text = "\n".join(b["text"] for b in blocks).replace("\x00", "")
            doc.ocr_pages = extracted["ocr_pages"]
            doc.ocr_confidence = extracted["ocr_confidence"]
            if extracted["pdf"]:
                doc.pdf_bytes = extracted["pdf"]
            for c in result.get("clauses", []):
                db.add(models.Clause(
                    document_id=doc.id,
                    clause_type=c.get("type", "OTHER"),
                    severity=c.get("severity", "CAUTION"),
                    content=c.get("text", "").replace("\x00", ""),
                    legal_basis=c.get("legal_basis", "").replace("\x00", ""),
                    suggested_clause=c.get("suggested_clause", "").replace("\x00", ""),
                    bounding_box=c.get("bbox"),
                    page=c.get("page", 1),
                    fairness_score=int(c.get("fairness_score", 50)),
                    plain_explanation=c.get("explanation", "").replace("\x00", ""),
                    is_red_flag=c.get("severity") in ("FRAUD", "ALERT"),
                ))
            db.commit()
        logger.info("Document %s analysed: %s clause(s)", doc_id, len(result.get("clauses", [])))

    except (AnalysisError, PdfReadError) as exc:
        _mark_failed(doc_id, str(exc), exc.code)
    except Exception:
        logger.exception("Unexpected failure analysing document %s", doc_id)
        _mark_failed(
            doc_id,
            "An unexpected error occurred while analysing this document. Please try again.",
            ErrorCode.INTERNAL_ERROR,
        )


def _set_progress(doc_id: int, message: str):
    try:
        with SessionLocal() as db:
            db.query(models.Document).filter(models.Document.id == doc_id).update(
                {"progress": message}
            )
            db.commit()
    except Exception:
        # Losing a progress message is no reason to fail the analysis.
        logger.warning("Could not update progress for document %s", doc_id)


def _mark_failed(doc_id: int, message: str, code: str):
    """Record why analysis failed so /status can report it with a stable code."""
    logger.error("Document %s failed (%s): %s", doc_id, code, message)
    try:
        with SessionLocal() as db:
            db.query(models.Document).filter(models.Document.id == doc_id).update({
                "status": "FAILED",
                "progress": None,
                # The column stores one string, so the code goes in as a prefix.
                "error_message": f"[{code}] {message}"[:500],
            })
            db.commit()
    except Exception:
        logger.exception("Could not record failure for document %s", doc_id)


def _split_error(stored: str) -> tuple:
    """Split a stored '[CODE] message' back into (code, message)."""
    if stored and stored.startswith("[") and "] " in stored:
        code, _, message = stored[1:].partition("] ")
        return code, message
    return "ANALYSIS_FAILED", stored or "Analysis failed."


def _clean_title(filename: str) -> str:
    """Drop any path and control characters from the uploaded filename."""
    name = re.split(r"[\\/]", filename or "")[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip()
    return name[:120] or "document"


def _get_document(db: Session, public_id: str) -> models.Document:
    doc = db.query(models.Document).filter(models.Document.public_id == public_id).first()
    if not doc:
        raise ApiError(
            404, ErrorCode.DOCUMENT_NOT_FOUND,
            "This document was not found. It may have been deleted.",
        )
    return doc


def _reject_if_full(db: Session):
    active = db.query(models.Document).filter(models.Document.status == "PROCESSING").count()
    stored = db.query(func.sum(func.length(models.Document.pdf_bytes))).scalar() or 0
    if active >= MAX_ACTIVE_DOCUMENTS or stored >= MAX_STORED_BYTES:
        raise ApiError(
            503, ErrorCode.SERVER_BUSY,
            "The server is busy with other documents. Please try again in a few minutes.",
        )


@app.get("/api/v1/health")
def health():
    # Does not query the database, so health checks do not keep Neon awake.
    problems = []
    if not GROQ_API_KEY:
        problems.append("GROQ_API_KEY is not set, so analysis and chat are disabled.")
    if not DATABASE_CONFIGURED:
        problems.append("DATABASE_URL is not set, so documents are lost on restart.")
    elif not database.is_ready():
        problems.append("The database is not reachable. Check DATABASE_URL.")
    return {
        "status": "ok",
        "llm_configured": bool(GROQ_API_KEY),
        "database_configured": DATABASE_CONFIGURED,
        "database_ready": database.is_ready(),
        "problems": problems,
    }


@app.post("/api/v1/analyze", status_code=202, dependencies=[Depends(limit_analyze)])
def analyze_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    mode: str = Form("Personal", max_length=20),
    db: Session = Depends(get_db),
):
    if mode not in VALID_MODES:
        raise ApiError(
            400, ErrorCode.INVALID_MODE,
            f"Invalid mode. Expected one of {', '.join(VALID_MODES)}.",
        )

    contents = file.file.read(MAX_UPLOAD_BYTES + 1)
    if not contents:
        raise ApiError(400, ErrorCode.EMPTY_FILE, "The uploaded file is empty.")
    if len(contents) > MAX_UPLOAD_BYTES:
        raise ApiError(
            413, ErrorCode.FILE_TOO_LARGE,
            f"File too large. Maximum size is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
        )
    file_type = detect_type(contents)
    if not file_type:
        raise ApiError(
            400, ErrorCode.INVALID_FILE_TYPE,
            "This is not a PDF, PNG, JPG or WEBP file. It may be renamed or corrupted.",
        )

    delete_expired(db)
    _reject_if_full(db)

    # Broken files are refused here, while there is still a status code to send.
    try:
        pdf = sandbox.prepare_upload(contents, file_type)
    except PdfReadError as exc:
        raise ApiError(422, exc.code, str(exc)) from exc

    doc = models.Document(
        title=_clean_title(file.filename), mode=mode, status="PROCESSING", pdf_bytes=pdf,
        progress="Waiting to start",
    )
    db.add(doc)
    db.commit()
    background_tasks.add_task(process_document, doc.id)

    return {
        "status": "success",
        "doc_id": doc.public_id,
        "mode": mode,
        "message": "Document analysis started.",
    }


@app.get("/api/v1/status/{public_id}")
def check_status(public_id: str, db: Session = Depends(get_db)):
    doc = _get_document(db, public_id)

    if doc.status == "FAILED":
        code, message = _split_error(doc.error_message)
        return {"status": "FAILED", "error": message, "error_code": code}
    if doc.status != "COMPLETED":
        return {"status": doc.status, "progress": doc.progress}

    clauses = (
        db.query(models.Clause)
        .filter(models.Clause.document_id == doc.id)
        .order_by(models.Clause.fairness_score.asc(), models.Clause.id.asc())
        .all()
    )
    ocr_pages = doc.ocr_pages or 0
    return {
        "status": "COMPLETED",
        "data": {
            "risk_score": doc.risk_score,
            "mode": doc.mode,
            "title": doc.title,
            "analysis_summary": doc.analysis_summary or f"{len(clauses)} risk(s) detected.",
            "ocr_pages": ocr_pages,
            "ocr_confidence": doc.ocr_confidence,
            "ocr_low_confidence": bool(
                ocr_pages and (doc.ocr_confidence or 0) < LOW_OCR_CONFIDENCE
            ),
            "clauses": [
                {
                    "id": number,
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
                for number, c in enumerate(clauses, start=1)
            ],
        },
    }


@app.get("/api/v1/file/{public_id}")
def get_document_file(public_id: str, db: Session = Depends(get_db)):
    doc = _get_document(db, public_id)
    if not doc.pdf_bytes:
        raise ApiError(
            404, ErrorCode.FILE_NOT_FOUND,
            "The document file is no longer available on the server.",
        )
    # Images are stored as PDF, so the served name always ends in .pdf.
    name = re.sub(r"\.(pdf|png|jpe?g|webp)$", "", doc.title or "", flags=re.I) or "document"
    return Response(
        content=doc.pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(name, safe='')}.pdf"},
    )


@app.delete(
    "/api/v1/document/{public_id}", status_code=204, dependencies=[Depends(limit_delete)]
)
def delete_document(public_id: str, db: Session = Depends(get_db)):
    db.delete(_get_document(db, public_id))
    db.commit()


class ChatRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)


def _chat_context(public_id: str) -> tuple:
    """Return (mode, document text plus the risks already shown to the user)."""
    with SessionLocal() as db:
        doc = _get_document(db, public_id)
        if doc.status != "COMPLETED" or not doc.extracted_text:
            raise ApiError(
                409, ErrorCode.FILE_NOT_FOUND,
                "This document has not been analysed yet, so there is nothing to ask about.",
            )
        text = doc.extracted_text
        if len(text) > MAX_CHAT_CHARS:
            text = text[:MAX_CHAT_CHARS] + "\n[The rest of this long document is not shown.]"
        clauses = db.query(models.Clause).filter(models.Clause.document_id == doc.id).all()
        if clauses:
            findings = "\n".join(
                f"- [{c.severity}] {c.clause_type}: {c.plain_explanation} "
                f"(Basis: {c.legal_basis})"
                for c in clauses
            )
            text += f"\n\nPREVIOUSLY IDENTIFIED RISKS IN THIS DOCUMENT:\n{findings}"
        return doc.mode or "Personal", text


@app.post("/api/v1/chat/{public_id}", dependencies=[Depends(limit_chat)])
async def chat_with_document(public_id: str, request: ChatRequest):
    if not GROQ_API_KEY:
        raise ApiError(
            503, ErrorCode.LLM_NOT_CONFIGURED,
            "The legal assistant is not configured on this server.",
        )
    await asyncio.to_thread(init_db)
    mode, document_text = await asyncio.to_thread(_chat_context, public_id)

    try:
        answer = await llm.ask(
            [
                {"role": "system", "content": build_chat_prompt(mode)},
                {"role": "user", "content": wrap_document(document_text)},
                {"role": "user", "content": request.query},
            ],
            temperature=0.2,
        )
    except AnalysisError as exc:
        http_status = {"LLM_BUSY": 429, "LLM_TIMEOUT": 504}.get(exc.code, 502)
        raise ApiError(http_status, exc.code, str(exc)) from exc
    return {"answer": answer}
