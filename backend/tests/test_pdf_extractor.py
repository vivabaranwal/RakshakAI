"""Extraction runs on real PDFs, because the coordinates are what matters."""
import fitz  # PyMuPDF
import pytest

from app.services import ocr
from app.services.file_types import PdfReadError, detect_type
from app.services.pdf_extractor import check_pdf, extract_document, image_to_pdf

from . import samples


def test_extracts_text_with_bounding_boxes_and_page_size():
    result = extract_document(samples.text_pdf())
    first, second = result["blocks"]

    assert "SECURITY DEPOSIT" in first["text"]
    assert "LOCK-IN" in second["text"]
    assert first["page"] == 1
    box = first["bbox"]
    assert (box["width"], box["height"]) == (pytest.approx(595, abs=1), pytest.approx(842, abs=1))
    assert 55 < box["x1"] < 65 and 75 < box["y1"] < 100
    assert box["x2"] > box["x1"] and box["y2"] > box["y1"]
    assert second["bbox"]["y1"] > box["y2"]


def test_text_layer_skips_ocr(monkeypatch):
    def fail(*args):
        raise AssertionError("OCR must not run on a page with real text")

    monkeypatch.setattr(ocr, "read_page", fail)
    result = extract_document(samples.text_pdf())
    assert result["ocr_pages"] == 0
    assert result["ocr_confidence"] is None
    assert result["pdf"] is None


def test_rotation_flag_becomes_part_of_the_page():
    """pdf.js misplaces highlights on pages that carry a rotation flag."""
    original = samples.text_pdf(rotation=90)
    result = extract_document(original)
    before = fitz.open(stream=original)[0]
    after = fitz.open(stream=result["pdf"])[0]
    assert after.rotation == 0
    assert after.get_pixmap(dpi=40).samples == before.get_pixmap(dpi=40).samples

    box = result["blocks"][0]["bbox"]
    assert (box["width"], box["height"]) == (pytest.approx(842, abs=1), pytest.approx(595, abs=1))
    # The first paragraph is at the top, which a clockwise turn moves to the right.
    assert box["x1"] > 700


def test_blank_page_is_not_sent_to_ocr():
    doc = fitz.open()
    doc.new_page()
    result = extract_document(doc.tobytes())
    assert result["blocks"] == [] and result["ocr_pages"] == 0


def test_scan_without_tesseract_gives_a_clear_error(monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: False)
    with pytest.raises(PdfReadError) as exc:
        extract_document(samples.scanned_pdf())
    assert exc.value.code == "OCR_UNAVAILABLE"


def test_reports_progress_per_page():
    seen = []
    extract_document(samples.text_pdf(pages=3), on_page=lambda n, total: seen.append((n, total)))
    assert seen == [(1, 3), (2, 3), (3, 3)]


@pytest.mark.parametrize("data", [b"%PDF-1.4\ngarbage", b"%PDF-1.7\n" + b"\x00" * 5000])
def test_corrupt_pdf_is_refused(data):
    with pytest.raises(PdfReadError, match="corrupted"):
        check_pdf(data, 30)


def test_encrypted_pdf_is_refused():
    with pytest.raises(PdfReadError, match="password"):
        check_pdf(samples.encrypted_pdf(), 30)


def test_page_cap():
    assert check_pdf(samples.text_pdf(pages=3), 3) == 3
    with pytest.raises(PdfReadError) as exc:
        check_pdf(samples.text_pdf(pages=4), 3)
    assert exc.value.code == "TOO_MANY_PAGES"


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_image_becomes_one_page_pdf(fmt):
    data = samples.image_bytes(samples.page_image(dpi=100), fmt)
    assert detect_type(data) == fmt.lower()
    pdf = image_to_pdf(data)
    assert detect_type(pdf) == "pdf"
    assert check_pdf(pdf, 1) == 1


def test_image_exif_rotation_is_applied():
    img = samples.page_image(dpi=100, turn=90)
    exif = img.getexif()
    exif[0x0112] = 6  # the camera was held sideways
    doc = fitz.open(stream=image_to_pdf(samples.image_bytes(img, "JPEG", exif=exif)))
    assert doc[0].rect.height > doc[0].rect.width


def test_decompression_bomb_is_refused():
    from PIL import Image

    bomb = samples.image_bytes(Image.new("1", (20000, 20000)), "PNG")
    assert len(bomb) < 100_000
    with pytest.raises(PdfReadError, match="too large"):
        image_to_pdf(bomb)


def test_truncated_image_is_refused():
    data = samples.image_bytes(samples.page_image(dpi=100), "PNG")
    with pytest.raises(PdfReadError) as exc:
        image_to_pdf(data[: len(data) // 2])
    assert exc.value.code == "UNREADABLE_IMAGE"


@pytest.mark.parametrize("data", [b"MZ\x90\x00", b"PK\x03\x04", b"", b"hello", b"GIF89a"])
def test_other_file_types_are_not_detected(data):
    assert detect_type(data) is None
