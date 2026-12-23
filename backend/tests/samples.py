"""Builds real files for the tests, so nothing binary has to be committed."""
import io

import fitz  # PyMuPDF
from PIL import Image, ImageFilter

DEPOSIT = (
    "1. SECURITY DEPOSIT. The Tenant shall pay a refundable security deposit equal to "
    "ten months rent before taking possession of the premises."
)
LOCK_IN = (
    "2. LOCK-IN PERIOD. If the Tenant leaves before eleven months the entire security "
    "deposit shall stand forfeited to the Landlord without notice."
)


def text_pdf(paragraphs=(DEPOSIT, LOCK_IN), pages=1, rotation=0, **save_options) -> bytes:
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page()
        y = 80
        for paragraph in paragraphs:
            page.insert_textbox(fitz.Rect(60, y, 535, y + 100), paragraph, fontsize=13)
            y += 130
        page.set_rotation(rotation)
    data = doc.tobytes(**save_options)
    doc.close()
    return data


def encrypted_pdf() -> bytes:
    return text_pdf(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="secret")


def page_image(turn=0, blur=0, dpi=200) -> Image.Image:
    """A picture of the page. `turn` rotates it anticlockwise."""
    doc = fitz.open(stream=text_pdf(), filetype="pdf")
    pix = doc[0].get_pixmap(dpi=dpi)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    doc.close()
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(blur))
    return img.rotate(turn, expand=True) if turn else img


def image_bytes(img, fmt, **options) -> bytes:
    out = io.BytesIO()
    img.save(out, fmt, **options)
    return out.getvalue()


def scanned_pdf(**image_options) -> bytes:
    img = page_image(**image_options)
    doc = fitz.open()
    page = doc.new_page(width=img.width * 72 / 200, height=img.height * 72 / 200)
    page.insert_image(page.rect, stream=image_bytes(img, "JPEG", quality=85))
    data = doc.tobytes()
    doc.close()
    return data
