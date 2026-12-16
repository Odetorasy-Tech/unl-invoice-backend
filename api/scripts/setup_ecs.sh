#!/usr/bin/env bash
# Creates/updates the ECS part: app secrets, load balancer, task definitions,
# service and weekly scheduled jobs (CloudFormation stack "uniterm-ecs").
#
# Run in CloudShell (af-south-1) from the project folder, after:
#   1. setup_aws.sh          (network, database, bucket, ECR repo)
#   2. migrate_db.sh         (data copied from Supabase)
#   3. create_app_db_user.sh (the app's own DB login)
#
#   FRONTEND_URL=https://your-site.netlify.app \
#   API_DOMAIN=api.example.com \
#   EMAIL_HOST_USER=accounts@example.com \
#   bash scripts/setup_ecs.sh
#
# Optional: CERTIFICATE_ARN=arn:aws:acm:af-south-1:...  (HTTPS; strongly recommended,
# login cookies need HTTPS). Without it, use REQUEST_CERT=1 once to request one.
# Safe to run again; it only applies changes.
set -euo pipefail

REGION="${AWS_REGION:-af-south-1}"
BASE_STACK="${STACK:-uniterm}"
ECS_STACK="${ECS_STACK:-uniterm-ecs}"
CONFIG_SECRET="${APP_CONFIG_SECRET:-uniterm/app-config}"
APP_DB_SECRET="${APP_DB_SECRET:-uniterm/app-db}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"

: "${FRONTEND_URL:?Set FRONTEND_URL, e.g. FRONTEND_URL=https://invoice.example.com}"
API_DOMAIN="${API_DOMAIN:-}"
EMAIL_HOST_USER="${EMAIL_HOST_USER:-}"
EMAIL_FROM="${EMAIL_FROM:-$EMAIL_HOST_USER}"
CERTIFICATE_ARN="${CERTIFICATE_ARN:-}"
# Microsoft 365 (optional). SMTP option: MS_SMTP_USER. Graph option: MS_TENANT_ID, MS_CLIENT_ID, MS_SENDER.
MS_SMTP_USER="${MS_SMTP_USER:-}"
MS_SENDER="${MS_SENDER:-}"
MS_TENANT_ID="${MS_TENANT_ID:-}"
MS_CLIENT_ID="${MS_CLIENT_ID:-}"
MS_FROM="${MS_FROM:-}"

out() {
  aws cloudformation describe-stacks --region "$REGION" --stack-name "$1" \
    --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text
}

echo "== Reading the base stack ($BASE_STACK)"
VPC_ID="$(out "$BASE_STACK" VpcId)"
PUBLIC_SUBNETS="$(out "$BASE_STACK" PublicSubnets)"
APP_SG="$(out "$BASE_STACK" AppSecurityGroupId)"
DB_HOST="$(out "$BASE_STACK" DbEndpoint)"
DB_MASTER_SECRET="$(out "$BASE_STACK" DbSecretArn)"
BUCKET="$(out "$BASE_STACK" FilesBucketName)"
ECR_URI="$(out "$BASE_STACK" EcrRepositoryUri)"

APP_DB_SECRET_ARN="$(aws secretsmanager describe-secret --region "$REGION" --secret-id "$APP_DB_SECRET" --query ARN --output text 2>/dev/null || true)"
if [ -z "$APP_DB_SECRET_ARN" ]; then
  echo "Secret $APP_DB_SECRET not found. Run scripts/create_app_db_user.sh first."
  exit 1
fi

