#!/usr/bin/env bash
# One-shot AWS setup for the Uniterm Invoice backend.
# Run in AWS CloudShell (top bar, ">_" icon), in the region you want.
#
# Creates (as one CloudFormation stack, so it can be re-run or removed cleanly):
#   - VPC with 2 public + 2 private subnets across 2 availability zones
#   - Internet gateway and route tables
#   - Security groups: one for the app, one for the database
#   - RDS PostgreSQL (password generated and kept in Secrets Manager)
#   - Private, encrypted S3 bucket for uploaded files
#   - ECR repository for the Django app's Docker image
#
# No NAT gateway is created (it costs about $32/month even when idle).
#
# Usage:
#   ./setup_aws.sh            # create, or update if it already exists
#   PG_MAJOR=15 ./setup_aws.sh  # match your Supabase Postgres major version
#
# Re-running is safe. It also refreshes the database firewall rule to
# CloudShell's current IP, which changes between CloudShell sessions.
set -euo pipefail

STACK="${STACK:-uniterm}"          # lowercase letters, digits, hyphens only
PG_MAJOR="${PG_MAJOR:-17}"
DB_CLASS="${DB_CLASS:-db.t4g.micro}"
REGION="${AWS_REGION:-$(aws configure get region || true)}"
: "${REGION:?No region found. Pick a region in the top-right of the AWS console and reopen CloudShell.}"

MY_IP="$(curl -s https://checkip.amazonaws.com | tr -d '[:space:]')"
echo "Region:        $REGION"
echo "Stack:         $STACK"
echo "Postgres:      $PG_MAJOR ($DB_CLASS)"
echo "Allowed IP:    $MY_IP/32 (this CloudShell)"
echo

TEMPLATE="$(mktemp --suffix=.yaml)"
cat > "$TEMPLATE" <<'YAML'
AWSTemplateFormatVersion: "2010-09-09"
Description: Uniterm Invoice - network, database, file storage, image registry

Parameters:
  PgMajor:
    Type: String
  DbInstanceClass:
    Type: String
  AdminCidr:
    Type: String
    Description: IP allowed to reach the database directly (CloudShell), e.g. 1.2.3.4/32
  DbPubliclyAccessible:
    Type: String
    AllowedValues: ["true", "false"]
    Default: "true"

