"""
Signature and profile-image links saved while on Supabase point at
https://<project>.supabase.co/storage/v1/object/public/public-assets/...
After the move they must point at this API, which serves the same files
from S3:  <PUBLIC_API_BASE_URL>/api/storage/public-objects/...

    python manage.py rewrite_storage_urls --dry-run
    python manage.py rewrite_storage_urls
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

MARKER = "/storage/v1/object/public/public-assets/"
COLUMNS = [
    ("users", "profile_image_url"),
    ("users", "signature"),
    ("invoices", "prepared_by_signature"),
    ("location_invoices", "prepared_by_signature"),
    ("debit_notes", "prepared_by_signature"),
]


class Command(BaseCommand):
    help = "Point saved Supabase public-asset links at this API"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        base = settings.PUBLIC_API_BASE_URL
        if not base.startswith("http"):
            raise CommandError("Set PUBLIC_API_BASE_URL (e.g. https://api.example.com) first.")
        new_prefix = f"{base}/api/storage/public-objects/"
        with transaction.atomic(), connection.cursor() as cur:
            for table, column in COLUMNS:
                cur.execute(f"SELECT count(*) FROM {table} WHERE {column} LIKE %s", [f"%{MARKER}%"])
                count = cur.fetchone()[0]
                self.stdout.write(f"{table}.{column}: {count} link(s)")
                if count and not opts["dry_run"]:
                    cur.execute(
                        f"UPDATE {table} SET {column} = %s || split_part({column}, %s, 2) WHERE {column} LIKE %s",
                        [new_prefix, MARKER, f"%{MARKER}%"],
                    )
            if opts["dry_run"]:
                self.stdout.write("Dry run: nothing changed.")
