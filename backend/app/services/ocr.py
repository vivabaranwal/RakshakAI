"""OCR for scanned pages, using Tesseract."""
import math
import shutil

import fitz  # PyMuPDF
import pytesseract
from PIL import Image

LANGUAGES = "eng+hin"
DPI = 300
# A4 at 300 DPI is 8.7 million pixels. Oversized pages are rendered smaller.
MAX_PIXELS = 12_000_000
PAGE_TIMEOUT_SECONDS = 300
# Below this, Tesseract's orientation guess is not reliable enough to act on.
MIN_ORIENTATION_CONFIDENCE = 2.0

_TRANSPOSE = {
    90: Image.Transpose.ROTATE_270,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}


def available() -> bool:
    return shutil.which(pytesseract.pytesseract.tesseract_cmd) is not None


def _render(page) -> Image.Image:
    scale = min(DPI / 72, math.sqrt(MAX_PIXELS / (page.rect.width * page.rect.height)))
    pix = page.get_pixmap(
        matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False
    )
    return Image.frombytes("L", (pix.width, pix.height), pix.samples)


def _clockwise_correction(img: Image.Image) -> int:
    """Degrees to turn the page clockwise so its text is upright."""
    try:
        osd = pytesseract.image_to_osd(
            img, output_type=pytesseract.Output.DICT, timeout=PAGE_TIMEOUT_SECONDS
        )
    except (pytesseract.TesseractError, RuntimeError):
        # Raised when the page has too few characters to judge.
        return 0
    if osd["orientation_conf"] < MIN_ORIENTATION_CONFIDENCE:
        return 0
    return osd["rotate"] % 360


def read_page(page, page_num: int) -> dict:
    """OCR one page. Turns the page itself upright if it was scanned sideways."""
    img = _render(page)
    correction = _clockwise_correction(img)
    if correction in _TRANSPOSE:
        page.set_rotation(correction)
        page.remove_rotation()
        img = img.transpose(_TRANSPOSE[correction])

    try:
        data = pytesseract.image_to_data(
            img, lang=LANGUAGES, output_type=pytesseract.Output.DICT,
            timeout=PAGE_TIMEOUT_SECONDS,
        )
    except RuntimeError:
        # pytesseract signals a timeout this way; treat the page as unreadable.
        data = {"text": []}
    page_w, page_h = page.rect.width, page.rect.height
    to_x, to_y = page_w / img.width, page_h / img.height
    img.close()

    paragraphs, confidences = {}, []
    for i, word in enumerate(data["text"]):
        word = word.strip()
        confidence = float(data["conf"][i])
        if not word or confidence < 0:
            continue
        confidences.append(confidence)
        x1, y1 = data["left"][i], data["top"][i]
        x2, y2 = x1 + data["width"][i], y1 + data["height"][i]
        key = (data["block_num"][i], data["par_num"][i])
        if key not in paragraphs:
            paragraphs[key] = {"words": [word], "box": [x1, y1, x2, y2]}
            continue
        paragraph = paragraphs[key]
        paragraph["words"].append(word)
        box = paragraph["box"]
        paragraph["box"] = [
            min(box[0], x1), min(box[1], y1), max(box[2], x2), max(box[3], y2),
        ]

    blocks = [
        {
            "text": " ".join(p["words"]),
            "page": page_num,
            "bbox": {
                "x1": p["box"][0] * to_x, "y1": p["box"][1] * to_y,
                "x2": p["box"][2] * to_x, "y2": p["box"][3] * to_y,
                "width": page_w, "height": page_h,
            },
        }
        for p in paragraphs.values()
    ]
    return {
        "blocks": blocks,
        "confidences": confidences,
        "rotated": correction in _TRANSPOSE,
    }
