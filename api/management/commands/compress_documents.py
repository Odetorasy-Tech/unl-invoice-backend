"""
Shrinks / converts supporting documents that were uploaded before this
feature (or whose background run failed). Safe to run again: finished
documents are skipped.

    python manage.py compress_documents            # everything not done yet
    python manage.py compress_documents --limit 50
"""
from django.core.management.base import BaseCommand

from api.lib.doc_processing import process
from api.models import DebitNoteDocument, InvoiceDocument, LocationInvoiceDocument, WccDocument


class Command(BaseCommand):
    help = "Shrink PDFs and turn other uploads into PDFs (lossless)"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=0, help="Stop after this many documents (0 = all)")

    def handle(self, *args, **o):
        done = saved = 0
        for model in (InvoiceDocument, LocationInvoiceDocument, DebitNoteDocument, WccDocument):
            for doc_id in model.objects.filter(optimized_at__isnull=True).order_by("id").values_list("id", flat=True):
                if o["limit"] and done >= o["limit"]:
                    break
                try:
                    r = process(model, doc_id)
                except Exception as exc:  # noqa: BLE001
                    r = {"id": doc_id, "status": f"error: {exc}"}
                done += 1
                if "before" in r:
                    saved += r["before"] - r["after"]
                self.stdout.write(f"{model.__name__} {doc_id}: {r}")
        self.stdout.write(f"Done: {done} documents, {saved / 1024 / 1024:.1f} MB saved")
