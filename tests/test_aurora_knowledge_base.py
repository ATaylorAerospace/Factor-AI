"""Tests for the Aurora knowledge base: infrastructure, schema setup, retries, retrieval."""

from __future__ import annotations

import importlib.util
import json
import logging
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError

from factor.aws.knowledge_base import BedrockKnowledgeBase, parse_result
from factor.aws.retry import call_with_retry, is_retryable
from factor.config import settings
from factor.evaluation.hallucination_monitor import HallucinationMonitor, MonitorConfig

REPO_ROOT = Path(__file__).resolve().parents[1]
PARENT_TEXT = "Section 9. Limitation of liability. " * 150  # far longer than a 300-token child


def _client_error(code: str, message: str = "") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, "Retrieve")


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- #
# Retry with backoff and jitter
# --------------------------------------------------------------------------- #

class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def _retry(operation, budget=75.0):
    clock = FakeClock()
    result = call_with_retry(
        operation, budget_seconds=budget, sleep=clock.sleep, clock=clock,
        jitter=lambda low, high: high,
    )
    return result, clock


def test_retry_waits_out_a_resuming_database():
    calls = iter([
        _client_error("DatabaseResumingException"),
        _client_error("ValidationException", "The Aurora cluster is resuming after auto-pause"),
        _client_error("ThrottlingException"),
        "ok",
    ])

    def operation():
        value = next(calls)
        if isinstance(value, Exception):
            raise value
        return value

    result, clock = _retry(operation)
    assert result == "ok"
    assert clock.sleeps == [1.0, 2.0, 4.0]  # exponential


def test_retry_delays_are_jittered_and_capped():
    seen = []

    def jitter(low, high):
        seen.append((low, high))
        return low

    clock = FakeClock()
    with pytest.raises(ClientError):
        call_with_retry(
            lambda: (_ for _ in ()).throw(_client_error("ServiceUnavailableException")),
            budget_seconds=75, sleep=clock.sleep, clock=clock, jitter=jitter,
        )
    assert seen[:5] == [(0.5, 1.0), (1.0, 2.0), (2.0, 4.0), (4.0, 8.0), (7.5, 15.0)]
    assert all(high <= 15.0 for _, high in seen)


def test_retry_gives_up_only_after_the_budget_and_allows_sixty_seconds():
    def always_resuming():
        raise _client_error("DatabaseResumingException")

    clock = FakeClock()
    with pytest.raises(ClientError):
        call_with_retry(always_resuming, budget_seconds=settings.bedrock_kb_retry_budget_seconds,
                        sleep=clock.sleep, clock=clock, jitter=lambda low, high: high)
    assert 60 <= sum(clock.sleeps) <= settings.bedrock_kb_retry_budget_seconds


def test_retry_does_not_retry_caller_errors():
    operation = MagicMock(side_effect=_client_error("AccessDeniedException", "not allowed"))
    with pytest.raises(ClientError):
        _retry(operation)
    assert operation.call_count == 1
    assert not is_retryable(ValueError("bad input"))
    assert not is_retryable(_client_error("ValidationException", "numberOfResults too large"))
    assert is_retryable(ReadTimeoutError(endpoint_url="https://example"))


# --------------------------------------------------------------------------- #
# Knowledge base client
# --------------------------------------------------------------------------- #

def _kb(**kwargs) -> BedrockKnowledgeBase:
    kb = BedrockKnowledgeBase(
        knowledge_base_id="KBAURORA", data_source_id="DSAURORA", region_name="us-west-2",
        retry_budget_seconds=kwargs.get("retry_budget_seconds", 75),
    )
    kb._runtime_client = MagicMock()
    kb._agent_client = MagicMock()
    return kb


@pytest.fixture
def no_sleep(monkeypatch):
    import factor.aws.retry as retry

    monkeypatch.setattr(retry.time, "sleep", lambda seconds: None)


