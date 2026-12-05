"""Infrastructure tests: the Knowledge Base must use S3 Vectors, never OpenSearch."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

cdk = pytest.importorskip("aws_cdk", reason="aws-cdk-lib not installed (pip install .[infra])")

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra"))

from aws_cdk import aws_bedrock as bedrock  # noqa: E402
from aws_cdk import aws_opensearchserverless as aoss  # noqa: E402
from aws_cdk.assertions import Annotations, Match, Template  # noqa: E402

from stacks.guards import NoOpenSearchGuard  # noqa: E402
from stacks.knowledge_base_stack import KnowledgeBaseStack  # noqa: E402
from stacks.storage_stack import StorageStack  # noqa: E402

ENV = cdk.Environment(account="123456789012", region="us-west-2")


@pytest.fixture(scope="module")
def synthesized():
    app = cdk.App()
    storage = StorageStack(app, "TestStorage", env=ENV)
    kb_stack = KnowledgeBaseStack(app, "TestKnowledgeBase", env=ENV, storage_stack=storage)
    cdk.Aspects.of(app).add(NoOpenSearchGuard())
    return kb_stack, Template.from_stack(kb_stack)


def test_knowledge_base_storage_is_s3_vectors(synthesized):
    _, template = synthesized
    template.resource_count_is("AWS::Bedrock::KnowledgeBase", 1)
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
    for resource in template.find_resources("AWS::Bedrock::DataSource").values():
        ingestion = resource["Properties"].get("VectorIngestionConfiguration", {})
        # No ParsingConfiguration means the default parser: no Bedrock Data
        # Automation or foundation-model parsing charges.
        assert "ParsingConfiguration" not in ingestion


def test_guard_passes_for_s3_vectors(synthesized):
    kb_stack, _ = synthesized
    assert Annotations.from_stack(kb_stack).find_error("*", Match.any_value()) == []


def test_guard_rejects_opensearch_knowledge_base():
    app = cdk.App()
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
    cdk.Aspects.of(app).add(NoOpenSearchGuard())
    errors = Annotations.from_stack(stack).find_error("*", Match.string_like_regexp("S3_VECTORS"))
    assert errors


def test_guard_rejects_opensearch_resources():
    app = cdk.App()
    stack = cdk.Stack(app, "Bad2", env=ENV)
    aoss.CfnCollection(stack, "Collection", name="nope", type="VECTORSEARCH")
    cdk.Aspects.of(app).add(NoOpenSearchGuard())
    errors = Annotations.from_stack(stack).find_error("*", Match.string_like_regexp("not allowed"))
    assert errors
