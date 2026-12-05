"""Synth-time guards for the Factor CDK app."""

import jsii
from constructs import IConstruct
import aws_cdk as cdk
from aws_cdk import aws_bedrock as bedrock

ALLOWED_VECTOR_STORE = "S3_VECTORS"
_BLOCKED_TYPE_PREFIXES = ("AWS::OpenSearchServerless::", "AWS::OpenSearchService::")


@jsii.implements(cdk.IAspect)
class NoOpenSearchGuard:
    """Fail synthesis if anything in the app would provision OpenSearch.

    Bedrock Knowledge Bases have no vector-store default in CloudFormation, but
    the console quick-create flow picks OpenSearch Serverless, which bills by
    the hour even when idle. This aspect makes S3 Vectors the only vector store
    this app can deploy: any Knowledge Base with another storage type, and any
    OpenSearch resource at all, is a synth error rather than a surprise bill.
    """

    def visit(self, node: IConstruct) -> None:
        if not isinstance(node, cdk.CfnResource):
            return

        if node.cfn_resource_type.startswith(_BLOCKED_TYPE_PREFIXES):
            cdk.Annotations.of(node).add_error(
                f"{node.cfn_resource_type} is not allowed in this app; "
                f"the only permitted vector store is {ALLOWED_VECTOR_STORE}."
            )

        if isinstance(node, bedrock.CfnKnowledgeBase):
            storage = cdk.Stack.of(node).resolve(node.storage_configuration) or {}
            storage_type = storage.get("type")
            if storage_type != ALLOWED_VECTOR_STORE:
                cdk.Annotations.of(node).add_error(
                    f"Knowledge Base storage type is {storage_type!r}; "
                    f"it must be {ALLOWED_VECTOR_STORE}."
                )