def test_retrieve_succeeds_on_the_first_query_after_a_pause(no_sleep):
    kb = _kb()
    kb._runtime_client.retrieve.side_effect = [
        _client_error("DatabaseResumingException"),
        _client_error("InternalServerException"),
        {"retrievalResults": [{"content": {"text": "cap"}, "score": 0.7}]},
    ]
    hits = kb.retrieve("liability cap")
    assert [h["content"] for h in hits] == ["cap"]
    assert kb._runtime_client.retrieve.call_count == 3


def test_retrieve_requests_the_configured_number_and_accepts_fewer(monkeypatch):
    """Hierarchical chunking merges children that share a parent, so fewer come back."""
    monkeypatch.setattr(settings, "bedrock_kb_number_of_results", 15)
    kb = _kb()
    kb._runtime_client.retrieve.return_value = {"retrievalResults": [
        {"content": {"text": PARENT_TEXT}, "score": 0.9,
         "location": {"s3Location": {"uri": "s3://docs/corpus/deal_001/msa.pdf"}}},
        {"content": {"text": PARENT_TEXT}, "score": 0.8,
         "location": {"s3Location": {"uri": "s3://docs/corpus/deal_001/nda.pdf"}}},
    ]}

    hits = kb.retrieve("liability cap")

    config = kb._runtime_client.retrieve.call_args.kwargs["retrievalConfiguration"]
    assert config["vectorSearchConfiguration"] == {"numberOfResults": 15}
    assert len(hits) == 2  # 15 requested, 2 parents returned: not an error
    assert all(len(hit["content"]) == len(PARENT_TEXT) for hit in hits)  # parent text is kept whole


def test_search_type_is_unset_by_default_and_configurable(monkeypatch):
    kb = _kb()
    kb._runtime_client.retrieve.return_value = {"retrievalResults": []}

    kb.retrieve("q")
    search = kb._runtime_client.retrieve.call_args.kwargs["retrievalConfiguration"]
    assert "overrideSearchType" not in search["vectorSearchConfiguration"]

    monkeypatch.setattr(settings, "bedrock_kb_search_type", "HYBRID")
    kb.retrieve("q")
    search = kb._runtime_client.retrieve.call_args.kwargs["retrievalConfiguration"]
    assert search["vectorSearchConfiguration"]["overrideSearchType"] == "HYBRID"

    kb.retrieve("q", search_type="SEMANTIC")
    search = kb._runtime_client.retrieve.call_args.kwargs["retrievalConfiguration"]
    assert search["vectorSearchConfiguration"]["overrideSearchType"] == "SEMANTIC"


def test_image_results_keep_their_image_reference():
    hit = parse_result({
        "content": {"type": "IMAGE", "text": "Post-closing structure chart: HoldCo owns OpCo."},
        "score": 0.6,
        "location": {"s3Location": {"uri": "s3://docs/corpus/deal_001/merger.pdf"}},
        "metadata": {
            "x-amz-bedrock-kb-source-uri": "s3://docs/corpus/deal_001/merger.pdf",
            "x-amz-bedrock-kb-image-uri": "s3://multimodal/kb/abc/figure-1.png",
            "x-amz-bedrock-kb-document-page-number": 4,
        },
    })
    assert hit["content_type"] == "IMAGE"
    assert hit["source_uri"] == "s3://docs/corpus/deal_001/merger.pdf"
    assert hit["image_uris"] == ["s3://multimodal/kb/abc/figure-1.png"]


def test_start_ingestion_retries_while_the_database_resumes(no_sleep):
    kb = _kb()
    kb._agent_client.start_ingestion_job.side_effect = [
        _client_error("ServiceUnavailableException"),
        {"ingestionJob": {"ingestionJobId": "JOB1", "status": "STARTING"}},
    ]
    assert kb.start_ingestion() == {"job_id": "JOB1", "status": "STARTING"}
    assert kb._agent_client.start_ingestion_job.call_count == 2


def test_client_holds_no_connection_open():
    """Health checks or pools would keep Aurora awake and defeat auto-pause."""
    text = (REPO_ROOT / "src" / "factor" / "aws" / "knowledge_base.py").read_text().lower()
    for word in ("psycopg", "sqlalchemy", "pool(", "keepalive", "health_check"):
        assert word not in text


# --------------------------------------------------------------------------- #
# Gateway Lambda tool
# --------------------------------------------------------------------------- #

