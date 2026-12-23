"""Error codes and the exception type behind every API error response."""
from fastapi import HTTPException


class ErrorCode:
    """Stable machine-readable codes. The message may change; these must not."""

    INVALID_MODE = "INVALID_MODE"
    INVALID_FILE_TYPE = "INVALID_FILE_TYPE"
    EMPTY_FILE = "EMPTY_FILE"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    TOO_MANY_PAGES = "TOO_MANY_PAGES"
    UNREADABLE_PDF = "UNREADABLE_PDF"
    UNREADABLE_IMAGE = "UNREADABLE_IMAGE"
    OCR_UNAVAILABLE = "OCR_UNAVAILABLE"
    PROCESSING_TIMEOUT = "PROCESSING_TIMEOUT"
    DOCUMENT_NOT_FOUND = "DOCUMENT_NOT_FOUND"
    FILE_NOT_FOUND = "FILE_NOT_FOUND"
    LLM_UNAVAILABLE = "LLM_UNAVAILABLE"
    LLM_BUSY = "LLM_BUSY"
    LLM_TIMEOUT = "LLM_TIMEOUT"
    LLM_NOT_CONFIGURED = "LLM_NOT_CONFIGURED"
    DATABASE_UNAVAILABLE = "DATABASE_UNAVAILABLE"
    SERVER_BUSY = "SERVER_BUSY"
    RATE_LIMITED = "RATE_LIMITED"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ApiError(HTTPException):
    """An HTTPException that also carries a stable error code."""

    def __init__(self, status_code: int, code: str, message: str, headers: dict = None):
        super().__init__(status_code=status_code, detail=message, headers=headers)
        self.code = code


def error_body(code: str, message: str, status_code: int) -> dict:
    return {"error": {"code": code, "message": message, "status": status_code}}
