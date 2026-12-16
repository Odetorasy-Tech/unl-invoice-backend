#!/usr/bin/env bash
# Git -> ECR -> ECS. Builds the image from this folder, pushes it, runs the
# database migrations, then rolls the API service onto the new image.
#
#   bash scripts/deploy.sh            build, push, migrate, roll out
#                                     (SKIP_MIGRATE=1 skips migrate when nothing changed)
#   bash scripts/deploy.sh migrate    only run migrations (current :latest image)
#   bash scripts/deploy.sh restart    restart the API tasks (e.g. after a secret change)
#   bash scripts/deploy.sh manage compress_documents
#                                     run a manage.py command once on AWS (output printed)
#
# Needs: docker, aws CLI, git. Runs from GitHub Actions (.github/workflows/deploy.yml)
# or any machine with Docker and AWS credentials.
set -euo pipefail

REGION="${AWS_REGION:-af-south-1}"
ECS_STACK="${ECS_STACK:-uniterm-ecs}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
CMD="${1:-deploy}"

out() {
  aws cloudformation describe-stacks --region "$REGION" --stack-name "$ECS_STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}
CLUSTER="$(out ClusterName)"
SERVICE="$(out ServiceName)"
MIGRATE_TD="$(out MigrateTaskDefinitionArn)"
SUBNETS="$(out PublicSubnets)"
APP_SG="$(out AppSecurityGroupId)"
ECR_URI="$(out EcrRepositoryUri)"
LOG_GROUP="$(out LogGroupName)"
REPO="${ECR_URI##*/}"
REGISTRY="${ECR_URI%%/*}"
[ -n "$CLUSTER" ] && [ "$CLUSTER" != "None" ] || { echo "Stack $ECS_STACK not found. Run scripts/setup_ecs.sh first."; exit 1; }

run_migrations() {
  echo "== Running migrations"
  local task exit_code
  task="$(aws ecs run-task --region "$REGION" --cluster "$CLUSTER" --task-definition "$MIGRATE_TD" \
    --launch-type FARGATE \
    --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$APP_SG],assignPublicIp=ENABLED}" \
    --query 'tasks[0].taskArn' --output text)"
  [ -n "$task" ] && [ "$task" != "None" ] || { echo "Could not start the migrate task"; return 1; }
  echo "Task: ${task##*/} (usually 1-2 minutes)"
  aws ecs wait tasks-stopped --region "$REGION" --cluster "$CLUSTER" --tasks "$task"
  exit_code="$(aws ecs describe-tasks --region "$REGION" --cluster "$CLUSTER" --tasks "$task" \
    --query 'tasks[0].containers[0].exitCode' --output text)"
  echo "Migration log:"
  aws logs get-log-events --region "$REGION" --log-group-name "$LOG_GROUP" \
    --log-stream-name "migrate/migrate/${task##*/}" --query 'events[].message' --output text 2>/dev/null | tr '\t' '\n' | tail -40 || true
  if [ "$exit_code" != "0" ]; then
    echo "Migrations FAILED (exit code: $exit_code). The service was not changed."
    aws ecs describe-tasks --region "$REGION" --cluster "$CLUSTER" --tasks "$task" \
      --query 'tasks[0].[stoppedReason,containers[0].reason]' --output text || true
    return 1
  fi
  echo "Migrations OK"
}

roll_service() {
  echo "== Rolling out $SERVICE"
  local desired
  desired="$(aws ecs describe-services --region "$REGION" --cluster "$CLUSTER" --services "$SERVICE" \
    --query 'services[0].desiredCount' --output text)"
  local args=(--region "$REGION" --cluster "$CLUSTER" --service "$SERVICE" --force-new-deployment)
  [ "$desired" = "0" ] && args+=(--desired-count "${DESIRED_COUNT:-1}")
  aws ecs update-service "${args[@]}" --query 'service.serviceName' --output text >/dev/null
  echo "Waiting for the new tasks to pass health checks (up to ~10 minutes)..."
  aws ecs wait services-stable --region "$REGION" --cluster "$CLUSTER" --services "$SERVICE"
  echo "Service is up."
}