@pytest.fixture
def corpus_handler(monkeypatch):
    monkeypatch.setenv("CORPUS_BUCKET", "bucket")
    monkeypatch.setenv("KNOWLEDGE_BASE_ID", "KBAURORA")
    monkeypatch.setenv("KB_NUMBER_OF_RESULTS", "15")
    monkeypatch.setenv("KB_SEARCH_TYPE", "HYBRID")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    module = _load(REPO_ROOT / "infra" / "lambda" / "corpus_tools" / "handler.py", "corpus_tools_kb")
    module._kb = MagicMock()
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    return module


def test_lambda_search_retries_and_reports_fewer_results(corpus_handler):
    corpus_handler._kb.retrieve.side_effect = [
        _client_error("DatabaseResumingException"),
        {"retrievalResults": [
            {"content": {"text": PARENT_TEXT}, "score": 0.9,
             "location": {"s3Location": {"uri": "s3://docs/corpus/deal_001/msa.pdf"}},
             "metadata": {"image": "s3://multimodal/kb/figure.png"}},
        ]},
    ]
    result = corpus_handler.search_contract_corpus({"query": "liability cap"})

    assert result["requested"] == 15 and result["count"] == 1
    assert result["passages"][0]["image_uris"] == ["s3://multimodal/kb/figure.png"]
    search = corpus_handler._kb.retrieve.call_args.kwargs["retrievalConfiguration"]
    assert search["vectorSearchConfiguration"] == {
        "numberOfResults": 15, "overrideSearchType": "HYBRID",
    }


def test_lambda_does_not_retry_access_errors(corpus_handler):
    corpus_handler._kb.retrieve.side_effect = _client_error("AccessDeniedException")
    with pytest.raises(ClientError):
        corpus_handler.search_contract_corpus({"query": "q"})
    assert corpus_handler._kb.retrieve.call_count == 1


# --------------------------------------------------------------------------- #
# Evaluation warm-up
# --------------------------------------------------------------------------- #

def _monitor(warmup_budget_seconds, retrieval):
    config = MonitorConfig(
        bucket="bucket", knowledge_base_id="KBAURORA", role_arn="arn:aws:iam::123456789012:role/r",
        generator_model="gen", evaluator_model="judge",
        warmup_budget_seconds=warmup_budget_seconds,
    )
    bedrock = MagicMock()
    bedrock.list_evaluation_jobs.return_value = {"jobSummaries": []}
    bedrock.create_evaluation_job.return_value = {"jobArn": "arn:job"}
    monitor = HallucinationMonitor(
        config, bedrock_client=bedrock, retrieval_client=retrieval, sleep=lambda seconds: None,
    )
    return monitor, bedrock


def test_evaluation_wakes_the_knowledge_base_before_starting_a_job():
    retrieval = MagicMock()
    retrieval.retrieve.side_effect = [_client_error("DatabaseResumingException"), {}]
    order = []
    retrieval.retrieve.side_effect = lambda **kw: order.append("retrieve") or (
        (_ for _ in ()).throw(_client_error("DatabaseResumingException"))
        if order.count("retrieve") == 1 else {}
    )
    monitor, bedrock = _monitor(75, retrieval)
    bedrock.create_evaluation_job.side_effect = lambda **kw: order.append("job") or {"jobArn": "a"}

    assert monitor.start_evaluation()["started"] is True
    assert order == ["retrieve", "retrieve", "job"]


def test_evaluation_skips_the_warm_up_when_not_configured():
    retrieval = MagicMock()
    monitor, _ = _monitor(0, retrieval)
    monitor.start_evaluation()
    retrieval.retrieve.assert_not_called()


# --------------------------------------------------------------------------- #
# Database setup
# --------------------------------------------------------------------------- #