Resources:
  # ---------- Network ----------
  Vpc:
    Type: AWS::EC2::VPC
    Properties:
      CidrBlock: 10.20.0.0/16
      EnableDnsSupport: true
      EnableDnsHostnames: true
      Tags: [{ Key: Name, Value: !Sub "${AWS::StackName}-vpc" }]

  Igw:
    Type: AWS::EC2::InternetGateway
    Properties:
      Tags: [{ Key: Name, Value: !Sub "${AWS::StackName}-igw" }]

  IgwAttach:
    Type: AWS::EC2::VPCGatewayAttachment
    Properties:
      VpcId: !Ref Vpc
      InternetGatewayId: !Ref Igw

  PublicSubnetA:
    Type: AWS::EC2::Subnet
    Properties:
      VpcId: !Ref Vpc
      CidrBlock: 10.20.0.0/24
      AvailabilityZone: !Select [0, !GetAZs ""]
      MapPublicIpOnLaunch: true
      Tags: [{ Key: Name, Value: !Sub "${AWS::StackName}-public-a" }]

  PublicSubnetB:
    Type: AWS::EC2::Subnet
    Properties:
      VpcId: !Ref Vpc
      CidrBlock: 10.20.1.0/24
      AvailabilityZone: !Select [1, !GetAZs ""]
      MapPublicIpOnLaunch: true
      Tags: [{ Key: Name, Value: !Sub "${AWS::StackName}-public-b" }]

  PrivateSubnetA:
    Type: AWS::EC2::Subnet
    Properties:
      VpcId: !Ref Vpc
      CidrBlock: 10.20.10.0/24
      AvailabilityZone: !Select [0, !GetAZs ""]
      Tags: [{ Key: Name, Value: !Sub "${AWS::StackName}-private-a" }]

  PrivateSubnetB:
    Type: AWS::EC2::Subnet
    Properties:
      VpcId: !Ref Vpc
      CidrBlock: 10.20.11.0/24
      AvailabilityZone: !Select [1, !GetAZs ""]
      Tags: [{ Key: Name, Value: !Sub "${AWS::StackName}-private-b" }]

  PublicRouteTable:
    Type: AWS::EC2::RouteTable
    Properties:
      VpcId: !Ref Vpc
      Tags: [{ Key: Name, Value: !Sub "${AWS::StackName}-public-rt" }]

  PublicDefaultRoute:
    Type: AWS::EC2::Route
    DependsOn: IgwAttach
    Properties:
      RouteTableId: !Ref PublicRouteTable
      DestinationCidrBlock: 0.0.0.0/0
      GatewayId: !Ref Igw

  PublicAssocA:
    Type: AWS::EC2::SubnetRouteTableAssociation
    Properties:
      SubnetId: !Ref PublicSubnetA
      RouteTableId: !Ref PublicRouteTable

  PublicAssocB:
    Type: AWS::EC2::SubnetRouteTableAssociation
    Properties:
      SubnetId: !Ref PublicSubnetB
      RouteTableId: !Ref PublicRouteTable

  PrivateRouteTable:
    Type: AWS::EC2::RouteTable
    Properties:
      VpcId: !Ref Vpc
      Tags: [{ Key: Name, Value: !Sub "${AWS::StackName}-private-rt" }]

  PrivateAssocA:
    Type: AWS::EC2::SubnetRouteTableAssociation
    Properties:
      SubnetId: !Ref PrivateSubnetA
      RouteTableId: !Ref PrivateRouteTable

  PrivateAssocB:
    Type: AWS::EC2::SubnetRouteTableAssociation
    Properties:
      SubnetId: !Ref PrivateSubnetB
      RouteTableId: !Ref PrivateRouteTable

  # Lets resources in private subnets reach S3 without a NAT gateway (free).
  S3Endpoint:
    Type: AWS::EC2::VPCEndpoint
    Properties:
      VpcId: !Ref Vpc
      ServiceName: !Sub "com.amazonaws.${AWS::Region}.s3"
      VpcEndpointType: Gateway
      RouteTableIds: [!Ref PrivateRouteTable, !Ref PublicRouteTable]

  # ---------- Security groups ----------
  AppSecurityGroup:
    Type: AWS::EC2::SecurityGroup
    Properties:
      GroupDescription: Django app
      VpcId: !Ref Vpc
      SecurityGroupIngress:
        - { IpProtocol: tcp, FromPort: 80, ToPort: 80, CidrIp: 0.0.0.0/0 }
        - { IpProtocol: tcp, FromPort: 443, ToPort: 443, CidrIp: 0.0.0.0/0 }
      Tags: [{ Key: Name, Value: !Sub "${AWS::StackName}-app-sg" }]

  DbSecurityGroup:
    Type: AWS::EC2::SecurityGroup
    Properties:
      GroupDescription: PostgreSQL - app and admin IP only
      VpcId: !Ref Vpc
      SecurityGroupIngress:
        - IpProtocol: tcp
          FromPort: 5432
          ToPort: 5432
          SourceSecurityGroupId: !Ref AppSecurityGroup
          Description: Django app
        - IpProtocol: tcp
          FromPort: 5432
          ToPort: 5432
          CidrIp: !Ref AdminCidr
          Description: Admin (CloudShell) - remove after migration
      Tags: [{ Key: Name, Value: !Sub "${AWS::StackName}-db-sg" }]

  # ---------- Database ----------
  # Sits in the public subnets only so CloudShell can reach it during the
  # data copy. After the migration, re-run with DB_PUBLIC=false: the DB
  # loses its public address and only the app can reach it.
  DbSubnetGroup:
    Type: AWS::RDS::DBSubnetGroup
    Properties:
      DBSubnetGroupDescription: Uniterm DB subnets
      SubnetIds: [!Ref PublicSubnetA, !Ref PublicSubnetB]

  Database:
    Type: AWS::RDS::DBInstance
    DeletionPolicy: Snapshot
    UpdateReplacePolicy: Snapshot
    Properties:
      DBInstanceIdentifier: !Sub "${AWS::StackName}-db"
      Engine: postgres
      EngineVersion: !Ref PgMajor
      DBInstanceClass: !Ref DbInstanceClass
      AllocatedStorage: "20"
      MaxAllocatedStorage: 100
      StorageType: gp3
      StorageEncrypted: true
      DBName: uniterm
      MasterUsername: uniterm_admin
      ManageMasterUserPassword: true
      DBSubnetGroupName: !Ref DbSubnetGroup
      VPCSecurityGroups: [!Ref DbSecurityGroup]
      PubliclyAccessible: !Ref DbPubliclyAccessible
      BackupRetentionPeriod: 7
      DeletionProtection: true
      AutoMinorVersionUpgrade: true

  # ---------- File storage ----------
  FilesBucket:
    Type: AWS::S3::Bucket
    DeletionPolicy: Retain
    UpdateReplacePolicy: Retain
    Properties:
      BucketName: !Sub "${AWS::StackName}-files-${AWS::AccountId}"
      PublicAccessBlockConfiguration:
        BlockPublicAcls: true
        BlockPublicPolicy: true
        IgnorePublicAcls: true
        RestrictPublicBuckets: true
      OwnershipControls:
        Rules: [{ ObjectOwnership: BucketOwnerEnforced }]
      BucketEncryption:
        ServerSideEncryptionConfiguration:
          - ServerSideEncryptionByDefault: { SSEAlgorithm: AES256 }
      VersioningConfiguration:
        Status: Enabled
      CorsConfiguration:
        CorsRules:
          - AllowedMethods: [GET, PUT]
            AllowedOrigins: ["*"]
            AllowedHeaders: ["*"]
            MaxAge: 3000

  # ---------- Docker image registry ----------
  AppRepository:
    Type: AWS::ECR::Repository
    Properties:
      RepositoryName: !Sub "${AWS::StackName}-api"
      ImageScanningConfiguration: { ScanOnPush: true }

