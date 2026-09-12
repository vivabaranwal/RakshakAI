"""
Tests for the PDF text/bounding-box extractor.

These build real PDFs with PyMuPDF rather than mocking it, because the thing
worth testing is that our extraction produces the coordinates the frontend
draws highlights from. A mocked fitz would only assert that we call the API we
already know we call.
"""

import pytest

import fitz  # PyMuPDF

from app.services.pdf_extractor import PdfReadError, extract_text_with_bounding_boxes

CLAUSE_TEXT = (
    "1. NON-COMPETE. Upon termination the Employee shall not engage in any "
    "similar business anywhere in India for three (3) years."
)


def _write_pdf(path, blocks=(CLAUSE_TEXT,), encrypt_password=None):
    """Create a small text PDF on disk and return its path."""
    doc = fitz.open()
    page = doc.new_page()  # default A4-ish: 595 x 842
    y = 60
    for text in blocks:
        page.insert_textbox(fitz.Rect(50, y, 545, y + 120), text, fontsize=11, fontname="helv")
        y += 130
    if encrypt_password:
        doc.save(
            str(path),
            encryption=fitz.PDF_ENCRYPT_AES_256,
            owner_pw=encrypt_password,
            user_pw=encrypt_password,
        )
    else:
        doc.save(str(path))
    doc.close()
    return str(path)


# -- Success ------------------------------------------------------------------

def test_extracts_text_with_bounding_boxes_and_page_size(tmp_path):
    """Each block carries its text, 1-based page, and bbox plus page dimensions."""
    path = _write_pdf(tmp_path / "contract.pdf")

    blocks = extract_text_with_bounding_boxes(path)

    assert blocks, "a text PDF must yield at least one block"
    first = blocks[0]

    assert "NON-COMPETE" in first["text"]
    assert first["page"] == 1, "pages are 1-based for display"

    bbox = first["bbox"]
    # x1,y1 is top-left and x2,y2 bottom-right, in PDF points.
    assert bbox["x2"] > bbox["x1"]
    assert bbox["y2"] > bbox["y1"]

    # The page size must travel with the box, or the frontend cannot scale the
    # highlight to whatever zoom the viewer is at.
    assert bbox["width"] == pytest.approx(595, abs=2)
    assert bbox["height"] == pytest.approx(842, abs=2)

    # The box has to sit within the page for the overlay to land correctly.
    assert 0 <= bbox["x1"] <= bbox["width"]
    assert 0 <= bbox["y1"] <= bbox["height"]


def test_multiple_blocks_keep_document_order(tmp_path):
    """
    Block order is the index the analyzer refers back to by block_index, so it
    must follow the document rather than an arbitrary internal ordering.
    """
    path = _write_pdf(
        tmp_path / "multi.pdf",
        blocks=[
            "1. FIRST CLAUSE. " + "This is the first substantive paragraph. " * 2,
            "2. SECOND CLAUSE. " + "This is the second substantive paragraph. " * 2,
        ],
    )

    blocks = extract_text_with_bounding_boxes(path)

    assert len(blocks) >= 2
    assert "FIRST CLAUSE" in blocks[0]["text"]
    assert "SECOND CLAUSE" in blocks[1]["text"]
    # Later blocks sit further down the page.
    assert blocks[1]["bbox"]["y1"] > blocks[0]["bbox"]["y1"]


def test_image_only_pdf_returns_no_blocks(tmp_path):
    """
    A scanned PDF has no text layer. Extraction succeeds but yields nothing,
    which is what lets the caller report "scanned image" rather than crashing.
    """
    doc = fitz.open()
    doc.new_page()  # a blank page: no text at all
    path = str(tmp_path / "scanned.pdf")
    doc.save(path)
    doc.close()

    assert extract_text_with_bounding_boxes(path) == []


# -- Failure ------------------------------------------------------------------

def test_corrupted_pdf_raises_readable_error(tmp_path):
    """
    A file with a PDF header but garbage body must raise PdfReadError with a
    message safe to show a user -- never a raw PyMuPDF error or a server path.
    """
    path = tmp_path / "corrupt.pdf"
    path.write_bytes(b"%PDF-1.4\nthis is not a real pdf body")

    with pytest.raises(PdfReadError) as exc_info:
        extract_text_with_bounding_boxes(str(path))

    message = str(exc_info.value)
    assert "corrupted" in message.lower() or "password" in message.lower()
    # The server-side path must not leak into a user-facing message.
    assert str(tmp_path) not in message


def test_missing_file_raises_readable_error(tmp_path):
    """A path that does not exist fails cleanly, not with a bare OSError."""
    with pytest.raises(PdfReadError) as exc_info:
        extract_text_with_bounding_boxes(str(tmp_path / "nope.pdf"))

    assert "could not be found" in str(exc_info.value).lower()


def test_password_protected_pdf_raises_readable_error(tmp_path):
    """
    An encrypted PDF must be reported as needing an unlocked copy, so the user
    knows what to do instead of seeing a generic failure.
    """
    path = _write_pdf(tmp_path / "locked.pdf", encrypt_password="secret123")

    with pytest.raises(PdfReadError) as exc_info:
        extract_text_with_bounding_boxes(path)

    message = str(exc_info.value).lower()
    assert "password" in message or "corrupted" in message
