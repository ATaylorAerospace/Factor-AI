"""Synth-time guards for the Factor CDK app."""

from constructs import IConstruct
import aws_cdk as cdk
from aws_cdk import aws_bedrock as bedrock

ALLOWED_VECTOR_STORE = "S3_VECTORS"
_BLOCKED_TYPE_PREFIXES = ("AWS::OpenSearchServerless::", "AWS::OpenSearchService::")


class VectorStoreGuardError(ValueError):
    """Raised when the app would provision a vector store other than S3 Vectors."""


def enforce_s3_vectors_only(scope: IConstruct) -> None:
    """Raise if anything under ``scope`` would provision OpenSearch.

    Bedrock Knowledge Bases have no vector-store default in CloudFormation, but
    the console quick-create flow picks OpenSearch Serverless, which bills by
    the hour even when idle. Call this on the app before ``app.synth()``: any
    Knowledge Base with a storage type other than S3 Vectors, and any OpenSearch
    resource at all, raises here, so no template is ever written and nothing
    can be deployed. It is a plain exception rather than a CDK annotation
    because annotations only stop the ``cdk`` CLI, not a direct synth.
    """
    problems = []

    for node in scope.node.find_all():
        if not isinstance(node, cdk.CfnResource):
            continue

        if node.cfn_resource_type.startswith(_BLOCKED_TYPE_PREFIXES):
            problems.append(
                f"{node.node.path}: {node.cfn_resource_type} is not allowed; "
                f"the only permitted vector store is {ALLOWED_VECTOR_STORE}."
            )

        if isinstance(node, bedrock.CfnKnowledgeBase):
            storage = cdk.Stack.of(node).resolve(node.storage_configuration) or {}
            storage_type = storage.get("type")
            if storage_type != ALLOWED_VECTOR_STORE:
                problems.append(
                    f"{node.node.path}: Knowledge Base storage type is {storage_type!r}; "
                    f"it must be {ALLOWED_VECTOR_STORE}."
                )

    if problems:
        raise VectorStoreGuardError("\n".join(problems))
