"""Emails and SAP use the PDF package the browser made, instead of drawing it on the server (no Django needed)."""
import pathlib
import re
import types

import pytest

SRC = (pathlib.Path(__file__).resolve().parents[1] / "api" / "lib" / "document_email.py").read_text()
PDF = b"%PDF-1.4 test"


class ApiError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)


def _load(store):
    ns = {"ApiError": ApiError, "Bundle": object}
    ns["storage"] = types.SimpleNamespace(private_key=lambda p: "private-documents/" + p, read_bytes=lambda k: store[k])
    for name in ("use_prebuilt", "read_prebuilt"):
        m = re.search(rf"^def {name}\(.*?(?=^def |\Z)", SRC, re.S | re.M)
        exec(m.group(0), ns)
    return ns


def _bundle(n=2):
    items = [types.SimpleNamespace(filename=f"INV-{i}.pdf", prebuilt=None) for i in range(n)]
    return types.SimpleNamespace(ids=[10 + i for i in range(n)], items=items)


def test_uses_browser_files_matched_by_document():
    ns = _load({"private-documents/a.pdf": PDF, "private-documents/b.pdf": PDF + b"2"})
    b = ns["use_prebuilt"](_bundle(), [{"documentId": 11, "objectPath": "b.pdf"}, {"documentId": 10, "objectPath": "a.pdf"}])
    assert [i.prebuilt for i in b.items] == [PDF, PDF + b"2"]


def test_no_files_keeps_server_drawing():
    b = _load({})["use_prebuilt"](_bundle(), [])
    assert all(i.prebuilt is None for i in b.items)


def test_missing_bad_or_unsafe_files_are_refused():
    ns = _load({"private-documents/a.pdf": PDF, "private-documents/x.pdf": b"not a pdf"})
    with pytest.raises(ApiError):  # one document has no file
        ns["use_prebuilt"](_bundle(), [{"documentId": 10, "objectPath": "a.pdf"}])
    with pytest.raises(ApiError):  # not a PDF
        ns["use_prebuilt"](_bundle(1), [{"documentId": 10, "objectPath": "x.pdf"}])
    for bad in ("../a.pdf", "dir/a.pdf", "", "missing.pdf"):
        with pytest.raises(ApiError):
            ns["read_prebuilt"](bad, "a.pdf")