@pytest.fixture
def schema(monkeypatch):
    monkeypatch.setenv("CLUSTER_ARN", "arn:aws:rds:us-west-2:123456789012:cluster:test")
    monkeypatch.setenv("ADMIN_SECRET_ARN", "arn:admin")
    monkeypatch.setenv("BEDROCK_USER_SECRET_ARN", "arn:bedrock-user")
    module = _load(REPO_ROOT / "infra" / "lambda" / "kb_schema" / "handler.py", "kb_schema_handler")

    class Resuming(Exception):
        pass

    rds_data = MagicMock()
    rds_data.exceptions.DatabaseResumingException = Resuming
    secrets = MagicMock()
    secrets.get_secret_value.return_value = {
        "SecretString": json.dumps({"username": "bedrock_user", "password": "Abc123" * 5}),
    }
    module._rds_data, module._secrets = rds_data, secrets
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    module.Resuming = Resuming
    return module


PROPERTIES = {
    "DatabaseName": "factor_kb", "TableName": "bedrock_integration.bedrock_kb",
    "EmbeddingDimension": "1024", "MetadataFiltering": "false",
}


def test_schema_statements_are_idempotent_and_match_the_embedding_size(schema):
    statements = schema.admin_statements("bedrock_integration", "factor_kb", False)
    statements += schema.table_statements("bedrock_integration.bedrock_kb", 1024)
    joined = "\n".join(statements)

    assert "CREATE EXTENSION IF NOT EXISTS vector" in joined
    assert "CREATE SCHEMA IF NOT EXISTS bedrock_integration" in joined
    assert "IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'bedrock_user')" in joined
    assert "embedding vector(1024)" in joined
    assert "USING hnsw (embedding vector_cosine_ops) WITH (ef_construction = 256)" in joined
    assert "USING gin (to_tsvector('simple', chunks))" in joined
    assert "USING gin (custom_metadata)" in joined
    for statement in statements:
        if statement.startswith("CREATE"):
            assert "IF NOT EXISTS" in statement
    assert "hnsw.iterative_scan" not in joined
    filtered = "\n".join(schema.admin_statements("bedrock_integration", "factor_kb", True))
    assert "ALTER DATABASE factor_kb SET hnsw.iterative_scan = 'relaxed_order'" in filtered


def test_schema_rejects_unsafe_identifiers(schema):
    with pytest.raises(ValueError):
        schema.table_statements("bedrock_integration.kb; DROP TABLE x", 1024)
    with pytest.raises(ValueError):
        schema.admin_statements("public", "factor_kb; DROP DATABASE x", True)


def test_migration_runs_as_the_right_users_and_never_logs_the_password(schema, caplog):
    caplog.set_level(logging.INFO)
    result = schema.handler({"RequestType": "Create", "ResourceProperties": PROPERTIES}, None)

    calls = [c.kwargs for c in schema._rds_data.execute_statement.call_args_list]
    by_secret = {"arn:admin": [], "arn:bedrock-user": []}
    for call in calls:
        assert call["database"] == "factor_kb"
        by_secret[call["secretArn"]].append(call["sql"])
    assert any(sql.startswith("CREATE EXTENSION") for sql in by_secret["arn:admin"])
    assert any(sql.startswith("ALTER ROLE bedrock_user") for sql in by_secret["arn:admin"])
    # The table and indexes are created by bedrock_user, so it owns them.
    assert len(by_secret["arn:bedrock-user"]) == 4
    assert all(sql.startswith("CREATE") for sql in by_secret["arn:bedrock-user"])

    password = "Abc123" * 5
    assert password not in caplog.text
    assert password not in json.dumps(result)


def test_migration_waits_for_a_resuming_cluster_and_leaves_data_on_delete(schema):
    schema._rds_data.execute_statement.side_effect = [schema.Resuming("resuming")] + [{}] * 20
    schema.handler({"RequestType": "Update", "ResourceProperties": PROPERTIES}, None)
    first, second = schema._rds_data.execute_statement.call_args_list[:2]
    assert first.kwargs["sql"] == second.kwargs["sql"]

    schema._rds_data.execute_statement.reset_mock(side_effect=True)
    schema.handler({"RequestType": "Delete", "ResourceProperties": PROPERTIES}, None)
    schema._rds_data.execute_statement.assert_not_called()


