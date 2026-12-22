"""Infrastructure tests: the original S3 Vectors knowledge base, and no OpenSearch.

The Aurora knowledge base that sits beside it is covered in
tests/test_aurora_knowledge_base.py.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

cdk = pytest.importorskip("aws_cdk", reason="aws-cdk-lib not installed (pip install .[infra])")

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra"))

from aws_cdk import aws_bedrock as bedrock  # noqa: E402
from aws_cdk import aws_opensearchserverless as aoss  # noqa: E402
from aws_cdk.assertions import Match, Template  # noqa: E402

from stacks.guards import VectorStoreGuardError, enforce_allowed_vector_stores  # noqa: E402
from stacks.aurora_stack import AuroraStack  # noqa: E402
from stacks.knowledge_base_stack import KnowledgeBaseStack  # noqa: E402
from stacks.settings import KnowledgeBaseSettings  # noqa: E402
from stacks.storage_stack import StorageStack  # noqa: E402

ENV = cdk.Environment(account="123456789012", region="us-west-2")


@pytest.fixture(scope="module")
def synthesized():
    app = cdk.App()
    storage = StorageStack(app, "TestStorage", env=ENV)
    kb_settings = KnowledgeBaseSettings.from_context(app.node)
    aurora = AuroraStack(app, "TestAurora", env=ENV, settings=kb_settings)
    kb_stack = KnowledgeBaseStack(
        app, "TestKnowledgeBase", env=ENV, storage_stack=storage,
        aurora_stack=aurora, settings=kb_settings,
    )
    enforce_allowed_vector_stores(app)
    return kb_stack, Template.from_stack(kb_stack)


def _s3_vectors_resources(template, resource_type):
    """Resources of the original knowledge base (the Aurora ones have Aurora in their ID)."""
    return {
        k: v for k, v in template.find_resources(resource_type).items() if "Aurora" not in k
    }


def test_knowledge_base_storage_is_s3_vectors(synthesized):
    _, template = synthesized
    # The S3 Vectors knowledge base and the Aurora one, side by side.
    template.resource_count_is("AWS::Bedrock::KnowledgeBase", 2)
    assert len(_s3_vectors_resources(template, "AWS::Bedrock::KnowledgeBase")) == 1
    template.has_resource_properties(
        "AWS::Bedrock::KnowledgeBase",
        {
            "StorageConfiguration": {
                "Type": "S3_VECTORS",
                "S3VectorsConfiguration": {
                    "IndexArn": Match.any_value(),
                    "VectorBucketArn": Match.any_value(),
                },
            },
        },
    )


def test_no_opensearch_anywhere_in_template(synthesized):
    _, template = synthesized
    resource_types = {r["Type"] for r in template.to_json()["Resources"].values()}
    assert not [t for t in resource_types if "OpenSearch" in t]
    storage = template.find_resources("AWS::Bedrock::KnowledgeBase")
    for resource in storage.values():
        config = resource["Properties"]["StorageConfiguration"]
        assert not [k for k in config if "OpenSearch" in k or "Opensearch" in k]


def test_vector_index_matches_embedding_model(synthesized):
    _, template = synthesized
    template.has_resource_properties(
        "AWS::S3Vectors::Index",
        {
            "Dimension": 1024,
            "DistanceMetric": "cosine",
            "DataType": "float32",
            "MetadataConfiguration": {
                "NonFilterableMetadataKeys": Match.array_with(["AMAZON_BEDROCK_TEXT"]),
            },
        },
    )
    for resource in template.find_resources("AWS::Bedrock::KnowledgeBase").values():
        config = resource["Properties"]["KnowledgeBaseConfiguration"]
        assert config["Type"] == "VECTOR"
        vector = config["VectorKnowledgeBaseConfiguration"]
        assert "amazon.titan-embed-text-v2" in json.dumps(vector["EmbeddingModelArn"])
        assert (
            vector["EmbeddingModelConfiguration"]["BedrockEmbeddingModelConfiguration"]["Dimensions"]
            == 1024
        )


def test_data_source_is_corpus_prefix_with_default_parser(synthesized):
    _, template = synthesized
    template.has_resource_properties(
        "AWS::Bedrock::DataSource",
        {
            "DataSourceConfiguration": {
                "Type": "S3",
                "S3Configuration": {"InclusionPrefixes": ["corpus/"]},
            },
        },
    )
    originals = _s3_vectors_resources(template, "AWS::Bedrock::DataSource")
    assert len(originals) == 1
    for resource in originals.values():
        ingestion = resource["Properties"].get("VectorIngestionConfiguration", {})
        # The original data source is unchanged: default parser, fixed-size chunks.
        assert "ParsingConfiguration" not in ingestion
        assert ingestion["ChunkingConfiguration"]["ChunkingStrategy"] == "FIXED_SIZE"


def test_service_role_follows_documented_s3_policy(synthesized):
    _, template = synthesized
    statements = []
    for role in template.find_resources("AWS::IAM::Role").values():
        for policy in role["Properties"].get("Policies", []):
            statements.extend(policy["PolicyDocument"]["Statement"])
    by_sid = {s["Sid"]: s for s in statements}

    list_statement = by_sid["ListCorpusBucket"]
    assert list_statement["Action"] == "s3:ListBucket"
    assert "aws:ResourceAccount" in list_statement["Condition"]["StringEquals"]
    assert "StringLike" not in list_statement["Condition"]
    assert "corpus/*" in json.dumps(by_sid["ReadCorpus"]["Resource"])
    assert "s3vectors:QueryVectors" in by_sid["S3VectorsReadWrite"]["Action"]


def test_full_app_passes_guard_and_synthesizes():
    """The real app entry point runs the guard and synthesizes without raising."""
    import runpy

    runpy.run_path(str(Path(__file__).resolve().parents[2] / "infra" / "app.py"))


def _bad_knowledge_base_stack(app):
    stack = cdk.Stack(app, "Bad", env=ENV)
    bedrock.CfnKnowledgeBase(
        stack, "Kb",
        name="bad",
        role_arn="arn:aws:iam::123456789012:role/x",
        knowledge_base_configuration=bedrock.CfnKnowledgeBase.KnowledgeBaseConfigurationProperty(
            type="VECTOR",
            vector_knowledge_base_configuration=(
                bedrock.CfnKnowledgeBase.VectorKnowledgeBaseConfigurationProperty(
                    embedding_model_arn="arn:aws:bedrock:us-west-2::foundation-model/x",
                )
            ),
        ),
        storage_configuration=bedrock.CfnKnowledgeBase.StorageConfigurationProperty(
            type="OPENSEARCH_SERVERLESS",
        ),
    )
    return stack


def test_guard_rejects_opensearch_knowledge_base():
    app = cdk.App()
    _bad_knowledge_base_stack(app)
    with pytest.raises(VectorStoreGuardError, match="S3_VECTORS"):
        enforce_allowed_vector_stores(app)


def test_guard_rejects_opensearch_resources():
    app = cdk.App()
    stack = cdk.Stack(app, "Bad2", env=ENV)
    aoss.CfnCollection(stack, "Collection", name="nope", type="VECTORSEARCH")
    with pytest.raises(VectorStoreGuardError, match="not allowed"):
        enforce_allowed_vector_stores(app)