Outputs:
  VpcId:              { Value: !Ref Vpc }
  PublicSubnets:      { Value: !Join [",", [!Ref PublicSubnetA, !Ref PublicSubnetB]] }
  PrivateSubnets:     { Value: !Join [",", [!Ref PrivateSubnetA, !Ref PrivateSubnetB]] }
  AppSecurityGroupId: { Value: !Ref AppSecurityGroup }
  DbEndpoint:         { Value: !GetAtt Database.Endpoint.Address }
  DbSecretArn:        { Value: !GetAtt Database.MasterUserSecret.SecretArn }
  FilesBucketName:    { Value: !Ref FilesBucket }
  EcrRepositoryUri:   { Value: !GetAtt AppRepository.RepositoryUri }
YAML

echo "Creating/updating stack. The database takes 10-15 minutes. Leave this tab open."
aws cloudformation deploy \
  --region "$REGION" \
  --stack-name "$STACK" \
  --template-file "$TEMPLATE" \
  --no-fail-on-empty-changeset \
  --parameter-overrides \
    PgMajor="$PG_MAJOR" \
    DbInstanceClass="$DB_CLASS" \
    AdminCidr="$MY_IP/32" \
    DbPubliclyAccessible="${DB_PUBLIC:-true}"

out() {
  aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}

DB_HOST="$(out DbEndpoint)"
SECRET_ARN="$(out DbSecretArn)"
BUCKET="$(out FilesBucketName)"

# Build RDS_DB_URL from the generated password and save it privately.
DB_PASS="$(aws secretsmanager get-secret-value --region "$REGION" --secret-id "$SECRET_ARN" \
  --query SecretString --output text | python3 -c 'import json,sys;print(json.load(sys.stdin)["password"])')"
DB_PASS_ENC="$(python3 -c 'import sys,urllib.parse as u;print(u.quote(sys.argv[1], safe=""))' "$DB_PASS")"

ENV_FILE="$HOME/rds.env"
umask 077
cat > "$ENV_FILE" <<EOF
export RDS_DB_URL="postgresql://uniterm_admin:${DB_PASS_ENC}@${DB_HOST}:5432/uniterm?sslmode=require"
export AWS_FILES_BUCKET="${BUCKET}"
EOF

echo
echo "Done."
aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
  --query "Stacks[0].Outputs[].[OutputKey,OutputValue]" --output table
echo
echo "Database connection saved to $ENV_FILE (only you can read it)."
echo "Load it before migrate_db.sh with:   source ~/rds.env"
echo "Files bucket for rclone:             $BUCKET"
