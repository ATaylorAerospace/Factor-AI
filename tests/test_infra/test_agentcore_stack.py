"""Infrastructure tests: Factor must run on Bedrock AgentCore, not classic Bedrock Agents."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

cdk = pytest.importorskip("aws_cdk", reason="aws-cdk-lib not installed (pip install .[infra])")

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "infra"))

from aws_cdk.assertions import Match, Template  # noqa: E402

from stacks import agentcore_stack  # noqa: E402
from stacks.agentcore_stack import AgentCoreStack, load_cedar_statements  # noqa: E402
from stacks.aurora_stack import AuroraStack  # noqa: E402
from stacks.knowledge_base_stack import KnowledgeBaseStack  # noqa: E402
from stacks.settings import KnowledgeBaseSettings  # noqa: E402
from stacks.storage_stack import StorageStack  # noqa: E402

ENV = cdk.Environment(account="123456789012", region="us-west-2")
CEDAR_FILE = REPO_ROOT / "policies" / "gateway_tools.cedar"


def _synth(**kwargs):
    app = cdk.App()
    storage = StorageStack(app, "TestStorage", env=ENV)
    kb_settings = KnowledgeBaseSettings.from_context(app.node)
    aurora = AuroraStack(app, "TestAurora", env=ENV, settings=kb_settings)
    kb = KnowledgeBaseStack(
        app, "TestKnowledgeBase", env=ENV, storage_stack=storage,
        aurora_stack=aurora, settings=kb_settings,
    )
    stack = AgentCoreStack(
        app, "TestAgentCore", env=ENV, storage_stack=storage, knowledge_base_stack=kb, **kwargs,
    )
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def template():
    return _synth()


def _statements(template):
    statements = []
    for role in template.find_resources("AWS::IAM::Role").values():
        for policy in role["Properties"].get("Policies", []):
            statements.extend(policy["PolicyDocument"]["Statement"])
    return {s["Sid"]: s for s in statements if "Sid" in s}


def test_stack_provisions_real_agentcore_resources(template):
    for resource_type in (
        "AWS::BedrockAgentCore::Runtime",
        "AWS::BedrockAgentCore::Memory",
        "AWS::BedrockAgentCore::Gateway",
        "AWS::BedrockAgentCore::GatewayTarget",
        "AWS::BedrockAgentCore::PolicyEngine",
    ):
        template.resource_count_is(resource_type, 1)


def test_stack_has_no_classic_bedrock_agents(template):
    types = {r["Type"] for r in template.to_json()["Resources"].values()}
    assert not [t for t in types if t.startswith("AWS::Bedrock::Agent")]


def test_runtime_hosts_the_container_and_is_wired_to_memory_and_gateway(template):
    template.has_resource_properties("AWS::BedrockAgentCore::Runtime", {
        "AgentRuntimeName": "factor_coordinator",
        "ProtocolConfiguration": "HTTP",
        "NetworkConfiguration": {"NetworkMode": "PUBLIC"},
        "AgentRuntimeArtifact": {"ContainerConfiguration": {"ContainerUri": Match.any_value()}},
        "EnvironmentVariables": {
            "AGENTCORE_MEMORY_ID": {"Fn::GetAtt": [Match.string_like_regexp("Memory"), "MemoryId"]},
            "AGENTCORE_GATEWAY_URL": {
                "Fn::GetAtt": [Match.string_like_regexp("Gateway"), "GatewayUrl"],
            },
            "FACTOR_CORPUS_PREFIX": "corpus/",
        },
    })


def test_runtime_environment_variables_are_real_settings(template):
    from factor.config import Settings

    runtime = next(iter(template.find_resources("AWS::BedrockAgentCore::Runtime").values()))
    for name in runtime["Properties"]["EnvironmentVariables"]:
        assert name.lower() in Settings.model_fields, f"{name} is not read by factor.config"


def test_runtime_image_is_arm64_on_port_8080():
    dockerfile = (REPO_ROOT / "docker" / "Dockerfile.agentcore").read_text()
    assert "linux/arm64" in dockerfile
    assert "EXPOSE 8080" in dockerfile
    assert "factor.runtime.app" in dockerfile
    assert "opentelemetry-instrument" in dockerfile


def test_roles_trust_only_agentcore_in_this_account(template):
    roles = template.find_resources("AWS::IAM::Role")
    agentcore_roles = [
        r for r in roles.values()
        if "bedrock-agentcore.amazonaws.com" in json.dumps(r["Properties"]["AssumeRolePolicyDocument"])
    ]
    assert len(agentcore_roles) == 2  # Runtime and Gateway
    for role in agentcore_roles:
        statement = role["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]
        assert statement["Condition"]["StringEquals"] == {"aws:SourceAccount": "123456789012"}
        assert "aws:SourceArn" in statement["Condition"]["ArnLike"]


def test_runtime_role_is_scoped(template):
    by_sid = _statements(template)
    assert by_sid["SessionMemory"]["Resource"] == {"Fn::GetAtt": ["Memory", "MemoryArn"]}
    assert by_sid["CallGateway"]["Action"] == "bedrock-agentcore:InvokeGateway"
    assert by_sid["CallGateway"]["Resource"] == {"Fn::GetAtt": ["Gateway", "GatewayArn"]}
    assert "corpus/*" in json.dumps(by_sid["ReadCorpus"]["Resource"])
    assert by_sid["Metrics"]["Condition"] == {
        "StringEquals": {"cloudwatch:namespace": "bedrock-agentcore"},
    }
    # No statement grants every action on every resource.
    for statement in by_sid.values():
        assert statement["Action"] != "*"


def test_gateway_uses_iam_auth_and_enforces_policy(template):
    template.has_resource_properties("AWS::BedrockAgentCore::Gateway", {
        "ProtocolType": "MCP",
        "AuthorizerType": "AWS_IAM",
        "PolicyEngineConfiguration": {"Mode": "ENFORCE", "Arn": Match.any_value()},
    })
    by_sid = _statements(template)
    assert by_sid["InvokeCorpusTools"]["Action"] == "lambda:InvokeFunction"
    assert "bedrock-agentcore:AuthorizeAction" in by_sid["PolicyEngineAuthorization"]["Action"]


def test_gateway_policy_mode_can_be_log_only_but_nothing_else():
    _synth(gateway_policy_mode="LOG_ONLY").has_resource_properties(
        "AWS::BedrockAgentCore::Gateway", {"PolicyEngineConfiguration": {"Mode": "LOG_ONLY"}},
    )
    with pytest.raises(Exception, match="gateway_policy_mode"):
        _synth(gateway_policy_mode="OFF")


def test_gateway_target_serves_the_lambda_tools(template):
    target = next(iter(template.find_resources("AWS::BedrockAgentCore::GatewayTarget").values()))
    props = target["Properties"]
    assert props["Name"] == "corpus-tools"
    assert props["CredentialProviderConfigurations"] == [
        {"CredentialProviderType": "GATEWAY_IAM_ROLE"},
    ]
    tools = props["TargetConfiguration"]["Mcp"]["Lambda"]["ToolSchema"]["InlinePayload"]
    assert [t["Name"] for t in tools] == ["list_deal_documents", "search_contract_corpus"]
    for tool in tools:
        assert tool["InputSchema"]["Type"] == "object"
        assert set(tool["InputSchema"]["Required"]) <= set(tool["InputSchema"]["Properties"])


def test_lambda_implements_every_declared_tool():
    handler = (REPO_ROOT / "infra" / "lambda" / "corpus_tools" / "handler.py").read_text()
    for tool in agentcore_stack.CORPUS_TOOLS:
        assert f'"{tool["name"]}": {tool["name"]}' in handler


def test_cedar_policies_match_the_gateway_tools(template):
    statements = load_cedar_statements(CEDAR_FILE)
    template.resource_count_is("AWS::BedrockAgentCore::Policy", len(statements))

    declared = {
        f'{agentcore_stack.GATEWAY_TARGET_NAME}___{tool["name"]}'
        for tool in agentcore_stack.CORPUS_TOOLS
    }
    permitted = set()
    for statement in statements:
        assert 35 <= len(statement) <= 10000  # CreatePolicy statement length limits
        assert "{{GATEWAY_ARN}}" in statement
        actions = set(re.findall(r'AgentCore::Action::"([^"]+)"', statement))
        assert actions and actions <= declared, f"policy names an unknown tool: {actions}"
        if statement.startswith("permit"):
            permitted |= actions
    # Gateway policy is default-deny, so every tool needs a permit to be usable.
    assert permitted == declared


def test_deployed_policies_reference_the_gateway_and_wait_for_the_target(template):
    policies = template.find_resources("AWS::BedrockAgentCore::Policy")
    for policy in policies.values():
        statement = json.dumps(policy["Properties"]["Definition"]["Cedar"]["Statement"])
        assert "GatewayArn" in statement and "{{GATEWAY_ARN}}" not in statement
        assert policy["Properties"]["EnforcementMode"] == "ACTIVE"
        assert any("CorpusToolsTarget" in dep for dep in policy["DependsOn"])


def test_invoke_policy_allows_only_invoking_this_runtime(template):
    policy = next(iter(template.find_resources("AWS::IAM::ManagedPolicy").values()))
    statement = policy["Properties"]["PolicyDocument"]["Statement"][0]
    assert statement["Action"] == "bedrock-agentcore:InvokeAgentRuntime"
    assert "AgentRuntimeArn" in json.dumps(statement["Resource"])


def test_application_code_never_calls_classic_bedrock_agents():
    """invoke_agent on bedrock-agent-runtime is the classic Bedrock Agents API."""
    for path in (REPO_ROOT / "src" / "factor").rglob("*.py"):
        text = path.read_text()
        assert ".invoke_agent(" not in text, f"{path} calls classic Bedrock Agents"
        assert "TSTALIASID" not in text
