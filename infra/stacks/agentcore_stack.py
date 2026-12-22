"""AgentCore stack — the Factor agent on Amazon Bedrock AgentCore.

Provisions the AgentCore resources the application really runs on:

* **Runtime**   hosts the Coordinator agent (``factor.runtime.app``) as an
                arm64 container built from ``docker/Dockerfile.agentcore``.
* **Memory**    stores each session's conversation turns as events.
* **Gateway**   an MCP endpoint (IAM auth) that serves the corpus tools.
* **Gateway target**  a Lambda function implementing those tools.
* **Policy engine**   Cedar policies (``policies/gateway_tools.cedar``) that
                decide which Gateway tool calls are allowed.

Inbound auth is IAM for both the Runtime and the Gateway: callers sign with
SigV4. End users are authenticated by the Factor API (Cognito), which then
calls the Runtime with its own role. Nothing here is a classic "Bedrock Agent"
(``AWS::Bedrock::Agent``).
"""

from pathlib import Path

from constructs import Construct
import aws_cdk as cdk
from aws_cdk import (
    aws_bedrockagentcore as agentcore,
    aws_ecr_assets as ecr_assets,
    aws_iam as iam,
    aws_lambda as lambda_,
)

from stacks.settings import KnowledgeBaseSettings

REPO_ROOT = Path(__file__).resolve().parents[2]

RUNTIME_NAME = "factor_coordinator"
MEMORY_NAME = "factor_memory"
GATEWAY_NAME = "factor-gateway"
# The target name prefixes every tool name the agent sees and every Cedar
# action: corpus-tools___<tool>. policies/gateway_tools.cedar depends on it.
GATEWAY_TARGET_NAME = "corpus-tools"
POLICY_ENGINE_NAME = "factor_gateway_policy"
CORPUS_PREFIX = "corpus/"
MEMORY_EVENT_EXPIRY_DAYS = 30
MODEL_ID = "us.anthropic.claude-sonnet-5-5"
GATEWAY_POLICY_MODES = ("ENFORCE", "LOG_ONLY")

# Files that never belong in the Runtime image's build context.
IMAGE_EXCLUDES = [
    ".env", ".env.*", ".git", ".venv", "**/__pycache__", "**/*.pyc", "**/node_modules", "src/frontend",
    "infra/cdk.out", "cdk.out", "data/chroma", "data/corpus", "uploads", "reports",
    "tests", "docs", ".pytest_cache", ".ruff_cache",
]

CORPUS_TOOLS = [
    {
        "name": "list_deal_documents",
        "description": (
            "List the contracts in one deal room of the synthetic contract corpus. "
            "Returns each document's filename, S3 key, and size."
        ),
        "properties": {
            "deal_id": ("string", "Deal room identifier, for example deal_001."),
        },
        "required": ["deal_id"],
    },
    {
        "name": "search_contract_corpus",
        "description": (
            "Semantic search across every contract in the synthetic corpus. Use for "
            "questions that span a deal room, such as which agreements lack a cure period."
        ),
        "properties": {
            "query": ("string", "Natural-language search query."),
            "top_k": (
                "integer",
                "Passages to request (1-20). Fewer may be returned, because passages "
                "from the same section are merged.",
            ),
        },
        "required": ["query"],
    },
]


def load_cedar_statements(path: Path) -> list[str]:
    """Split a Cedar file into its statements, dropping comments."""
    lines = [line for line in path.read_text().splitlines() if not line.strip().startswith("//")]
    statements = [s.strip() for s in "\n".join(lines).split(";")]
    return [f"{s};" for s in statements if s]


def _service_principal(stack: cdk.Stack) -> iam.ServicePrincipal:
    """bedrock-agentcore.amazonaws.com, limited to this account's AgentCore resources."""
    return iam.ServicePrincipal(
        "bedrock-agentcore.amazonaws.com",
        conditions={
            "StringEquals": {"aws:SourceAccount": stack.account},
            "ArnLike": {
                "aws:SourceArn": (
                    f"arn:{stack.partition}:bedrock-agentcore:{stack.region}:{stack.account}:*"
                ),
            },
        },
    )


