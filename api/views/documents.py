"""
Supporting documents for invoices, debit notes and location invoices.
Same endpoints and behaviour as the three Express *-documents routers.
"""
from django.db.models import Max
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import doc_processing, storage
from api.lib.errors import ApiError
from api.lib.pdf_optimize import NOT_ALLOWED, allowed
from api.lib.rows import row
from api.lib.validate import parse
from api.models import DebitNoteDocument, InvoiceDocument, LocationInvoiceDocument


class DocumentBody(serializers.Serializer):
    objectPath = serializers.CharField(min_length=1)
    filename = serializers.CharField(min_length=1)
    contentType = serializers.CharField(min_length=1)


class ReorderBody(serializers.Serializer):
    orderedIds = serializers.ListField(child=serializers.IntegerField())


def make_views(model, parent_field):
    """parent_field: FK attname on the document model, e.g. 'invoice_id'."""

    @api_view(["GET", "POST"])
    def documents(request, parent_id):
        if request.method == "GET":
            rows = model.objects.filter(**{parent_field: parent_id}).order_by("sort_order")
            return Response([row(d) for d in rows])
        body = parse(DocumentBody, request.data)
        if not allowed(body["filename"], body["contentType"]):
            raise ApiError(NOT_ALLOWED, 400)
        storage.check_upload(body["objectPath"])
        current = model.objects.filter(**{parent_field: parent_id}).aggregate(m=Max("sort_order"))["m"]
        doc = model.objects.create(
            **{parent_field: parent_id},
            object_path=body["objectPath"],
            filename=body["filename"],
            content_type=body["contentType"],
            sort_order=0 if current is None else current + 1,
        )
        doc_processing.schedule(model, doc.id)  # shrink / turn into PDF in the background
        return Response(row(doc), status=201)

    @api_view(["PUT"])
    def reorder(request, parent_id):
        ordered = parse(ReorderBody, request.data)["orderedIds"]
        for index, doc_id in enumerate(ordered):
            model.objects.filter(id=doc_id, **{parent_field: parent_id}).update(sort_order=index)
        rows = model.objects.filter(**{parent_field: parent_id}).order_by("sort_order")
        return Response([row(d) for d in rows])

    @api_view(["DELETE"])
    def delete(request, parent_id, document_id):
        model.objects.filter(id=document_id, **{parent_field: parent_id}).delete()
        return Response(status=204)

    return documents, reorder, delete


invoice_documents, invoice_documents_reorder, invoice_document_delete = make_views(InvoiceDocument, "invoice_id")
debit_documents, debit_documents_reorder, debit_document_delete = make_views(DebitNoteDocument, "debit_note_id")
location_documents, location_documents_reorder, location_document_delete = make_views(
    LocationInvoiceDocument, "location_invoice_id"
)
