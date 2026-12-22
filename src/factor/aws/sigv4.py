"""SigV4 request signing for httpx — used to call AgentCore Gateway with IAM auth."""

from __future__ import annotations

from collections.abc import Generator

import boto3
import httpx
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

AGENTCORE_SERVICE = "bedrock-agentcore"


class SigV4HttpxAuth(httpx.Auth):
    """Sign each outgoing httpx request with the caller's AWS credentials.

    AgentCore Gateway with the ``AWS_IAM`` authorizer accepts requests signed
    for the ``bedrock-agentcore`` service by an identity that is allowed
    ``bedrock-agentcore:InvokeGateway`` on the gateway.
    """

    requires_request_body = True

    def __init__(
        self,
        region_name: str,
        service: str = AGENTCORE_SERVICE,
        session: boto3.Session | None = None,
    ):
        self.region_name = region_name
        self.service = service
        self._session = session or boto3.Session()

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        credentials = self._session.get_credentials()
        if credentials is None:
            raise RuntimeError("No AWS credentials available to sign the Gateway request")

        # Sign only headers that will not be rewritten in transit.
        headers = {
            name: value
            for name, value in request.headers.items()
            if name.lower() in ("host", "content-type", "accept", "mcp-session-id",
                                "mcp-protocol-version")
        }
        aws_request = AWSRequest(
            method=request.method,
            url=str(request.url),
            data=request.content,
            headers=headers,
        )
        SigV4Auth(credentials.get_frozen_credentials(), self.service, self.region_name).add_auth(
            aws_request
        )
        for name, value in aws_request.headers.items():
            request.headers[name] = value
        yield request