def test_migration_refuses_a_password_it_cannot_embed_safely(schema):
    schema._secrets.get_secret_value.return_value = {
        "SecretString": json.dumps({"password": "it's'; DROP ROLE bedrock_user; --"}),
    }
    with pytest.raises(ValueError):
        schema.handler({"RequestType": "Create", "ResourceProperties": PROPERTIES}, None)


# --------------------------------------------------------------------------- #
# Infrastructure
# --------------------------------------------------------------------------- #

cdk = pytest.importorskip("aws_cdk", reason="aws-cdk-lib not installed (pip install .[infra])")
sys.path.insert(0, str(REPO_ROOT / "infra"))

from aws_cdk.assertions import Match, Template  # noqa: E402

from stacks.agentcore_stack import AgentCoreStack  # noqa: E402
from stacks.aurora_stack import AuroraStack  # noqa: E402
from stacks.evaluation_stack import EvaluationStack  # noqa: E402
from stacks.guards import VectorStoreGuardError, enforce_allowed_vector_stores  # noqa: E402
from stacks.knowledge_base_stack import KnowledgeBaseStack  # noqa: E402
from stacks.settings import KnowledgeBaseSettings, load_cdk_context  # noqa: E402
from stacks.storage_stack import StorageStack  # noqa: E402

ENV = cdk.Environment(account="123456789012", region="us-west-2")


def _synth(**context):
    app = cdk.App(context=context)
    settings_ = KnowledgeBaseSettings.from_context(app.node)
    storage = StorageStack(app, "S", env=ENV)
    aurora = AuroraStack(app, "A", env=ENV, settings=settings_)
    kb = KnowledgeBaseStack(
        app, "K", env=ENV, storage_stack=storage, aurora_stack=aurora, settings=settings_,
    )
    agentcore = AgentCoreStack(app, "AC", env=ENV, storage_stack=storage, knowledge_base_stack=kb)
    evaluation = EvaluationStack(
        app, "E", env=ENV, storage_stack=storage, knowledge_base_stack=kb,
    )
    enforce_allowed_vector_stores(app)
    return {
        "aurora": Template.from_stack(aurora), "kb": Template.from_stack(kb),
        "agentcore": Template.from_stack(agentcore), "evaluation": Template.from_stack(evaluation),
        "kb_stack": kb,
    }


@pytest.fixture(scope="module")
def stacks():
    return _synth()


def _only(template, resource_type, contains=""):
    found = {
        k: v for k, v in template.find_resources(resource_type).items() if contains in k
    }
    assert len(found) == 1, f"expected one {resource_type} matching {contains!r}, got {list(found)}"
    return next(iter(found.values()))["Properties"]


def _kb_role_statements(template):
    role = _only(template, "AWS::IAM::Role")
    return {s["Sid"]: s for s in role["Policies"][0]["PolicyDocument"]["Statement"]}


def test_settings_come_from_cdk_json_and_match_the_instruction():
    context = load_cdk_context()
    assert (context["kb_parent_chunk_tokens"], context["kb_child_chunk_tokens"],
            context["kb_chunk_overlap_tokens"]) == (1500, 300, 60)
    assert (context["kb_embedding_model_id"], context["kb_embedding_dimension"],
            context["kb_embedding_data_type"]) == ("amazon.titan-embed-text-v2:0", 1024, "FLOAT32")
    assert (context["aurora_min_capacity_acu"], context["aurora_max_capacity_acu"],
            context["aurora_auto_pause_seconds"]) == (0, 4, 300)
    assert context["active_knowledge_base"] == "s3vectors"  # the old one until switched


def test_settings_are_not_hardcoded_in_the_stacks():
    """Changing a value in configuration must change the synthesized template."""
    stacks = _synth(kb_parent_chunk_tokens=2000, kb_child_chunk_tokens=400,
                    kb_chunk_overlap_tokens=80, aurora_max_capacity_acu=8,
                    aurora_auto_pause_seconds=600)
    chunking = _only(stacks["kb"], "AWS::Bedrock::DataSource", "Aurora")[
        "VectorIngestionConfiguration"]["ChunkingConfiguration"]["HierarchicalChunkingConfiguration"]
    assert chunking == {
        "LevelConfigurations": [{"MaxTokens": 2000}, {"MaxTokens": 400}], "OverlapTokens": 80,
    }
    scaling = _only(stacks["aurora"], "AWS::RDS::DBCluster")["ServerlessV2ScalingConfiguration"]
    assert scaling == {"MinCapacity": 0, "MaxCapacity": 8, "SecondsUntilAutoPause": 600}


