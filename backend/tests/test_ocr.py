"""These need the Tesseract binary with eng and hin data. They run in the Docker image."""
import fitz  # PyMuPDF
import pytest

from app.services import ocr
from app.services.pdf_extractor import extract_document, image_to_pdf

from . import samples

pytestmark = pytest.mark.skipif(not ocr.available(), reason="Tesseract is not installed")


def _find(result, phrase):
    return next(b for b in result["blocks"] if phrase in b["text"])


def test_scanned_pdf_text_and_box_position():
    result = extract_document(samples.scanned_pdf())
    assert result["ocr_pages"] == 1
    assert result["ocr_confidence"] > 80
    assert result["pdf"] is None

    # The highlight must land where the same text sits in the original PDF.
    expected = _find(extract_document(samples.text_pdf()), "LOCK-IN")["bbox"]
    actual = _find(result, "LOCK-IN")["bbox"]
    for key in ("x1", "y1", "x2", "y2", "width", "height"):
        assert actual[key] == pytest.approx(expected[key], abs=8), key


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_sideways_scan_is_turned_upright(turn):
    result = extract_document(samples.scanned_pdf(turn=turn))
    block = _find(result, "SECURITY DEPOSIT")
    assert block["bbox"]["height"] > block["bbox"]["width"]
    assert block["bbox"]["y1"] < 120

    # The stored PDF is corrected too, and the box fits what it shows.
    corrected = fitz.open(stream=result["pdf"])[0]
    assert corrected.rotation == 0
    again = extract_document(result["pdf"])
    assert again["pdf"] is None
    assert _find(again, "SECURITY DEPOSIT")["bbox"] == pytest.approx(block["bbox"], abs=8)


def test_photo_is_read():
    data = samples.image_bytes(samples.page_image(), "JPEG", quality=80)
    result = extract_document(image_to_pdf(data))
    assert "ten months rent" in _find(result, "SECURITY DEPOSIT")["text"]


def test_blurred_scan_has_low_confidence():
    result = extract_document(samples.scanned_pdf(blur=6))
    assert result["ocr_pages"] == 1
    assert result["ocr_confidence"] < 60


def test_hindi_is_available():
    import pytesseract

    assert {"eng", "hin", "osd"} <= set(pytesseract.get_languages())
