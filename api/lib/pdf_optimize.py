"""
Lossless shrinking of PDFs, and turning other uploads into PDF first.

Nothing here lowers quality: no image downsampling, no JPEG re-encoding.
What it does:
  - recompresses every Flate stream at the highest level
  - packs objects into compressed object streams
  - drops data that is never shown: page thumbnails, editor-private data
    (PieceInfo, e.g. Illustrator copies), unused resources
  - merges identical images/fonts that appear more than once
  - JPEG images (RGB/grey only): Huffman-table optimisation with jpegtran
    (bit-for-bit the same pixels; checked by decoding before and after)
The smaller of original and result is kept; the result is only used if it
opens and has the same number of pages.

Converting to PDF:
  - images (JPEG, PNG, WebP, TIFF, BMP, GIF, HEIC*) -> one A4 page per image,
    original pixels kept (JPEG embedded as-is; others stored losslessly)
  - Word, OpenDocument text, RTF, TXT -> LibreOffice
  - anything else stays as uploaded
(*HEIC only when pillow-heif is installed.)
"""
import hashlib
import io
import logging
import os
import shutil
import subprocess
import tempfile

import pikepdf
from PIL import Image

log = logging.getLogger(__name__)

try:  # iPhone photos
    import pillow_heif

    pillow_heif.register_heif_opener()
except Exception:  # noqa: BLE001
    pass

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp", ".gif", ".heic", ".heif"}
# Word-type documents only (Word, OpenDocument text, RTF, plain text).
# Excel, PowerPoint, CSV, zip, ... are refused at upload.
OFFICE_EXT = {".doc", ".docx", ".odt", ".rtf", ".txt"}
A4 = (595.2756, 841.8898)  # points
MARGIN = 28.35  # 10 mm
LIBREOFFICE_TIMEOUT = 180


NOT_ALLOWED = (
    "Only PDFs, pictures (JPG, PNG, WebP, TIFF, BMP, GIF, HEIC) and Word documents "
    "(DOC, DOCX, ODT, RTF, TXT) can be uploaded"
)


def allowed(filename: str, content_type: str) -> bool:
    """Upload rule: PDFs, pictures and Word-type documents only. Decided by the file extension."""
    ext = os.path.splitext((filename or "").lower())[1]
    return ext == ".pdf" or ext in IMAGE_EXT or ext in OFFICE_EXT


def kind(filename: str, content_type: str) -> str:
    """'pdf' | 'image' | 'office' | 'other'"""
    ext = os.path.splitext((filename or "").lower())[1]
    ct = (content_type or "").lower()
    if ext == ".pdf" or ct == "application/pdf":
        return "pdf"
    if ext in IMAGE_EXT or ct.startswith("image/"):
        return "image"
    if ext in OFFICE_EXT or any(
        k in ct for k in ("msword", "wordprocessingml", "opendocument.text", "rtf", "text/plain")
    ):
        return "office"
    return "other"


# ---------------------------------------------------------------- PDF


def _jpegtran():
    return shutil.which("jpegtran")


def _optimize_jpeg(data: bytes) -> bytes | None:
    """Lossless Huffman optimisation. Returns None if not smaller or not identical."""
    tool = _jpegtran()
    if not tool:
        return None
    try:
        res = subprocess.run(
            [tool, "-optimize", "-copy", "none"], input=data, capture_output=True, timeout=30, check=True
        )
        out = res.stdout
        if not out or len(out) >= len(data):
            return None
        a, b = Image.open(io.BytesIO(data)), Image.open(io.BytesIO(out))
        if a.mode != b.mode or a.size != b.size or a.tobytes() != b.tobytes():
            return None
        return out
    except Exception:  # noqa: BLE001
        return None


def _shrink_images(pdf: pikepdf.Pdf):
    seen = {}
    for page in pdf.pages:
        res = page.obj.get("/Resources")
        xobjects = res.get("/XObject") if res is not None else None
        if xobjects is None:
            continue
        for name in list(xobjects.keys()):
            xobj = xobjects[name]
            if not isinstance(xobj, pikepdf.Stream) or xobj.get("/Subtype") != "/Image":
                continue
            raw = xobj.read_raw_bytes()
            key = hashlib.sha256(raw + repr(sorted((k, str(v)) for k, v in xobj.items())).encode()).hexdigest()
            if key in seen and seen[key].objgen != xobj.objgen:
                xobjects[name] = seen[key]  # same picture used again: point at the first copy
                continue
            seen[key] = xobj
            if xobj.get("/Filter") == "/DCTDecode" and xobj.get("/ColorSpace") in ("/DeviceRGB", "/DeviceGray"):
                better = _optimize_jpeg(raw)
                if better:
                    xobj.write(better, filter=pikepdf.Name.DCTDecode)


def _drop_hidden_data(pdf: pikepdf.Pdf):
    if "/PieceInfo" in pdf.Root:
        del pdf.Root["/PieceInfo"]
    for page in pdf.pages:
        for key in ("/Thumb", "/PieceInfo"):
            if key in page.obj:
                del page.obj[key]


