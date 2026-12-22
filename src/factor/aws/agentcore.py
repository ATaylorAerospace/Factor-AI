"""Amazon Bedrock AgentCore Runtime — invoke the hosted Factor agent.

The agent itself is ``factor.runtime.app``, packaged as a container and deployed
as an AgentCore Runtime by ``infra/stacks/agentcore_stack.py``. This module is
the caller side: it sends a request to that Runtime through the
``bedrock-agentcore`` data plane (``InvokeAgentRuntime``).
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Iterator

import boto3

from factor.config import settings

logger = logging.getLogger(__name__)

# InvokeAgentRuntime requires runtimeSessionId to be 33-256 characters.
MIN_SESSION_ID_LENGTH = 33


class AgentCoreNotConfigured(RuntimeError):
    """Raised when AGENTCORE_RUNTIME_ARN is not set."""


def new_session_id(user_id: str = "anonymous") -> str:
    """Return a session ID that satisfies the Runtime's 33-character minimum."""
    safe_user = "".join(c for c in user_id if c.isalnum() or c in "-_")[:64] or "anonymous"
    return f"factor-{safe_user}-{uuid.uuid4().hex}"


def parse_sse_line(line: bytes | str) -> dict | None:
    """Decode one ``data: {...}`` line of a Runtime streaming response."""
    text = line.decode("utf-8") if isinstance(line, bytes) else line
    text = text.strip()
    if not text.startswith("data:"):
        return None
    body = text[len("data:"):].strip()
    if not body:
        return None
    try:
        value = json.loads(body)
    except json.JSONDecodeError:
        return {"type": "text", "data": body}
    return value if isinstance(value, dict) else {"type": "text", "data": value}


class AgentCoreRuntime:
    """Client for the Factor agent hosted on Bedrock AgentCore Runtime."""

    def __init__(
        self,
        runtime_arn: str | None = None,
        qualifier: str | None = None,
        region_name: str | None = None,
    ):
        self.runtime_arn = runtime_arn or settings.agentcore_runtime_arn
        self.qualifier = qualifier or settings.agentcore_runtime_qualifier
        self.region_name = region_name or settings.aws_region
        self._client = None

    @property
    def is_configured(self) -> bool:
        return bool(self.runtime_arn)

    @property
    def client(self):
        if self._client is None:
            self._client = boto3.client("bedrock-agentcore", region_name=self.region_name)
        return self._client

    def stream(
        self,
        prompt: str,
        session_id: str | None = None,
        user_id: str = "anonymous",
        deal_id: str | None = None,
    ) -> Iterator[dict]:
        """Invoke the Runtime and yield its events as they arrive.

        Args:
            prompt: What the agent should do.
            session_id: Runtime session to continue; a new one is created if omitted.
            user_id: Authenticated user, used as the Memory actor.
            deal_id: Optional deal room in the S3 corpus to analyze.

        Yields:
            Event dictionaries from the agent (``text``, ``tool``, ``guardrail``,
            ``guardrail_halt``, ``result``). The first event is always
            ``{"type": "session", "session_id": ...}``.
        """
        if not self.is_configured:
            raise AgentCoreNotConfigured(
                "AGENTCORE_RUNTIME_ARN is not set. Deploy the FactorAgentCore stack and "
                "copy its RuntimeArn output into the environment."
            )

        session_id = session_id or new_session_id(user_id)
        if len(session_id) < MIN_SESSION_ID_LENGTH:
            raise ValueError(
                f"session_id must be at least {MIN_SESSION_ID_LENGTH} characters"
            )

        payload = {"prompt": prompt, "actor_id": user_id}
        if deal_id:
            payload["deal_id"] = deal_id

        response = self.client.invoke_agent_runtime(
            agentRuntimeArn=self.runtime_arn,
            qualifier=self.qualifier,
            runtimeSessionId=session_id,
            runtimeUserId=user_id,
            contentType="application/json",
            accept="text/event-stream, application/json",
            payload=json.dumps(payload).encode("utf-8"),
        )
        logger.info("Invoked AgentCore Runtime session %s", session_id)
        yield {"type": "session", "session_id": response.get("runtimeSessionId", session_id)}

        body = response["response"]
        if "text/event-stream" in response.get("contentType", ""):
            for line in body.iter_lines():
                event = parse_sse_line(line)
                if event is not None:
                    yield event
            return

        raw = body.read()
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw.decode("utf-8", errors="replace")
        yield value if isinstance(value, dict) else {"type": "result", "text": value}

    def invoke(
        self,
        prompt: str,
        session_id: str | None = None,
        user_id: str = "anonymous",
        deal_id: str | None = None,
    ) -> dict:
        """Invoke the Runtime and return the collected result.

        Returns:
            Dict with ``session_id``, the final ``output`` text, the ``events``
            received, and ``halted`` if the financial guardrail stopped the run.
        """
        events = list(self.stream(prompt, session_id=session_id, user_id=user_id, deal_id=deal_id))
        result = next((e for e in reversed(events) if e.get("type") == "result"), None)
        halt = next((e for e in events if e.get("type") == "guardrail_halt"), None)
        output = (
            result.get("text", "") if result
            else "".join(str(e.get("data", "")) for e in events if e.get("type") == "text")
        )
        return {
            "session_id": events[0]["session_id"],
            "output": output,
            "halted": halt is not None,
            "guardrail": (halt or result or {}).get("guardrail"),
            "events": events,
        }