run_manage() {
  [ $# -gt 0 ] || { echo "Usage: $0 manage <command> [args]"; return 2; }
  echo "== Running: python manage.py $*"
  local td task exit_code overrides
  td="$(aws ecs describe-services --region "$REGION" --cluster "$CLUSTER" --services "$SERVICE" \
    --query 'services[0].taskDefinition' --output text)"
  overrides="$(python3 -c 'import json,sys; print(json.dumps({"containerOverrides":[{"name":"api","command":["python","manage.py"]+sys.argv[1:]}]}))' "$@")"
  task="$(aws ecs run-task --region "$REGION" --cluster "$CLUSTER" --task-definition "$td" \
    --launch-type FARGATE --overrides "$overrides" \
    --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$APP_SG],assignPublicIp=ENABLED}" \
    --query 'tasks[0].taskArn' --output text)"
  echo "Task: ${task##*/} (this can take a while for big jobs)"
  aws ecs wait tasks-stopped --region "$REGION" --cluster "$CLUSTER" --tasks "$task" || \
    echo "Still running after 10 minutes; it carries on. Check the logs: $LOG_GROUP, stream api/api/${task##*/}"
  aws logs get-log-events --region "$REGION" --log-group-name "$LOG_GROUP" \
    --log-stream-name "api/api/${task##*/}" --query 'events[].message' --output text 2>/dev/null | tr '\t' '\n' | tail -60 || true
  exit_code="$(aws ecs describe-tasks --region "$REGION" --cluster "$CLUSTER" --tasks "$task" \
    --query 'tasks[0].containers[0].exitCode' --output text)"
  echo "Exit code: $exit_code"
}

case "$CMD" in
  migrate) run_migrations; exit ;;
  manage) shift; run_manage "$@"; exit ;;
  restart) roll_service; exit ;;
  deploy) ;;
  *) echo "Usage: $0 [deploy|migrate|restart|manage <command>]"; exit 2 ;;
esac

cd "$HERE"
TAG="$(git rev-parse --short=12 HEAD 2>/dev/null || date +%Y%m%d%H%M%S)"
if [ -n "$(git status --porcelain 2>/dev/null || true)" ]; then
  TAG="$TAG-dirty-$(date +%H%M%S)"
fi

echo "== Building $REPO:$TAG"
aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "$REGISTRY"
if [ "${BUILDX_CACHE:-0}" = "1" ]; then
  # Layer cache kept in ECR (tag :buildcache). The system packages and the
  # pip install layers are reused until the Dockerfile or requirements.txt
  # change, so a normal deploy only copies the code.
  docker buildx build --platform linux/amd64 --load \
    --cache-from "type=registry,ref=$ECR_URI:buildcache" \
    --cache-to "type=registry,ref=$ECR_URI:buildcache,mode=max,image-manifest=true,oci-mediatypes=true" \
    -t "$ECR_URI:$TAG" .
else
  docker build --platform linux/amd64 -t "$ECR_URI:$TAG" .
fi
docker push "$ECR_URI:$TAG"

# Remember the current :latest so a failed migration can put it back.
PREV_MANIFEST="$(aws ecr batch-get-image --region "$REGION" --repository-name "$REPO" \
  --image-ids imageTag=latest --query 'images[0].imageManifest' --output text 2>/dev/null || true)"
PREV_TYPE="$(aws ecr batch-get-image --region "$REGION" --repository-name "$REPO" \
  --image-ids imageTag=latest --query 'images[0].imageManifestMediaType' --output text 2>/dev/null || true)"

docker tag "$ECR_URI:$TAG" "$ECR_URI:latest"
docker push "$ECR_URI:latest"

if [ "${SKIP_MIGRATE:-0}" = "1" ]; then
  echo "== No new migrations: migrate skipped"
elif ! run_migrations; then
  if [ -n "$PREV_MANIFEST" ] && [ "$PREV_MANIFEST" != "None" ]; then
    echo "Putting the previous image back as :latest"
    aws ecr put-image --region "$REGION" --repository-name "$REPO" --image-tag latest \
      --image-manifest "$PREV_MANIFEST" --image-manifest-media-type "$PREV_TYPE" >/dev/null || \
      echo "Could not restore :latest. Running tasks are unaffected; fix and deploy again."
  fi
  exit 1
fi

roll_service
echo
echo "Deployed $TAG"
