"""Database setup for the Aurora knowledge base, run through the RDS Data API.

Invoked as a CloudFormation custom resource after the Aurora cluster exists and
before the Bedrock knowledge base is created. Every statement is idempotent, so
the migration can run again on any stack update.

The admin user creates the extension, schema and ``bedrock_user`` role;
``bedrock_user`` then creates the table and indexes, so it owns them. Passwords
are read from Secrets Manager inside this function and are never logged or
returned.
"""

import logging
import os
import random
import re
import time

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")
# The generated password excludes punctuation, so it is safe inside a SQL literal.
SAFE_PASSWORD = re.compile(r"^[A-Za-z0-9]{16,128}$")
RESUME_BUDGET_SECONDS = 180
BEDROCK_USER = "bedrock_user"

_rds_data = None
_secrets = None


def _clients():
    global _rds_data, _secrets
    if _rds_data is None:
        _rds_data = boto3.client("rds-data")
        _secrets = boto3.client("secretsmanager")
    return _rds_data, _secrets


def _identifier(value: str) -> str:
    if not IDENTIFIER.match(value):
        raise ValueError(f"Not a plain SQL identifier: {value!r}")
    return value


def admin_statements(schema: str, database: str, metadata_filtering: bool) -> list[str]:
    """Statements run as the admin user (the role's password is set separately)."""
    schema, database = _identifier(schema), _identifier(database)
    statements = [
        "CREATE EXTENSION IF NOT EXISTS vector",
        f"CREATE SCHEMA IF NOT EXISTS {schema}",
        (
            "DO $$ BEGIN "
            f"IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{BEDROCK_USER}') THEN "
            f"CREATE ROLE {BEDROCK_USER} WITH LOGIN; "
            "END IF; END $$"
        ),
        f"GRANT ALL ON SCHEMA {schema} TO {BEDROCK_USER}",
    ]
    if metadata_filtering:
        statements += [
            f"ALTER DATABASE {database} SET hnsw.iterative_scan = 'relaxed_order'",
            f"ALTER DATABASE {database} SET hnsw.max_scan_tuples = 20000",
        ]
    return statements


def table_statements(table: str, dimension: int) -> list[str]:
    """Statements run as bedrock_user. The vector size must equal the embedding size."""
    schema, name = (_identifier(part) for part in table.split("."))
    dimension = int(dimension)
    if not 1 <= dimension <= 16000:
        raise ValueError(f"Invalid vector dimension: {dimension}")
    qualified = f"{schema}.{name}"
    return [
        (
            f"CREATE TABLE IF NOT EXISTS {qualified} ("
            "id uuid PRIMARY KEY, "
            f"embedding vector({dimension}), "
            "chunks text, "
            "metadata json, "
            "custom_metadata jsonb)"
        ),
        (
            f"CREATE INDEX IF NOT EXISTS {name}_embedding_idx ON {qualified} "
            "USING hnsw (embedding vector_cosine_ops) WITH (ef_construction = 256)"
        ),
        (
            f"CREATE INDEX IF NOT EXISTS {name}_chunks_idx ON {qualified} "
            "USING gin (to_tsvector('simple', chunks))"
        ),
        (
            f"CREATE INDEX IF NOT EXISTS {name}_custom_metadata_idx ON {qualified} "
            "USING gin (custom_metadata)"
        ),
    ]


def _execute(sql: str, *, secret_arn: str, cluster_arn: str, database: str, log_sql: bool = True):
    """Run one statement, waiting out a cluster that is resuming from auto-pause."""
    rds_data, _ = _clients()
    deadline = time.monotonic() + RESUME_BUDGET_SECONDS
    attempt = 0
    while True:
        try:
            result = rds_data.execute_statement(
                resourceArn=cluster_arn, secretArn=secret_arn, database=database, sql=sql,
            )
            if log_sql:
                logger.info("Applied: %s", sql[:120])
            return result
        except rds_data.exceptions.DatabaseResumingException:
            pass
        except Exception as exc:  # other ways a waking cluster can answer
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            waking = code in ("DatabaseUnavailableException", "ServiceUnavailableError")
            if not waking and "resum" not in str(exc).lower():
                raise
        attempt += 1
        delay = min(20, 2 ** attempt) * random.uniform(0.5, 1.0)
        if time.monotonic() + delay > deadline:
            raise TimeoutError("Aurora cluster did not resume in time")
        logger.info("Cluster is resuming; retrying in %.1fs", delay)
        time.sleep(delay)


def migrate(properties: dict) -> None:
    cluster_arn = os.environ["CLUSTER_ARN"]
    admin_secret = os.environ["ADMIN_SECRET_ARN"]
    user_secret = os.environ["BEDROCK_USER_SECRET_ARN"]
    database = properties["DatabaseName"]
    table = properties["TableName"]
    metadata_filtering = str(properties.get("MetadataFiltering", "false")).lower() == "true"

    common = {"cluster_arn": cluster_arn, "database": database}
    for sql in admin_statements(table.split(".")[0], database, metadata_filtering):
        _execute(sql, secret_arn=admin_secret, **common)

    _, secrets = _clients()
    import json
    password = json.loads(secrets.get_secret_value(SecretId=user_secret)["SecretString"])["password"]
    if not SAFE_PASSWORD.match(password):
        raise ValueError("bedrock_user password has an unexpected format")
    _execute(
        f"ALTER ROLE {BEDROCK_USER} WITH LOGIN PASSWORD '{password}'",
        secret_arn=admin_secret, log_sql=False, **common,
    )
    logger.info("Set the %s password from Secrets Manager", BEDROCK_USER)

    for sql in table_statements(table, properties["EmbeddingDimension"]):
        _execute(sql, secret_arn=user_secret, **common)


def handler(event, context):
    """Custom resource entry point (aws_cdk.custom_resources.Provider framework)."""
    request_type = event.get("RequestType")
    properties = event.get("ResourceProperties", {})
    physical_id = f"factor-kb-schema-{properties.get('TableName', '')}"
    if request_type in ("Create", "Update"):
        migrate(properties)
    # Delete leaves the schema in place: the cluster's own removal policy decides
    # what happens to the data.
    return {"PhysicalResourceId": physical_id}
