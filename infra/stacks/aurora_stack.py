"""Aurora stack — the pgvector store for the Aurora knowledge base.

Aurora PostgreSQL Serverless v2 holds the vectors, chunk text and metadata.
Bedrock Knowledge Bases reaches it only through the RDS Data API, so the
cluster sits in isolated subnets with no inbound rules, no public access and
no NAT gateway. With a minimum capacity of 0 ACU it pauses when idle.

The stack also runs the database setup (``infra/lambda/kb_schema``) as a custom
resource, so everything the knowledge base needs exists once this stack is
deployed.
"""

from pathlib import Path

from constructs import Construct
import aws_cdk as cdk
from aws_cdk import (
    aws_ec2 as ec2,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_rds as rds,
    aws_secretsmanager as secretsmanager,
    custom_resources as cr,
)

from stacks.settings import KnowledgeBaseSettings

SCHEMA_CODE_DIR = Path(__file__).resolve().parents[1] / "lambda" / "kb_schema"
ADMIN_USERNAME = "factor_admin"
BEDROCK_USERNAME = "bedrock_user"
# Bump to force the migration to run again on the next deploy.
SCHEMA_VERSION = "1"


class AuroraStack(cdk.Stack):
    """Aurora PostgreSQL Serverless v2 cluster prepared as a Bedrock vector store."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        settings: KnowledgeBaseSettings,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self.settings = settings

        # Isolated subnets only: nothing in this VPC needs the internet, so there
        # is no NAT gateway to pay for.
        self.vpc = ec2.Vpc(
            self, "Vpc",
            max_azs=2,
            nat_gateways=0,
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="database",
                    subnet_type=ec2.SubnetType.PRIVATE_ISOLATED,
                    cidr_mask=24,
                ),
            ],
        )
        self.security_group = ec2.SecurityGroup(
            self, "ClusterSecurityGroup",
            vpc=self.vpc,
            description="Aurora knowledge base cluster; no inbound rules (Data API only)",
            allow_all_outbound=False,
        )

        major_version = settings.aurora_engine_version.split(".")[0]
        self.cluster = rds.DatabaseCluster(
            self, "Cluster",
            engine=rds.DatabaseClusterEngine.aurora_postgres(
                version=rds.AuroraPostgresEngineVersion.of(
                    settings.aurora_engine_version, major_version,
                    serverless_v2_auto_pause_supported=True,
                ),
            ),
            writer=rds.ClusterInstance.serverless_v2("writer", publicly_accessible=False),
            serverless_v2_min_capacity=settings.aurora_min_capacity_acu,
            serverless_v2_max_capacity=settings.aurora_max_capacity_acu,
            serverless_v2_auto_pause_duration=cdk.Duration.seconds(
                settings.aurora_auto_pause_seconds
            ),
            enable_data_api=True,
            vpc=self.vpc,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_ISOLATED),
            security_groups=[self.security_group],
            default_database_name=settings.aurora_database_name,
            # The admin password is generated and kept in Secrets Manager.
            credentials=rds.Credentials.from_generated_secret(ADMIN_USERNAME),
            storage_encrypted=True,
            deletion_protection=settings.aurora_deletion_protection,
            removal_policy=cdk.RemovalPolicy.SNAPSHOT,
        )
        self.admin_secret = self.cluster.secret

        # Credentials Bedrock Knowledge Bases uses. The password is generated here
        # and never appears in the template, the repository or the logs.
        self.bedrock_user_secret = secretsmanager.Secret(
            self, "BedrockUserSecret",
            description="Database credentials for Bedrock Knowledge Bases (bedrock_user)",
            generate_secret_string=secretsmanager.SecretStringGenerator(
                secret_string_template=f'{{"username": "{BEDROCK_USERNAME}"}}',
                generate_string_key="password",
                exclude_punctuation=True,
                password_length=32,
            ),
        )

        # --- Database setup, through the Data API -------------------------------
        self.schema_function = lambda_.Function(
            self, "SchemaFunction",
            description="Idempotent pgvector schema setup for the Aurora knowledge base",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(SCHEMA_CODE_DIR), exclude=["__pycache__", "*.pyc"]),
            timeout=cdk.Duration.minutes(10),
            environment={
                "CLUSTER_ARN": self.cluster.cluster_arn,
                "ADMIN_SECRET_ARN": self.admin_secret.secret_arn,
                "BEDROCK_USER_SECRET_ARN": self.bedrock_user_secret.secret_arn,
            },
        )
        self.schema_function.add_to_role_policy(
            iam.PolicyStatement(
                sid="RunSchemaStatements",
                actions=["rds-data:ExecuteStatement"],
                resources=[self.cluster.cluster_arn],
            )
        )
        self.admin_secret.grant_read(self.schema_function)
        self.bedrock_user_secret.grant_read(self.schema_function)

        provider = cr.Provider(self, "SchemaProvider", on_event_handler=self.schema_function)
        self.schema = cdk.CustomResource(
            self, "Schema",
            service_token=provider.service_token,
            properties={
                "DatabaseName": settings.aurora_database_name,
                "TableName": settings.aurora_table_name,
                "EmbeddingDimension": str(settings.embedding_dimension),
                "MetadataFiltering": str(settings.metadata_filtering).lower(),
                "SchemaVersion": SCHEMA_VERSION,
            },
        )
        # The writer instance must be available before any statement can run.
        self.schema.node.add_dependency(self.cluster)

        cdk.CfnOutput(self, "ClusterArn", value=self.cluster.cluster_arn)
        cdk.CfnOutput(self, "ClusterIdentifier", value=self.cluster.cluster_identifier)
        cdk.CfnOutput(self, "DatabaseName", value=settings.aurora_database_name)
        cdk.CfnOutput(self, "BedrockUserSecretArn", value=self.bedrock_user_secret.secret_arn)
