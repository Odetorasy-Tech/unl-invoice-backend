"""Columns that record when an uploaded document was shrunk / turned into a PDF."""
from django.db import migrations

TABLES = ["invoice_documents", "location_invoice_documents", "debit_note_documents", "wcc_documents"]

FORWARD = " ".join(
    f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS optimized_at timestamptz NULL; "
    f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS original_size integer NULL; "
    f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS final_size integer NULL;"
    for t in TABLES
)
BACKWARD = " ".join(
    f"ALTER TABLE {t} DROP COLUMN IF EXISTS optimized_at; "
    f"ALTER TABLE {t} DROP COLUMN IF EXISTS original_size; "
    f"ALTER TABLE {t} DROP COLUMN IF EXISTS final_size;"
    for t in TABLES
)


class Migration(migrations.Migration):
    dependencies = [("api", "0004_microsoft_connection")]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