echo "== App secrets ($CONFIG_SECRET)"
if aws secretsmanager describe-secret --region "$REGION" --secret-id "$CONFIG_SECRET" >/dev/null 2>&1; then
  echo "Exists. Keeping it. (To change the email password: UPDATE_EMAIL_PASSWORD=1)"
  if [ "${UPDATE_EMAIL_PASSWORD:-0}" = "1" ]; then
    read -r -s -p "Turbify app password for $EMAIL_HOST_USER: " EMAIL_PASS; echo
    CURRENT="$(aws secretsmanager get-secret-value --region "$REGION" --secret-id "$CONFIG_SECRET" --query SecretString --output text)"
    NEW="$(EMAIL_PASS="$EMAIL_PASS" python3 -c 'import json,os,sys;d=json.loads(sys.argv[1]);d["EMAIL_HOST_PASSWORD"]=os.environ["EMAIL_PASS"];print(json.dumps(d))' "$CURRENT")"
    aws secretsmanager put-secret-value --region "$REGION" --secret-id "$CONFIG_SECRET" --secret-string "$NEW" >/dev/null
    unset EMAIL_PASS CURRENT NEW
    echo "Email password updated."
  fi
else
  read -r -s -p "Turbify app password for ${EMAIL_HOST_USER:-the mailbox} (Enter to skip for now): " EMAIL_PASS; echo
  CONFIG_JSON="$(EMAIL_PASS="$EMAIL_PASS" python3 -c '
import json, os, secrets
print(json.dumps({
    "DJANGO_SECRET_KEY": secrets.token_urlsafe(50),
    "AUTH_SECRET": secrets.token_hex(32),
    "EMAIL_HOST_PASSWORD": os.environ.get("EMAIL_PASS", ""),
}))')"
  aws secretsmanager create-secret --region "$REGION" --name "$CONFIG_SECRET" \
    --description "Uniterm API settings (Django key, auth secret, email password)" \
    --secret-string "$CONFIG_JSON" >/dev/null
  unset EMAIL_PASS CONFIG_JSON
  echo "Created."
fi
# Make sure every key the tasks read exists (empty is fine), and ask for
# Microsoft passwords when asked to: UPDATE_MS_SMTP_PASSWORD=1 / UPDATE_MS_CLIENT_SECRET=1
CURRENT="$(aws secretsmanager get-secret-value --region "$REGION" --secret-id "$CONFIG_SECRET" --query SecretString --output text)"
MS_SMTP_PASS=""; MS_SECRET=""
if [ "${UPDATE_MS_SMTP_PASSWORD:-0}" = "1" ]; then
  read -r -s -p "Microsoft 365 password for ${MS_SMTP_USER:-the mailbox}: " MS_SMTP_PASS; echo
fi
if [ "${UPDATE_MS_CLIENT_SECRET:-0}" = "1" ]; then
  read -r -s -p "Microsoft app client secret (the Value, not the ID): " MS_SECRET; echo
fi
NEW="$(MS_SMTP_PASS="$MS_SMTP_PASS" MS_SECRET="$MS_SECRET" python3 -c '
import json, os, sys
d = json.loads(sys.argv[1])
changed = False
for key, env in (("MS_SMTP_PASSWORD", "MS_SMTP_PASS"), ("MS_CLIENT_SECRET", "MS_SECRET")):
    if os.environ.get(env):
        d[key] = os.environ[env]; changed = True
    elif key not in d:
        d[key] = ""; changed = True
print(json.dumps(d) if changed else "")' "$CURRENT")"
if [ -n "$NEW" ]; then
  aws secretsmanager put-secret-value --region "$REGION" --secret-id "$CONFIG_SECRET" --secret-string "$NEW" >/dev/null
  echo "App secrets updated."
fi
unset CURRENT NEW MS_SMTP_PASS MS_SECRET

CONFIG_SECRET_ARN="$(aws secretsmanager describe-secret --region "$REGION" --secret-id "$CONFIG_SECRET" --query ARN --output text)"

if [ -z "$CERTIFICATE_ARN" ] && [ "${REQUEST_CERT:-0}" = "1" ]; then
  : "${API_DOMAIN:?Set API_DOMAIN to request a certificate}"
  CERTIFICATE_ARN="$(aws acm request-certificate --region "$REGION" --domain-name "$API_DOMAIN" \
    --validation-method DNS --query CertificateArn --output text)"
  sleep 5
  echo
  echo "Certificate requested: $CERTIFICATE_ARN"
  echo "Add this DNS record at your domain host, wait until the certificate shows 'Issued',"
  echo "then run this script again with CERTIFICATE_ARN=$CERTIFICATE_ARN"
  aws acm describe-certificate --region "$REGION" --certificate-arn "$CERTIFICATE_ARN" \
    --query "Certificate.DomainValidationOptions[0].ResourceRecord" --output table
  exit 0