@pytest.mark.parametrize("context", [
    {"active_knowledge_base": "opensearch"},
    {"kb_child_chunk_tokens": 1500},
    {"kb_chunk_overlap_tokens": 300},
    {"kb_retry_budget_seconds": 30},
    {"kb_tool_timeout_seconds": 60},
    {"aurora_table_name": "bedrock_kb"},
    {"kb_parsing_strategy": "DEFAULT"},
])
def test_invalid_settings_are_rejected(context):
    with pytest.raises(Exception, match="Invalid knowledge base settings"):
        KnowledgeBaseSettings.from_context(cdk.App(context=context).node)


def test_aurora_cluster_matches_the_required_configuration(stacks):
    cluster = _only(stacks["aurora"], "AWS::RDS::DBCluster")
    assert cluster["Engine"] == "aurora-postgresql"
    major, minor = (int(part) for part in cluster["EngineVersion"].split(".")[:2])
    assert major == 16 and minor >= 3  # 0 ACU minimum needs 16.3 or later
    assert cluster["ServerlessV2ScalingConfiguration"] == {
        "MinCapacity": 0, "MaxCapacity": 4, "SecondsUntilAutoPause": 300,
    }
    assert cluster["EnableHttpEndpoint"] is True  # RDS Data API
    assert cluster["StorageEncrypted"] is True
    assert cluster["DatabaseName"] == "factor_kb"
    assert "resolve:secretsmanager" in json.dumps(cluster["MasterUserPassword"])

    instance = _only(stacks["aurora"], "AWS::RDS::DBInstance")
    assert instance["DBInstanceClass"] == "db.serverless"
    assert instance["PubliclyAccessible"] is False
    stacks["aurora"].resource_count_is("AWS::RDS::DBInstance", 1)


def test_aurora_is_private_with_no_nat_and_no_inbound_rules(stacks):
    template = stacks["aurora"]
    template.resource_count_is("AWS::EC2::NatGateway", 0)
    template.resource_count_is("AWS::EC2::InternetGateway", 0)
    for subnet in template.find_resources("AWS::EC2::Subnet").values():
        assert subnet["Properties"]["MapPublicIpOnLaunch"] is False
    group = _only(template, "AWS::EC2::SecurityGroup")
    assert "SecurityGroupIngress" not in group
    template.resource_count_is("AWS::EC2::SecurityGroupIngress", 0)


def test_deletion_protection_is_a_setting(stacks):
    assert _only(stacks["aurora"], "AWS::RDS::DBCluster")["DeletionProtection"] is False
    protected = _synth(aurora_deletion_protection=True)
    assert _only(protected["aurora"], "AWS::RDS::DBCluster")["DeletionProtection"] is True


def test_bedrock_user_secret_is_generated_not_written_down(stacks):
    secrets = stacks["aurora"].find_resources("AWS::SecretsManager::Secret")
    assert len(secrets) == 2  # admin and bedrock_user
    generated = [s["Properties"]["GenerateSecretString"] for s in secrets.values()]
    users = sorted(json.loads(g["SecretStringTemplate"])["username"] for g in generated)
    assert users == ["bedrock_user", "factor_admin"]
    assert all(g["GenerateStringKey"] == "password" for g in generated)
    assert "password\\\":" not in json.dumps(stacks["aurora"].to_json()).replace(
        "GenerateStringKey", "")


def test_schema_migration_runs_after_the_cluster_with_scoped_access(stacks):
    template = stacks["aurora"]
    resource = next(iter(template.find_resources("AWS::CloudFormation::CustomResource").values()))
    assert resource["Properties"]["TableName"] == "bedrock_integration.bedrock_kb"
    assert resource["Properties"]["EmbeddingDimension"] == "1024"
    assert any("Cluster" in dependency for dependency in resource["DependsOn"])

    statements = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        statements.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    data_api = next(s for s in statements if s.get("Sid") == "RunSchemaStatements")
    assert data_api["Action"] == "rds-data:ExecuteStatement"
    assert data_api["Resource"] != "*"