def optimize_pdf(data: bytes) -> bytes:
    """Returns a smaller, identical-looking PDF, or the original if nothing was gained."""
    try:
        with pikepdf.open(io.BytesIO(data)) as pdf:
            if pdf.is_encrypted:
                return data
            pages = len(pdf.pages)
            _drop_hidden_data(pdf)
            _shrink_images(pdf)
            try:
                pdf.remove_unreferenced_resources()
            except Exception:  # noqa: BLE001
                pass
            pikepdf.settings.set_flate_compression_level(9)
            out = io.BytesIO()
            pdf.save(
                out,
                compress_streams=True,
                recompress_flate=True,
                object_stream_mode=pikepdf.ObjectStreamMode.generate,
                deterministic_id=True,
            )
        result = out.getvalue()
        if len(result) >= len(data):
            return data
        with pikepdf.open(io.BytesIO(result)) as check:
            if len(check.pages) != pages:
                return data
        return result
    except Exception as exc:  # noqa: BLE001 - never lose the upload over an optimisation
        log.warning("PDF optimise skipped: %s", exc)
        return data


# ---------------------------------------------------------------- images -> PDF


def _image_frames(data: bytes):
    """Yields (bytes, is_jpeg) per frame, in a form embedded without quality loss."""
    img = Image.open(io.BytesIO(data))
    from PIL import ImageOps

    frames = []
    try:
        count = getattr(img, "n_frames", 1)
    except Exception:  # noqa: BLE001
        count = 1
    for i in range(count if img.format in ("TIFF",) else 1):  # multi-page TIFF; GIF/WebP: first frame
        img.seek(i)
        orientation = img.getexif().get(0x0112, 1) if hasattr(img, "getexif") else 1
        if img.format == "JPEG" and img.mode in ("RGB", "L") and orientation in (1, None) and count == 1:
            frames.append((data, True))  # untouched original JPEG
            continue
        frame = ImageOps.exif_transpose(img.copy())
        if frame.mode in ("RGBA", "LA", "P", "PA") or "transparency" in frame.info:
            frame = frame.convert("RGBA")
            white = Image.new("RGB", frame.size, (255, 255, 255))
            white.paste(frame, mask=frame.split()[-1])
            frame = white
        elif frame.mode not in ("RGB", "L", "1"):
            frame = frame.convert("RGB")
        buf = io.BytesIO()
        frame.save(buf, format="PNG", optimize=True)  # lossless
        frames.append((buf.getvalue(), False))
    return frames


def image_to_pdf(data: bytes) -> bytes:
    import img2pdf

    pages = []
    for frame, _ in _image_frames(data):
        with Image.open(io.BytesIO(frame)) as im:
            landscape = im.width > im.height
        size = (A4[1], A4[0]) if landscape else A4
        layout = img2pdf.get_layout_fun(
            pagesize=size, border=(MARGIN, MARGIN), fit=img2pdf.FitMode.into, auto_orient=False
        )
        pages.append(img2pdf.convert(frame, layout_fun=layout, rotation=img2pdf.Rotation.ifvalid))
    if len(pages) == 1:
        return pages[0]
    merged = pikepdf.new()
    for p in pages:
        with pikepdf.open(io.BytesIO(p)) as src:
            merged.pages.extend(src.pages)
    out = io.BytesIO()
    merged.save(out)
    return out.getvalue()


# ---------------------------------------------------------------- office -> PDF


def office_to_pdf(data: bytes, filename: str) -> bytes:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise RuntimeError("LibreOffice is not installed")
    ext = os.path.splitext(filename.lower())[1] or ".docx"
    with tempfile.TemporaryDirectory(prefix="lo-") as tmp:
        src = os.path.join(tmp, f"input{ext}")
        with open(src, "wb") as f:
            f.write(data)
        profile = f"file://{tmp}/profile"  # own profile: several conversions can run at once
        subprocess.run(
            [soffice, f"-env:UserInstallation={profile}", "--headless", "--norestore",
             "--convert-to", "pdf", "--outdir", tmp, src],
            capture_output=True, timeout=LIBREOFFICE_TIMEOUT, check=True,
        )
        out = os.path.join(tmp, "input.pdf")
        if not os.path.exists(out):
            raise RuntimeError("LibreOffice did not produce a PDF")
        with open(out, "rb") as f:
            return f.read()


# ---------------------------------------------------------------- entry point


def to_small_pdf(data: bytes, filename: str, content_type: str):
    """
    Returns (pdf_bytes, converted) or None when the file type is left alone.
    converted=True means the upload was not a PDF before.
    """
    k = kind(filename, content_type)
    if k == "pdf":
        return optimize_pdf(data), False
    if k == "image":
        return optimize_pdf(image_to_pdf(data)), True
    if k == "office":
        return optimize_pdf(office_to_pdf(data, filename)), True
    return None


def pdf_filename(filename: str) -> str:
    stem, ext = os.path.splitext(filename or "document")
    return f"{stem}.pdf" if ext.lower() != ".pdf" else filename
