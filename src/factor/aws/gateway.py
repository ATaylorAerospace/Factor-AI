"""Amazon Bedrock AgentCore Gateway — shared tools over MCP.

The Gateway (created by ``infra/stacks/agentcore_stack.py``) exposes the corpus
tools as an MCP server: a Lambda target provides ``list_deal_documents`` and
``search_contract_corpus``, and a Cedar policy engine decides which tool calls
are allowed. Inbound auth is IAM, so every request is SigV4-signed.

Tool names seen by the agent are prefixed with the target name, for example
``corpus-tools___search_contract_corpus``.
"""

from __future__ import annotations

import logging

from factor.aws.sigv4 import SigV4HttpxAuth
from factor.config import settings

logger = logging.getLogger(__name__)


class GatewayNotConfigured(RuntimeError):
    """Raised when AGENTCORE_GATEWAY_URL is not set."""


class AgentCoreGateway:
    """MCP client for the Factor AgentCore Gateway."""

    def __init__(self, gateway_url: str | None = None, region_name: str | None = None):
        self.gateway_url = gateway_url or settings.agentcore_gateway_url
        self.region_name = region_name or settings.aws_region

    @property
    def is_configured(self) -> bool:
        return bool(self.gateway_url)

    def mcp_client(self):
        """Return a Strands ``MCPClient`` for the Gateway.

        Use it as a context manager; the tools it lists are only callable while
        the connection is open::

            with gateway.mcp_client() as client:
                agent = Agent(tools=client.list_tools_sync())
        """
        if not self.is_configured:
            raise GatewayNotConfigured(
                "AGENTCORE_GATEWAY_URL is not set. Deploy the FactorAgentCore stack and "
                "copy its GatewayUrl output into the environment."
            )

        from strands.tools.mcp import MCPClient

        return MCPClient(
            url=self.gateway_url,
            auth_provider=SigV4HttpxAuth(region_name=self.region_name),
        )

    def list_tools(self) -> list[dict]:
        """List the tools the Gateway currently exposes.

        Returns:
            List of ``{"name": ..., "description": ...}``.
        """
        with self.mcp_client() as client:
            tools = client.list_tools_sync()
            return [
                {
                    "name": tool.tool_name,
                    "description": tool.tool_spec.get("description", ""),
                }
                for tool in tools
            ]

    def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        """Call one Gateway tool directly (useful for smoke tests).

        Args:
            name: Full tool name, including the target prefix.
            arguments: Tool input.

        Returns:
            The MCP tool result.
        """
        with self.mcp_client() as client:
            return client.call_tool_sync(
                tool_use_id=f"factor-{name}",
                name=name,
                arguments=arguments or {},
            )
