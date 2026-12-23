"""File type checks, image to PDF conversion, and text extraction with OCR fallback."""
import io

import fitz  # PyMuPDF
from PIL import Image, ImageOps

from . import ocr
from .file_types import PdfReadError

# A page with no more text than this is treated as a scan.
MIN_TEXT_LAYER_CHARS = 50
MAX_IMAGE_PIXELS = 50_000_000
# Long side of an A4 page at 300 DPI; more adds file size but not OCR accuracy.
MAX_IMAGE_SIDE = 3508
A4_WIDTH, A4_HEIGHT = 595, 842

Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
fitz.TOOLS.mupdf_display_errors(False)


def _open_pdf(data: bytes):
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PdfReadError(
            "This PDF appears to be corrupted and could not be opened."
        ) from exc
    if doc.needs_pass:
        doc.close()
        raise PdfReadError("This PDF is password-protected. Please upload an unlocked copy.")
    if doc.is_encrypted or len(doc) == 0:
        doc.close()
        raise PdfReadError("This PDF appears to be corrupted and could not be opened.")
    return doc


def check_pdf(data: bytes, max_pages: int) -> int:
    """Return the page count, or raise PdfReadError if the PDF cannot be accepted."""
    doc = _open_pdf(data)
    try:
        pages = len(doc)
        if pages > max_pages:
            raise PdfReadError(
                f"This PDF has {pages} pages. The limit is {max_pages}.", "TOO_MANY_PAGES"
            )
        try:
            doc[0].rect
        except Exception as exc:
            raise PdfReadError(
                "This PDF appears to be corrupted and could not be opened."
            ) from exc
        return pages
    finally:
        doc.close()


def image_to_pdf(data: bytes) -> bytes:
    """Turn a photo into a one-page PDF so the viewer and chat need no special case."""
    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as img:
            width, height = img.size
            if width * height > MAX_IMAGE_PIXELS:
                raise Image.DecompressionBombError
            # Shrink before anything copies the image, to keep memory low.
            img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
            img = ImageOps.exif_transpose(img)
            if img.mode in ("RGBA", "LA", "P"):
                rgba = img.convert("RGBA")
                img = Image.new("RGB", rgba.size, "white")
                img.paste(rgba, mask=rgba.getchannel("A"))
            jpeg = io.BytesIO()
            img.convert("RGB").save(jpeg, "JPEG", quality=85)
            width, height = img.size
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise PdfReadError(
            f"This image is too large. The limit is {MAX_IMAGE_PIXELS // 1_000_000} megapixels.",
            "FILE_TOO_LARGE",
        ) from exc
    except MemoryError:
        raise  # reported by the worker
    except Exception as exc:
        raise PdfReadError(
            "This image appears to be corrupted and could not be opened.", "UNREADABLE_IMAGE"
        ) from exc

    scale = min(A4_WIDTH / width, A4_HEIGHT / height)
    if width > height:
        scale = min(A4_HEIGHT / width, A4_WIDTH / height)
    doc = fitz.open()
    page = doc.new_page(width=width * scale, height=height * scale)
    page.insert_image(page.rect, stream=jpeg.getvalue())
    pdf = doc.tobytes()
    doc.close()
    return pdf


def _text_blocks(page, page_num: int) -> list:
    blocks = []
    for b in page.get_text("dict").get("blocks", []):
        if b.get("type") != 0:  # 0 = text block
            continue
        text = " ".join(
            s.get("text", "") for line in b.get("lines", []) for s in line.get("spans", [])
        ).strip()
        if not text:
            continue
        x1, y1, x2, y2 = b["bbox"]
        blocks.append({
            "text": text,
            "page": page_num,
            "bbox": {
                "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                "width": page.rect.width, "height": page.rect.height,
            },
        })
    return blocks


def _is_scan(page, blocks: list) -> bool:
    if sum(len(b["text"]) for b in blocks) > MIN_TEXT_LAYER_CHARS:
        return False
    # A blank page has nothing to OCR.
    return bool(page.get_images() or page.get_drawings())


def extract_document(data: bytes, on_page=lambda number, total: None) -> dict:
    """
    Extract text blocks with bounding boxes, using OCR on pages without real text.

    Coordinates are in PDF points, paired with the page size they were measured
    against so the frontend can scale highlights to any zoom level.

    pdf.js misplaces highlights on pages with a rotation flag, so the rotation is
    made part of the page content. `pdf` then holds the corrected file; otherwise
    it is None.
    """
    doc = _open_pdf(data)
    try:
        blocks, confidences = [], []
        ocr_pages = 0
        rotated = False
        total = len(doc)
        for index in range(total):
            on_page(index + 1, total)
            try:
                page = doc[index]
                if page.rotation:
                    page.remove_rotation()
                    rotated = True
                page_blocks = _text_blocks(page, index + 1)
                scan = _is_scan(page, page_blocks)
            except Exception as exc:
                raise PdfReadError(
                    f"Page {index + 1} of this PDF is damaged and could not be read."
                ) from exc
            if scan:
                if not ocr.available():
                    raise PdfReadError(
                        "This looks like a scan, and this server cannot read scanned "
                        "documents. Please upload a text-based PDF.",
                        "OCR_UNAVAILABLE",
                    )
                result = ocr.read_page(page, index + 1)
                ocr_pages += 1
                rotated = rotated or result["rotated"]
                confidences.extend(result["confidences"])
                page_blocks = result["blocks"] or page_blocks
            blocks.extend(page_blocks)

        confidence = sum(confidences) / len(confidences) if confidences else None
        if ocr_pages and confidence is None:
            confidence = 0.0
        return {
            "blocks": blocks,
            "ocr_pages": ocr_pages,
            "ocr_confidence": None if confidence is None else round(confidence, 1),
            "pdf": doc.tobytes() if rotated else None,
        }
    finally:
        doc.close()
