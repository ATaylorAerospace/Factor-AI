#!/usr/bin/env python3
"""CDK application entry point for Factor infrastructure."""

import aws_cdk as cdk

from stacks.storage_stack import StorageStack
from stacks.auth_stack import AuthStack
from stacks.agentcore_stack import AgentCoreStack
from stacks.observability_stack import ObservabilityStack
from stacks.knowledge_base_stack import KnowledgeBaseStack
from stacks.evaluation_stack import EvaluationStack, start_schedule_for
from stacks.aurora_stack import AuroraStack
from stacks.guards import enforce_allowed_vector_stores
from stacks.settings import KnowledgeBaseSettings

app = cdk.App()

env = cdk.Environment(region="us-west-2")

storage = StorageStack(app, "FactorStorage", env=env)
auth = AuthStack(app, "FactorAuth", env=env)
# Knowledge base, chunking, parser and Aurora settings: the "context" block of
# cdk.json, overridable per deployment with -c name=value. For example, to move
# the agents and evaluation jobs to the Aurora knowledge base (and back):
#   cdk deploy --all -c active_knowledge_base=aurora
kb_settings = KnowledgeBaseSettings.from_context(app.node)
aurora = AuroraStack(app, "FactorAurora", env=env, settings=kb_settings)
knowledge_base = KnowledgeBaseStack(
    app, "FactorKnowledgeBase",
    env=env,
    storage_stack=storage,
    aurora_stack=aurora,
    settings=kb_settings,
)
agentcore = AgentCoreStack(
    app, "FactorAgentCore",
    env=env,
    storage_stack=storage,
    knowledge_base_stack=knowledge_base,
    # Gateway tool policy is enforced by default. To only log decisions while
    # trying a new policy: cdk deploy FactorAgentCore -c gateway_policy_mode=LOG_ONLY
    gateway_policy_mode=app.node.try_get_context("gateway_policy_mode") or "ENFORCE",
)
observability = ObservabilityStack(
    app, "FactorObservability",
    env=env,
    agentcore_stack=agentcore,
)

# Hallucination monitoring with Bedrock evaluation jobs. Jobs run on demand
# (python scripts/run_evaluation.py) unless a schedule is chosen at deploy time:
#   cdk deploy FactorEvaluation -c evaluation_schedule=daily|weekly|monthly
# Detections are logged and reviewers alerted either way.
evaluation = EvaluationStack(
    app, "FactorEvaluation",
    env=env,
    storage_stack=storage,
    knowledge_base_stack=knowledge_base,
    start_schedule=start_schedule_for(app.node.try_get_context("evaluation_schedule")),
    # Reviewers to notify: cdk deploy -c alert_emails=a@example.com,b@example.com
    alert_emails=[
        e.strip() for e in (app.node.try_get_context("alert_emails") or "").split(",") if e.strip()
    ],
)

# The only vector stores this app may deploy are S3 Vectors and Aurora. This
# raises, before any template is written, on an OpenSearch resource or a
# Knowledge Base with any other storage type.
enforce_allowed_vector_stores(app)

app.synth()
