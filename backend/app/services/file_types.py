"""File type detection. Kept free of PDF and imaging imports so the server stays small."""


class PdfReadError(Exception):
    """The file could not be read. The message is safe to show the user."""

    def __init__(self, message: str, code: str = "UNREADABLE_PDF"):
        super().__init__(message)
        self.code = code


def detect_type(data: bytes):
    """Identify a file from its first bytes. Returns None if it is not allowed."""
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None