def test_aurora_knowledge_base_storage_and_multimodal_bucket(stacks):
    template = stacks["kb"]
    kb = _only(template, "AWS::Bedrock::KnowledgeBase", "Aurora")
    storage = kb["StorageConfiguration"]
    assert storage["Type"] == "RDS"
    rds = storage["RdsConfiguration"]
    assert rds["DatabaseName"] == "factor_kb"
    assert rds["TableName"] == "bedrock_integration.bedrock_kb"
    assert rds["FieldMapping"] == {
        "PrimaryKeyField": "id", "VectorField": "embedding", "TextField": "chunks",
        "MetadataField": "metadata", "CustomMetadataField": "custom_metadata",
    }
    vector = kb["KnowledgeBaseConfiguration"]["VectorKnowledgeBaseConfiguration"]
    assert vector["EmbeddingModelConfiguration"]["BedrockEmbeddingModelConfiguration"] == {
        "Dimensions": 1024, "EmbeddingDataType": "FLOAT32",
    }
    locations = vector["SupplementalDataStorageConfiguration"]["SupplementalDataStorageLocations"]
    assert locations[0]["SupplementalDataStorageLocationType"] == "S3"
    assert "MultimodalBucket" in json.dumps(locations[0]["S3Location"]["URI"])

    # A separate bucket from the source documents, private and encrypted.
    bucket = _only(template, "AWS::S3::Bucket")
    assert bucket["PublicAccessBlockConfiguration"]["BlockPublicAcls"] is True
    assert "BucketEncryption" in bucket


def test_aurora_data_source_uses_hierarchical_chunks_and_a_multimodal_parser(stacks):
    ingestion = _only(stacks["kb"], "AWS::Bedrock::DataSource", "Aurora")[
        "VectorIngestionConfiguration"]
    assert ingestion["ChunkingConfiguration"] == {
        "ChunkingStrategy": "HIERARCHICAL",
        "HierarchicalChunkingConfiguration": {
            "LevelConfigurations": [{"MaxTokens": 1500}, {"MaxTokens": 300}],
            "OverlapTokens": 60,
        },
    }
    parsing = ingestion["ParsingConfiguration"]  # never omitted: the default parser skips images
    assert parsing["ParsingStrategy"] == "BEDROCK_FOUNDATION_MODEL"
    model = parsing["BedrockFoundationModelConfiguration"]
    assert model["ParsingModality"] == "MULTIMODAL"
    assert "inference-profile/us.anthropic.claude-sonnet-5-5" in json.dumps(model["ModelArn"])


def test_data_automation_parser_can_be_selected_by_setting():
    stacks = _synth(kb_parsing_strategy="BEDROCK_DATA_AUTOMATION")
    parsing = _only(stacks["kb"], "AWS::Bedrock::DataSource", "Aurora")[
        "VectorIngestionConfiguration"]["ParsingConfiguration"]
    assert parsing == {
        "ParsingStrategy": "BEDROCK_DATA_AUTOMATION",
        "BedrockDataAutomationConfiguration": {"ParsingModality": "MULTIMODAL"},
    }
    by_sid = _kb_role_statements(stacks["kb"])
    assert "bedrock:InvokeDataAutomationAsync" in by_sid["DataAutomationParser"]["Action"]
    assert "InvokeParsingModel" not in by_sid


