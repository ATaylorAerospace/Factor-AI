#!/usr/bin/env python3
"""CDK application entry point for Factor infrastructure."""

import aws_cdk as cdk

from stacks.storage_stack import StorageStack
from stacks.auth_stack import AuthStack
from stacks.agentcore_stack import AgentCoreStack
from stacks.observability_stack import ObservabilityStack
from stacks.knowledge_base_stack import KnowledgeBaseStack
from stacks.evaluation_stack import EvaluationStack
from stacks.guards import enforce_s3_vectors_only

app = cdk.App()

env = cdk.Environment(region="us-west-2")

storage = StorageStack(app, "FactorStorage", env=env)
auth = AuthStack(app, "FactorAuth", env=env)
knowledge_base = KnowledgeBaseStack(
    app, "FactorKnowledgeBase",
    env=env,
    storage_stack=storage,
)
agentcore = AgentCoreStack(
    app, "FactorAgentCore",
    env=env,
    storage_stack=storage,
    auth_stack=auth,
    knowledge_base_stack=knowledge_base,
)
observability = ObservabilityStack(
    app, "FactorObservability",
    env=env,
    agentcore_stack=agentcore,
)

# Scheduled hallucination monitoring: EventBridge starts a Bedrock evaluation
# job against the Knowledge Base every day; detections are logged and reviewers alerted.
evaluation = EvaluationStack(
    app, "FactorEvaluation",
    env=env,
    storage_stack=storage,
    knowledge_base_stack=knowledge_base,
    # Reviewers to notify: cdk deploy -c alert_emails=a@example.com,b@example.com
    alert_emails=[
        e.strip() for e in (app.node.try_get_context("alert_emails") or "").split(",") if e.strip()
    ],
)

# The only vector store this app may deploy is S3 Vectors. This raises, before
# any template is written, on an OpenSearch resource or a Knowledge Base with
# another storage type.
enforce_s3_vectors_only(app)

app.synth()
