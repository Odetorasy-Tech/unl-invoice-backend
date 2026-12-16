#!/usr/bin/env bash
# Lets GitHub Actions deploy without stored AWS keys (OpenID Connect).
# Creates the GitHub identity provider (once per account) and a role that
# only the given repo's main branch can use, with only the rights deploy.sh needs.
#
#   GITHUB_REPO=your-org/uniterm-api bash scripts/setup_github_deploy.sh
#
# Then in GitHub: Settings -> Secrets and variables -> Actions -> Variables:
#   AWS_DEPLOY_ROLE_ARN = (printed at the end)
set -euo pipefail

REGION="${AWS_REGION:-af-south-1}"
ECS_STACK="${ECS_STACK:-uniterm-ecs}"
BRANCH="${GITHUB_BRANCH:-main}"
ROLE_NAME="${ROLE_NAME:-uniterm-github-deploy}"
: "${GITHUB_REPO:?Set GITHUB_REPO=owner/repo}"

ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
PROVIDER_ARN="arn:aws:iam::${ACCOUNT}:oidc-provider/token.actions.githubusercontent.com"

out() {
  aws cloudformation describe-stacks --region "$REGION" --stack-name "$ECS_STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}
CLUSTER="$(out ClusterName)"
SERVICE="$(out ServiceName)"
MIGRATE_FAMILY="$(out MigrateTaskFamily)"
ECR_URI="$(out EcrRepositoryUri)"
EXEC_ROLE="$(out ExecutionRoleArn)"
TASK_ROLE="$(out TaskRoleArn)"
LOG_GROUP="$(out LogGroupName)"
REPO="${ECR_URI##*/}"
[ -n "$CLUSTER" ] && [ "$CLUSTER" != "None" ] || { echo "Run scripts/setup_ecs.sh first."; exit 1; }

if ! aws iam get-open-id-connect-provider --open-id-connect-provider-arn "$PROVIDER_ARN" >/dev/null 2>&1; then
  echo "Creating the GitHub OIDC provider"
  # AWS validates GitHub's certificate itself; the thumbprint is only a required placeholder.
  aws iam create-open-id-connect-provider \
    --url https://token.actions.githubusercontent.com \
    --client-id-list sts.amazonaws.com \
    --thumbprint-list 6938fd4d98bab03faadb97b34396831e3780aea1 >/dev/null
fi

TRUST="$(cat <<JSON
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": { "Federated": "$PROVIDER_ARN" },
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {
      "StringEquals": {
        "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
        "token.actions.githubusercontent.com:sub": "repo:${GITHUB_REPO}:ref:refs/heads/${BRANCH}"
      }
    }
  }]
}
JSON
)"

POLICY="$(cat <<JSON
{
  "Version": "2012-10-17",
  "Statement": [
    { "Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*" },
    { "Effect": "Allow",
      "Action": ["ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart",
                 "ecr:CompleteLayerUpload", "ecr:PutImage", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
      "Resource": "arn:aws:ecr:${REGION}:${ACCOUNT}:repository/${REPO}" },
    { "Effect": "Allow", "Action": "cloudformation:DescribeStacks",
      "Resource": "arn:aws:cloudformation:${REGION}:${ACCOUNT}:stack/${ECS_STACK}/*" },
    { "Effect": "Allow", "Action": "ecs:RunTask",
      "Resource": "arn:aws:ecs:${REGION}:${ACCOUNT}:task-definition/${MIGRATE_FAMILY}:*" },
    { "Effect": "Allow", "Action": ["ecs:DescribeTasks"],
      "Resource": "arn:aws:ecs:${REGION}:${ACCOUNT}:task/${CLUSTER}/*" },
    { "Effect": "Allow", "Action": ["ecs:UpdateService", "ecs:DescribeServices"],
      "Resource": "arn:aws:ecs:${REGION}:${ACCOUNT}:service/${CLUSTER}/${SERVICE}" },
    { "Effect": "Allow", "Action": "iam:PassRole", "Resource": ["${EXEC_ROLE}", "${TASK_ROLE}"] },
    { "Effect": "Allow", "Action": "logs:GetLogEvents",
      "Resource": "arn:aws:logs:${REGION}:${ACCOUNT}:log-group:${LOG_GROUP}:*" }
  ]
}
JSON
)"

if aws iam get-role --role-name "$ROLE_NAME" >/dev/null 2>&1; then
  aws iam update-assume-role-policy --role-name "$ROLE_NAME" --policy-document "$TRUST"
else
  aws iam create-role --role-name "$ROLE_NAME" --assume-role-policy-document "$TRUST" \
    --description "GitHub Actions deploy for $GITHUB_REPO ($BRANCH)" >/dev/null
fi
aws iam put-role-policy --role-name "$ROLE_NAME" --policy-name deploy --policy-document "$POLICY"

ROLE_ARN="$(aws iam get-role --role-name "$ROLE_NAME" --query Role.Arn --output text)"
echo
echo "Done. In GitHub ($GITHUB_REPO): Settings -> Secrets and variables -> Actions -> Variables -> New variable"
echo "  Name:  AWS_DEPLOY_ROLE_ARN"
echo "  Value: $ROLE_ARN"
echo "Every push to $BRANCH then deploys."
