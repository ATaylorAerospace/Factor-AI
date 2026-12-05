#!/usr/bin/env python3
"""CDK application entry point for Factor infrastructure."""

import aws_cdk as cdk

from stacks.storage_stack import StorageStack
from stacks.auth_stack import AuthStack
from stacks.agentcore_stack import AgentCoreStack
from stacks.observability_stack import ObservabilityStack
from stacks.knowledge_base_stack import KnowledgeBaseStack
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

# The only vector store this app may deploy is S3 Vectors. This raises, before
# any template is written, on an OpenSearch resource or a Knowledge Base with
# another storage type.
enforce_s3_vectors_only(app)

app.synth()