def test_service_role_has_each_permission_scoped_to_its_resource(stacks):
    by_sid = _kb_role_statements(stacks["kb"])
    assert by_sid["AuroraDescribeCluster"]["Action"] == "rds:DescribeDBClusters"
    assert by_sid["AuroraDataApi"]["Action"] == [
        "rds-data:ExecuteStatement", "rds-data:BatchExecuteStatement",
    ]
    assert by_sid["BedrockUserSecret"]["Action"] == "secretsmanager:GetSecretValue"
    assert by_sid["ListMultimodalBucket"]["Action"] == "s3:ListBucket"
    assert by_sid["ReadWriteMultimodalObjects"]["Action"] == [
        "s3:GetObject", "s3:PutObject", "s3:DeleteObject",
    ]
    assert by_sid["InvokeParsingModel"]["Action"] == "bedrock:InvokeModel"
    assert "claude-sonnet-5-5" in json.dumps(by_sid["InvokeParsingModel"]["Resource"])
    for sid, statement in by_sid.items():
        assert statement["Resource"] != "*", f"{sid} is not scoped"
    # The old vector store's permissions stay until the switch-over is accepted.
    assert "S3VectorsReadWrite" in by_sid


def test_s3_vectors_stays_the_default_and_switching_is_one_setting(stacks):
    assert stacks["kb_stack"].knowledge_base is stacks["kb_stack"].s3_vectors_knowledge_base

    def retrieve_target(result):
        function = _only(result["agentcore"], "AWS::Lambda::Function", "CorpusTools")
        return json.dumps(function["Environment"]["Variables"]["KNOWLEDGE_BASE_ID"])

    switched = _synth(active_knowledge_base="aurora")
    assert switched["kb_stack"].knowledge_base is switched["kb_stack"].aurora_knowledge_base
    assert "Aurora" not in retrieve_target(stacks)
    assert "AuroraContractsKnowledgeBase" in retrieve_target(switched)
    monitor = _only(switched["evaluation"], "AWS::Lambda::Function", "HallucinationMonitor")
    assert "AuroraContractsKnowledgeBase" in json.dumps(
        monitor["Environment"]["Variables"]["EVAL_KNOWLEDGE_BASE_ID"])


def test_both_knowledge_bases_are_exported_so_switching_cannot_break_a_deploy(stacks):
    for result in (stacks, _synth(active_knowledge_base="aurora")):
        exported = [
            json.dumps(output["Value"])
            for output in result["kb"].to_json()["Outputs"].values() if "Export" in output
        ]
        for attribute in ("KnowledgeBaseId", "KnowledgeBaseArn"):
            for logical_id in ('"ContractsKnowledgeBase"', '"AuroraContractsKnowledgeBase"'):
                assert any(
                    logical_id in value and f'"{attribute}"' in value for value in exported
                ), f"{logical_id} {attribute} is not exported"


def test_tool_lambda_can_wait_for_a_paused_database(stacks):
    function = _only(stacks["agentcore"], "AWS::Lambda::Function", "CorpusTools")
    variables = function["Environment"]["Variables"]
    assert function["Timeout"] == 90
    assert function["Timeout"] > int(variables["KB_RETRY_BUDGET_SECONDS"]) >= 60
    assert variables["KB_NUMBER_OF_RESULTS"] == "15"
    assert variables["KB_SEARCH_TYPE"] == ""  # hybrid search is opt-in

    monitor = _only(stacks["evaluation"], "AWS::Lambda::Function", "HallucinationMonitor")
    assert monitor["Environment"]["Variables"]["EVAL_RETRIEVAL_RESULTS"] == "15"
    assert monitor["Timeout"] > int(monitor["Environment"]["Variables"]["EVAL_WARMUP_BUDGET_SECONDS"])


def test_guard_allows_aurora_and_s3_vectors_but_not_opensearch(stacks):
    from aws_cdk import aws_bedrock as bedrock

    app = cdk.App()
    stack = cdk.Stack(app, "Bad", env=ENV)
    bedrock.CfnKnowledgeBase(
        stack, "Kb", name="bad", role_arn="arn:aws:iam::123456789012:role/x",
        knowledge_base_configuration={"type": "VECTOR", "vectorKnowledgeBaseConfiguration": {
            "embeddingModelArn": "arn:aws:bedrock:us-west-2::foundation-model/x"}},
        storage_configuration={"type": "OPENSEARCH_SERVERLESS"},
    )
    with pytest.raises(VectorStoreGuardError, match="S3_VECTORS, RDS"):
        enforce_allowed_vector_stores(app)
    assert Match  # the fixture above already ran the guard on the real app without raising