class AgentCoreStack(cdk.Stack):
    """AgentCore Runtime, Memory, Gateway, and Gateway policy for Factor."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        storage_stack,
        knowledge_base_stack=None,
        gateway_policy_mode: str = "ENFORCE",
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        if gateway_policy_mode not in GATEWAY_POLICY_MODES:
            raise ValueError(
                f"gateway_policy_mode must be one of {GATEWAY_POLICY_MODES}, "
                f"got {gateway_policy_mode!r}"
            )

        documents_bucket = storage_stack.documents_bucket
        arn_base = f"arn:{self.partition}:bedrock-agentcore:{self.region}:{self.account}"
        # The active knowledge base (see active_knowledge_base in cdk.json).
        knowledge_base = knowledge_base_stack.knowledge_base if knowledge_base_stack else None
        kb_settings = KnowledgeBaseSettings.from_context(self.node)

        # ---------------------------------------------------------------- Memory
        self.memory = agentcore.CfnMemory(
            self, "Memory",
            name=MEMORY_NAME,
            description="Conversation turns for Factor agent sessions (synthetic data only).",
            event_expiry_duration=MEMORY_EVENT_EXPIRY_DAYS,
        )

        # ------------------------------------------------- Gateway tools (Lambda)
        self.corpus_tools_function = lambda_.Function(
            self, "CorpusToolsFunction",
            runtime=lambda_.Runtime.PYTHON_3_12,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(REPO_ROOT / "infra" / "lambda" / "corpus_tools")),
            # Long enough to wait out a paused Aurora cluster (retry budget + margin).
            timeout=cdk.Duration.seconds(kb_settings.tool_timeout_seconds),
            memory_size=256,
            environment={
                "CORPUS_BUCKET": documents_bucket.bucket_name,
                "CORPUS_PREFIX": CORPUS_PREFIX,
                "KNOWLEDGE_BASE_ID": (
                    knowledge_base.attr_knowledge_base_id if knowledge_base else ""
                ),
                "KB_NUMBER_OF_RESULTS": str(kb_settings.number_of_results),
                "KB_SEARCH_TYPE": kb_settings.search_type,
                "KB_RETRY_BUDGET_SECONDS": str(kb_settings.retry_budget_seconds),
            },
        )
        self.corpus_tools_function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket"],
                resources=[documents_bucket.bucket_arn],
                conditions={"StringLike": {"s3:prefix": [f"{CORPUS_PREFIX}*"]}},
            )
        )
        if knowledge_base is not None:
            self.corpus_tools_function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["bedrock:Retrieve"],
                    resources=[knowledge_base.attr_knowledge_base_arn],
                )
            )

        # ---------------------------------------------------------- Policy engine
        self.policy_engine = agentcore.CfnPolicyEngine(
            self, "GatewayPolicyEngine",
            name=POLICY_ENGINE_NAME,
            description="Cedar policies for Factor Gateway tool calls.",
        )

        # ---------------------------------------------------------------- Gateway
        self.gateway_role = iam.Role(
            self, "GatewayRole",
            assumed_by=_service_principal(self),
            inline_policies={
                "GatewayAccess": iam.PolicyDocument(statements=[
                    iam.PolicyStatement(
                        sid="InvokeCorpusTools",
                        actions=["lambda:InvokeFunction"],
                        resources=[self.corpus_tools_function.function_arn],
                    ),
                    iam.PolicyStatement(
                        sid="PolicyEngineConfiguration",
                        actions=["bedrock-agentcore:GetPolicyEngine"],
                        resources=[f"{arn_base}:policy-engine/*"],
                    ),
                    iam.PolicyStatement(
                        sid="PolicyEngineAuthorization",
                        actions=[
                            "bedrock-agentcore:AuthorizeAction",
                            "bedrock-agentcore:PartiallyAuthorizeActions",
                        ],
                        resources=[f"{arn_base}:policy-engine/*", f"{arn_base}:gateway/*"],
                    ),
                ]),
            },
        )

        self.gateway = agentcore.CfnGateway(
            self, "Gateway",
            name=GATEWAY_NAME,
            description="MCP endpoint serving Factor's shared corpus tools.",
            protocol_type="MCP",
            # Callers sign requests with SigV4 and need bedrock-agentcore:InvokeGateway.
            authorizer_type="AWS_IAM",
            role_arn=self.gateway_role.role_arn,
            policy_engine_configuration=agentcore.CfnGateway.GatewayPolicyEngineConfigurationProperty(
                arn=self.policy_engine.attr_policy_engine_arn,
                mode=gateway_policy_mode,
            ),
        )
        self.gateway.node.add_dependency(self.gateway_role)

        self.gateway_target = agentcore.CfnGatewayTarget(
            self, "CorpusToolsTarget",
            name=GATEWAY_TARGET_NAME,
            description="Lambda target: list_deal_documents and search_contract_corpus.",
            gateway_identifier=self.gateway.attr_gateway_identifier,
            credential_provider_configurations=[
                agentcore.CfnGatewayTarget.CredentialProviderConfigurationProperty(
                    credential_provider_type="GATEWAY_IAM_ROLE",
                ),
            ],
            target_configuration=agentcore.CfnGatewayTarget.TargetConfigurationProperty(
                mcp=agentcore.CfnGatewayTarget.McpTargetConfigurationProperty(
                    lambda_=agentcore.CfnGatewayTarget.McpLambdaTargetConfigurationProperty(
                        lambda_arn=self.corpus_tools_function.function_arn,
                        tool_schema=agentcore.CfnGatewayTarget.ToolSchemaProperty(
                            inline_payload=[self._tool_definition(tool) for tool in CORPUS_TOOLS],
                        ),
                    ),
                ),
            ),
        )

        # Gateway policy is default-deny, so the tools only work once these
        # permits exist. They reference the tool actions, so the target comes first.
        statements = load_cedar_statements(REPO_ROOT / "policies" / "gateway_tools.cedar")
        self.gateway_policies = []
        for index, statement in enumerate(statements, start=1):
            policy = agentcore.CfnPolicy(
                self, f"GatewayPolicy{index}",
                name=f"factor_gateway_tools_{index}",
                policy_engine_id=self.policy_engine.attr_policy_engine_id,
                enforcement_mode="ACTIVE",
                validation_mode="FAIL_ON_ANY_FINDINGS",
                definition=agentcore.CfnPolicy.PolicyDefinitionProperty(
                    cedar=agentcore.CfnPolicy.CedarPolicyProperty(
                        statement=statement.replace("{{GATEWAY_ARN}}", self.gateway.attr_gateway_arn),
                    ),
                ),
            )
            policy.node.add_dependency(self.gateway_target)
            self.gateway_policies.append(policy)

        # ---------------------------------------------------------------- Runtime
        self.agent_image = ecr_assets.DockerImageAsset(
            self, "AgentImage",
            directory=str(REPO_ROOT),
            file="docker/Dockerfile.agentcore",
            platform=ecr_assets.Platform.LINUX_ARM64,
            exclude=IMAGE_EXCLUDES,
        )

        self.runtime_role = iam.Role(
            self, "RuntimeRole",
            assumed_by=_service_principal(self),
            inline_policies={
                "RuntimeExecution": iam.PolicyDocument(
                    statements=self._runtime_statements(arn_base, documents_bucket),
                ),
            },
        )
        image_pull = self.agent_image.repository.grant_pull(self.runtime_role)

        self.runtime = agentcore.CfnRuntime(
            self, "Runtime",
            agent_runtime_name=RUNTIME_NAME,
            description="Factor Coordinator agent (Strands) with the financial guardrail.",
            role_arn=self.runtime_role.role_arn,
            agent_runtime_artifact=agentcore.CfnRuntime.AgentRuntimeArtifactProperty(
                container_configuration=agentcore.CfnRuntime.ContainerConfigurationProperty(
                    container_uri=self.agent_image.image_uri,
                ),
            ),
            network_configuration=agentcore.CfnRuntime.NetworkConfigurationProperty(
                network_mode="PUBLIC",
            ),
            protocol_configuration="HTTP",
            environment_variables={
                "FACTOR_ENV": "production",
                "BEDROCK_MODEL_ID": MODEL_ID,
                "FACTOR_S3_BUCKET": documents_bucket.bucket_name,
                "FACTOR_CORPUS_PREFIX": CORPUS_PREFIX,
                "AGENTCORE_MEMORY_ID": self.memory.attr_memory_id,
                "AGENTCORE_GATEWAY_URL": self.gateway.attr_gateway_url,
                "PHOENIX_ENABLED": "false",
            },
        )
        self.runtime.node.add_dependency(self.runtime_role)
        # The Runtime pulls the image at creation, so the pull grant must exist first.
        image_pull.apply_before(self.runtime)

        # ------------------------------------------- Permission to call the agent
        # Attach this to whatever runs the Factor API (or to a developer role).
        self.invoke_policy = iam.ManagedPolicy(
            self, "InvokeAgentPolicy",
            description="Allows invoking the Factor agent on AgentCore Runtime.",
            statements=[
                iam.PolicyStatement(
                    actions=["bedrock-agentcore:InvokeAgentRuntime"],
                    resources=[
                        self.runtime.attr_agent_runtime_arn,
                        f"{self.runtime.attr_agent_runtime_arn}/*",
                    ],
                ),
            ],
        )

        cdk.CfnOutput(self, "RuntimeArn", value=self.runtime.attr_agent_runtime_arn)
        cdk.CfnOutput(self, "MemoryId", value=self.memory.attr_memory_id)
        cdk.CfnOutput(self, "GatewayUrl", value=self.gateway.attr_gateway_url)
        cdk.CfnOutput(self, "GatewayArn", value=self.gateway.attr_gateway_arn)
        cdk.CfnOutput(self, "GatewayPolicyMode", value=gateway_policy_mode)
        cdk.CfnOutput(self, "InvokeAgentPolicyArn", value=self.invoke_policy.managed_policy_arn)

    @staticmethod
    def _tool_definition(tool: dict) -> agentcore.CfnGatewayTarget.ToolDefinitionProperty:
        return agentcore.CfnGatewayTarget.ToolDefinitionProperty(
            name=tool["name"],
            description=tool["description"],
            input_schema=agentcore.CfnGatewayTarget.SchemaDefinitionProperty(
                type="object",
                properties={
                    name: agentcore.CfnGatewayTarget.SchemaDefinitionProperty(
                        type=type_, description=description,
                    )
                    for name, (type_, description) in tool["properties"].items()
                },
                required=tool["required"],
            ),
        )

    def _runtime_statements(self, arn_base: str, documents_bucket) -> list[iam.PolicyStatement]:
        """Execution-role permissions: AWS's documented baseline plus what the agent uses."""
        logs_base = f"arn:{self.partition}:logs:{self.region}:{self.account}:log-group"
        runtime_logs = f"{logs_base}:/aws/bedrock-agentcore/runtimes/*"
        return [
            # --- AgentCore Runtime baseline (logs, traces, metrics, identity) ---
            iam.PolicyStatement(
                sid="EcrToken",
                actions=["ecr:GetAuthorizationToken"],
                resources=["*"],
            ),
            iam.PolicyStatement(
                sid="RuntimeLogGroups",
                actions=["logs:DescribeLogStreams", "logs:CreateLogGroup"],
                resources=[runtime_logs],
            ),
            iam.PolicyStatement(
                sid="DescribeLogGroups",
                actions=["logs:DescribeLogGroups"],
                resources=[f"{logs_base}:*"],
            ),
            iam.PolicyStatement(
                sid="RuntimeLogEvents",
                actions=["logs:CreateLogStream", "logs:PutLogEvents"],
                resources=[f"{runtime_logs}:log-stream:*"],
            ),
            iam.PolicyStatement(
                sid="Tracing",
                actions=[
                    "xray:PutTraceSegments", "xray:PutTelemetryRecords",
                    "xray:GetSamplingRules", "xray:GetSamplingTargets",
                ],
                resources=["*"],
            ),
            iam.PolicyStatement(
                sid="Metrics",
                actions=["cloudwatch:PutMetricData"],
                resources=["*"],
                conditions={"StringEquals": {"cloudwatch:namespace": "bedrock-agentcore"}},
            ),
            iam.PolicyStatement(
                sid="WorkloadIdentity",
                actions=[
                    "bedrock-agentcore:GetWorkloadAccessToken",
                    "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
                    "bedrock-agentcore:GetWorkloadAccessTokenForUserId",
                ],
                resources=[
                    f"{arn_base}:workload-identity-directory/default",
                    f"{arn_base}:workload-identity-directory/default/workload-identity/"
                    f"{RUNTIME_NAME}-*",
                ],
            ),
            # --- What the Factor agent itself uses ---
            iam.PolicyStatement(
                sid="InvokeModel",
                actions=["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
                resources=[
                    f"arn:{self.partition}:bedrock:*::foundation-model/*",
                    f"arn:{self.partition}:bedrock:{self.region}:{self.account}:inference-profile/*",
                ],
            ),
            iam.PolicyStatement(
                sid="SessionMemory",
                actions=[
                    "bedrock-agentcore:CreateEvent", "bedrock-agentcore:ListEvents",
                    "bedrock-agentcore:GetEvent", "bedrock-agentcore:DeleteEvent",
                ],
                resources=[self.memory.attr_memory_arn],
            ),
            iam.PolicyStatement(
                sid="CallGateway",
                actions=["bedrock-agentcore:InvokeGateway"],
                resources=[self.gateway.attr_gateway_arn],
            ),
            iam.PolicyStatement(
                sid="ListCorpus",
                actions=["s3:ListBucket"],
                resources=[documents_bucket.bucket_arn],
                conditions={"StringLike": {"s3:prefix": [f"{CORPUS_PREFIX}*"]}},
            ),
            iam.PolicyStatement(
                sid="ReadCorpus",
                actions=["s3:GetObject"],
                resources=[documents_bucket.arn_for_objects(f"{CORPUS_PREFIX}*")],
            ),
        ]
