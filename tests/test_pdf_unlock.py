"""A signed supporting document must not lock the merged package (Acrobat 'Edit PDF')."""
import io
import logging
import pathlib

import pikepdf

SRC = (pathlib.Path(__file__).resolve().parents[1] / "api" / "lib" / "package.py").read_text()


def _unlock():
    ns = {"io": io, "log": logging.getLogger("t")}
    exec(SRC[SRC.index("def unlock"):], ns)
    return ns["unlock"]


def _signed_pdf() -> bytes:
    pdf = pikepdf.new()
    pdf.add_blank_page()
    ap = pdf.make_stream(b"0 0 1 rg 0 0 50 20 re f")
    ap.Type, ap.Subtype, ap.BBox = pikepdf.Name.XObject, pikepdf.Name.Form, [0, 0, 50, 20]
    field = pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Widget, FT=pikepdf.Name.Sig, T="Signature2",
        Rect=[10, 10, 60, 30], F=4, AP=pikepdf.Dictionary(N=ap), P=pdf.pages[0].obj,
    ))
    pdf.pages[0].Annots = pdf.make_indirect([field])
    pdf.Root.AcroForm = pdf.make_indirect(pikepdf.Dictionary(Fields=[field], SigFlags=3))
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


def test_signature_lock_removed_and_look_kept():
    data = _unlock()(_signed_pdf())
    pdf = pikepdf.open(io.BytesIO(data))
    assert "/AcroForm" not in pdf.Root and "/Perms" not in pdf.Root
    assert not [a for a in pdf.pages[0].get("/Annots", []) if a.get("/FT") == "/Sig"]
    assert len(pdf.pages[0].Resources.get("/XObject", {})) >= 1  # the signature's look is now page content


def test_plain_and_broken_files_untouched():
    unlock = _unlock()
    plain = pikepdf.new()
    plain.add_blank_page()
    buf = io.BytesIO()
    plain.save(buf)
    assert unlock(buf.getvalue()) == buf.getvalue()
    assert unlock(b"not a pdf") == b"not a pdf"
