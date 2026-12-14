#!/usr/bin/env bash
# Copy the app's Postgres data from Supabase to AWS RDS.
#
# Copies only the `public` schema (the app's tables, enums, sequences).
# Supabase-internal schemas (auth, storage, realtime, extensions, ...) and
# the `drizzle` migrations-journal schema are left behind on purpose.
#
# Required env:
#   SUPABASE_DB_URL  direct connection, port 5432 (NOT the 6543 pooler)
#   RDS_DB_URL       target database on RDS, already created and empty
#
# pg_dump/pg_restore must be the same major version as the Supabase
# server or newer. Check with: psql "$SUPABASE_DB_URL" -c 'show server_version'
set -euo pipefail

: "${SUPABASE_DB_URL:?set SUPABASE_DB_URL}"
: "${RDS_DB_URL:?set RDS_DB_URL}"

DUMP=app_public.dump
LIST=restore.list

echo "1/4 dumping public schema from Supabase"
pg_dump "$SUPABASE_DB_URL" \
  --schema=public \
  --no-owner --no-privileges \
  --format=custom --file="$DUMP"

echo "2/4 building restore list (skips RLS policies and the public schema itself, which RDS already has)"
pg_restore --list "$DUMP" | grep -v -e ' POLICY ' -e ' SCHEMA - public ' -e ' COMMENT - SCHEMA public ' > "$LIST"

echo "3/4 restoring into RDS"
pg_restore --dbname="$RDS_DB_URL" \
  --no-owner --no-privileges \
  --use-list="$LIST" \
  --exit-on-error \
  "$DUMP"

echo "4/4 comparing exact row counts"
count_sql="
select format('select %L as t, count(*) as n from public.%I', tablename, tablename)
from pg_tables where schemaname = 'public' order by tablename"
build_union() {
  psql "$1" -At -c "$count_sql" | paste -sd'|' | sed 's/|/ union all /g'
}
q="$(build_union "$SUPABASE_DB_URL") order by 1"
psql "$SUPABASE_DB_URL" -At -c "$q" > counts_supabase.txt
psql "$RDS_DB_URL"      -At -c "$q" > counts_rds.txt
if diff -u counts_supabase.txt counts_rds.txt; then
  echo "OK: every table has the same row count"
else
  echo "MISMATCH: see diff above" >&2
  exit 1
fi
