"""
Each document as a PDF from the server, for printing or downloading:
GET /api/documents/<kind>/<id>/pdf   kind: invoice (pro formas too) | location-invoice | wcc | debit-note
?package=0 gives the document alone; the default is the package (supporting files appended),
the same file the client gets by email. ?effective=1 (WCC): effective quantities only. ?download=1: save, not open.
"""
from django.http import HttpResponse
from rest_framework.decorators import api_view

from api.lib import document_email as de
from api.lib.errors import ApiError
from api.models import Client, DebitNote, DebitNoteDocument


def _pdf(data: bytes, filename: str, download: bool):
    resp = HttpResponse(data, content_type="application/pdf")
    resp["Content-Disposition"] = f'{"attachment" if download else "inline"}; filename="{filename}"'
    return resp


def _debit_note_item(doc_id):
    from api.pdf.debit_note import debit_note_file_name, debit_note_pdf
    from api.views.debit_notes import serialize

    dn = DebitNote.objects.filter(id=doc_id).first()
    if not dn:
        raise ApiError("Debit note not found", 404)
    client = Client.objects.get(id=dn.client_id)
    data = serialize(dn, client)
    return de.Item(
        filename=debit_note_file_name(data),
        render=lambda: debit_note_pdf(data, {**de.client_dict(client), "id": client.id}, de.user_dicts(),
                                      de.signature_bytes(dn.prepared_by_signature)),
        supporting=de.supporting(DebitNoteDocument, debit_note_id=dn.id),
    )


def item_for(kind: str, doc_id: int, user, effective=False):
    if kind == "invoice":
        bundle = de.invoice_bundle(doc_id, user)
        return bundle.items[bundle.ids.index(doc_id)]
    if kind == "location-invoice":
        from api.models import LocationInvoice

        inv = LocationInvoice.objects.filter(id=doc_id).only("split_batch_id").first()
        if not inv:
            raise ApiError("Location invoice not found", 404)
        bundle = de.location_batch_bundle(inv.split_batch_id, user)
        return bundle.items[bundle.ids.index(doc_id)]
    if kind == "wcc":
        return de.wcc_bundle(doc_id, user, use_effective_quantity_only=effective).items[0]
    if kind == "debit-note":
        return _debit_note_item(doc_id)
    raise ApiError("Unknown document type", 404)


@api_view(["GET"])
def document_pdf(request, kind, doc_id):
    item = item_for(kind, int(doc_id), request.user, effective=request.query_params.get("effective") == "1")
    if request.query_params.get("package") == "0":
        data = item.render()
    else:
        data, _ = de.build_item_package(item)
    return _pdf(data, item.filename, request.query_params.get("download") == "1")

