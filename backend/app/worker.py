"""
Reads one untrusted file in a separate process.

Started by services/sandbox.py. The file arrives on stdin and results leave on
stdout as JSON lines. Running apart from the server means a file that hangs or
crashes the parser can be killed, and its memory goes back to the system.
"""
import base64
import json
import os
import sys

MEMORY_LIMIT_BYTES = 400 * 1024 * 1024


def _limit_memory():
    try:
        import resource
    except ImportError:  # Windows
        return
    resource.setrlimit(resource.RLIMIT_DATA, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))


def main():
    # Libraries sometimes print to stdout, so keep a private copy for results.
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)

    def emit(message):
        out.write(json.dumps(message) + "\n")
        out.flush()

    _limit_memory()
    from .services.file_types import PdfReadError
    from .services.pdf_extractor import check_pdf, extract_document, image_to_pdf

    command, max_pages = sys.argv[1], int(sys.argv[2])
    data = sys.stdin.buffer.read()

    def encoded(pdf):
        return None if pdf is None else base64.b64encode(pdf).decode()

    try:
        if command == "check-pdf":
            emit({"result": {"pages": check_pdf(data, max_pages)}})
        elif command == "image-to-pdf":
            emit({"result": {"pdf": encoded(image_to_pdf(data))}})
        else:
            result = extract_document(
                data, on_page=lambda number, total: emit({"page": number, "total": total})
            )
            result["pdf"] = encoded(result["pdf"])
            emit({"result": result})
    except PdfReadError as exc:
        emit({"error": str(exc), "code": exc.code})
    except MemoryError:
        emit({"error": "This file needs too much memory to read.", "code": "UNREADABLE_PDF"})


if __name__ == "__main__":
    main()
