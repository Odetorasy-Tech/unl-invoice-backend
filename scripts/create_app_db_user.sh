#!/usr/bin/env bash
# Creates (or re-passwords) the database user the app logs in with, and
# saves its login in Secrets Manager as "uniterm/app-db".
#
# Why: the RDS master password is rotated by AWS every 7 days. The app uses
# its own user whose password does not rotate on its own. Migrations still
# run as the master user (the migrate task reads the master secret).
#
# Run in CloudShell (af-south-1), after setup_aws.sh and migrate_db.sh:
#     bash create_app_db_user.sh
# Safe to run again: it only resets the app user's password and updates the
# secret. Restart the ECS service afterwards so tasks pick up the new password.
set -euo pipefail

REGION="${AWS_REGION:-af-south-1}"
STACK="${STACK:-uniterm}"
APP_USER="${APP_DB_USER:-uniterm_app}"
SECRET_NAME="${APP_DB_SECRET:-uniterm/app-db}"
DB_NAME="${DB_NAME:-uniterm}"

command -v psql >/dev/null || { echo "psql missing. Install: sudo dnf install -y postgresql17"; exit 1; }

out() {
  aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}
DB_HOST="$(out DbEndpoint)"
MASTER_ARN="$(out DbSecretArn)"
[ -n "$DB_HOST" ] && [ "$DB_HOST" != "None" ] || { echo "Stack $STACK not found in $REGION"; exit 1; }

MASTER_JSON="$(aws secretsmanager get-secret-value --region "$REGION" --secret-id "$MASTER_ARN" --query SecretString --output text)"
MASTER_USER="$(python3 -c 'import json,sys;print(json.loads(sys.argv[1])["username"])' "$MASTER_JSON")"
export PGPASSWORD="$(python3 -c 'import json,sys;print(json.loads(sys.argv[1])["password"])' "$MASTER_JSON")"
# Letters and digits only: safe in URLs and env files.
APP_PASS="$(python3 -c 'import secrets,string;a=string.ascii_letters+string.digits;print("".join(secrets.choice(a) for _ in range(40)))')"

echo "Connecting to $DB_HOST as $MASTER_USER ..."
if ! psql "host=$DB_HOST port=5432 dbname=$DB_NAME user=$MASTER_USER sslmode=require connect_timeout=10" -c "select 1" >/dev/null; then
  echo "Cannot reach the database from here. If CloudShell's IP changed since setup_aws.sh,"
  echo "re-run setup_aws.sh (it updates the allowed IP), then run this again."
  exit 1
fi

psql "host=$DB_HOST port=5432 dbname=$DB_NAME user=$MASTER_USER sslmode=require" \
  -v ON_ERROR_STOP=1 -q \
  -v app_user="$APP_USER" -v app_pass="$APP_PASS" -v master="$MASTER_USER" -v db="$DB_NAME" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN', :'app_user')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user') \gexec
SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L', :'app_user', :'app_pass') \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'db', :'app_user') \gexec
SELECT format('GRANT USAGE ON SCHEMA public TO %I', :'app_user') \gexec
-- Existing tables and sequences: read/write rows only (no DROP/ALTER).
SELECT format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I', :'app_user') \gexec
SELECT format('GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO %I', :'app_user') \gexec
-- Tables that future migrations create (as the master user) get the same rights.
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I', :'master', :'app_user') \gexec
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO %I', :'master', :'app_user') \gexec
SQL
unset PGPASSWORD

SECRET_JSON="$(python3 - "$APP_USER" "$APP_PASS" "$DB_HOST" "$DB_NAME" <<'PY'
import json, sys
u, p, h, d = sys.argv[1:5]
print(json.dumps({"engine": "postgres", "username": u, "password": p, "host": h, "port": "5432", "dbname": d}))
PY
)"

if aws secretsmanager describe-secret --region "$REGION" --secret-id "$SECRET_NAME" >/dev/null 2>&1; then
  aws secretsmanager put-secret-value --region "$REGION" --secret-id "$SECRET_NAME" --secret-string "$SECRET_JSON" >/dev/null
  echo "Updated secret $SECRET_NAME"
else
  aws secretsmanager create-secret --region "$REGION" --name "$SECRET_NAME" \
    --description "Uniterm app database login (not the master user)" \
    --secret-string "$SECRET_JSON" >/dev/null
  echo "Created secret $SECRET_NAME"
fi
unset APP_PASS SECRET_JSON

echo
echo "Done. App DB user: $APP_USER. Login stored in Secrets Manager: $SECRET_NAME"
echo "If the ECS service already runs, restart it so it reads the new password:"
echo "  bash scripts/deploy.sh restart"
