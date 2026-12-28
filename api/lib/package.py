"""
Builds the PDF that gets attached: the document itself followed by its
supporting documents (PDFs appended, images placed on A4 pages) - the same
"package" the frontend builds for downloads.
"""
import io
import logging

from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

log = logging.getLogger(__name__)


def image_page(data: bytes) -> bytes:
    """One A4 page with the image scaled to fit inside 10mm margins."""
    img = ImageReader(io.BytesIO(data))
    iw, ih = img.getSize()
    pw, ph = A4
    margin = 28.35
    scale = min((pw - 2 * margin) / iw, (ph - 2 * margin) / ih, 1.0)
    w, h = iw * scale, ih * scale
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.drawImage(img, (pw - w) / 2, (ph - h) / 2, w, h, mask="auto")
    c.showPage()
    c.save()
    return buf.getvalue()


def build_package(base_pdf: bytes, attachments):
    """
    attachments: iterable of (filename, content_type, bytes_or_None).
    Returns (pdf_bytes, warnings). A file that can't be read is skipped with
    a warning rather than failing the whole email.
    """
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(base_pdf)))
    warnings = []
    for filename, content_type, data in attachments:
        if data is None:
            warnings.append(f"{filename} could not be downloaded")
            continue
        try:
            if (content_type or "").startswith("image/"):
                data = image_page(data)
            elif not data[:5].startswith(b"%PDF"):
                # Office file not converted yet (upload a few seconds old): convert now.
                from .pdf_optimize import to_small_pdf

                converted = to_small_pdf(data, filename, content_type)
                if converted is None:
                    raise ValueError("not a PDF")
                data = converted[0]
            writer.append(PdfReader(io.BytesIO(data)))
        except Exception:  # noqa: BLE001
            log.exception("Could not merge %s", filename)
            warnings.append(f"{filename} could not be merged")
    out = io.BytesIO()
    writer.write(out)
    from .pdf_optimize import optimize_pdf  # lossless; keeps emails small

    return optimize_pdf(unlock(out.getvalue())), warnings


def unlock(data: bytes) -> bytes:
    """
    Makes a merged package editable in Acrobat. A signed supporting document brings its form
    (signature fields, SigFlags "signed, append only") into the whole file, and Acrobat then
    blocks editing every page, the invoice included. The signature's look is kept: each field's
    appearance is drawn onto its page, then the form and its permissions are removed.
    Returns the original bytes if anything goes wrong.
    """
    import pikepdf

    try:
        with pikepdf.open(io.BytesIO(data)) as pdf:
            if "/AcroForm" not in pdf.Root and "/Perms" not in pdf.Root:
                return data
            pdf.flatten_annotations(mode="all")
            for key in ("/AcroForm", "/Perms"):
                if key in pdf.Root:
                    del pdf.Root[key]
            out = io.BytesIO()
            pdf.save(out)
            return out.getvalue()
    except Exception:  # noqa: BLE001
        log.exception("Could not unlock merged PDF")
        return data