fi

# No image pushed yet: create everything with 0 tasks. deploy.sh starts them.
if aws ecr describe-images --region "$REGION" --repository-name "${ECR_URI##*/}" --image-ids imageTag=latest >/dev/null 2>&1; then
  DESIRED="${DESIRED_COUNT:-1}"
else
  DESIRED=0
  echo "No image in ECR yet: the service is created with 0 tasks. Run scripts/deploy.sh next."
fi

PUBLIC_API_BASE_URL=""
[ -n "$API_DOMAIN" ] && PUBLIC_API_BASE_URL="https://$API_DOMAIN"

# Certificate and Turbify values: only sent when given, so a re-run without
# them keeps what the stack already has (never silently drops HTTPS).
KEEP_PARAMS=()
[ -n "$CERTIFICATE_ARN" ] && KEEP_PARAMS+=("CertificateArn=$CERTIFICATE_ARN")
[ -n "$EMAIL_HOST_USER" ] && KEEP_PARAMS+=("EmailHostUser=$EMAIL_HOST_USER")
[ -n "$EMAIL_FROM" ] && KEEP_PARAMS+=("EmailFrom=$EMAIL_FROM")

# Microsoft values: only sent when given, so a re-run without them keeps the old ones.
MS_PARAMS=()
[ -n "$MS_SMTP_USER" ] && MS_PARAMS+=("MsSmtpUser=$MS_SMTP_USER")
[ -n "$MS_SENDER" ] && MS_PARAMS+=("MsSender=$MS_SENDER")
[ -n "$MS_TENANT_ID" ] && MS_PARAMS+=("MsTenantId=$MS_TENANT_ID")
[ -n "$MS_CLIENT_ID" ] && MS_PARAMS+=("MsClientId=$MS_CLIENT_ID")
[ -n "$MS_FROM" ] && MS_PARAMS+=("MsFrom=$MS_FROM")

echo "== Deploying stack $ECS_STACK (5-10 minutes)"
aws cloudformation deploy \
  --region "$REGION" \
  --stack-name "$ECS_STACK" \
  --template-file "$HERE/deploy/ecs.yml" \
  --capabilities CAPABILITY_IAM \
  --no-fail-on-empty-changeset \
  --parameter-overrides \
    VpcId="$VPC_ID" \
    PublicSubnets="$PUBLIC_SUBNETS" \
    AppSecurityGroupId="$APP_SG" \
    EcrRepositoryUri="$ECR_URI" \
    DbHost="$DB_HOST" \
    DbMasterSecretArn="$DB_MASTER_SECRET" \
    AppDbSecretArn="$APP_DB_SECRET_ARN" \
    AppConfigSecretArn="$CONFIG_SECRET_ARN" \
    FilesBucketName="$BUCKET" \
    FrontendUrl="$FRONTEND_URL" \
    CookieSameSite="${COOKIE_SAME_SITE:-lax}" \
    PublicApiBaseUrl="$PUBLIC_API_BASE_URL" \
    "${KEEP_PARAMS[@]}" \
    "${MS_PARAMS[@]}" \
    DesiredCount="$DESIRED"

echo
aws cloudformation describe-stacks --region "$REGION" --stack-name "$ECS_STACK" \
  --query "Stacks[0].Outputs[].[OutputKey,OutputValue]" --output table
echo
echo "Next: bash scripts/deploy.sh   (build, push, migrate, start)"
if [ -n "$API_DOMAIN" ]; then
  echo "DNS: add a CNAME  $API_DOMAIN  ->  $(out "$ECS_STACK" LoadBalancerDns)"
fi
