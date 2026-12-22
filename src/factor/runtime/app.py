"""Factor on Amazon Bedrock AgentCore Runtime.

This is the entry point of the container that AgentCore Runtime hosts. Each
invocation runs the Coordinator agent for one turn of a session:

* **Runtime** provides the session (one isolated microVM per session ID) and
  calls ``invoke`` with the request payload.
* **Memory** supplies the session's earlier turns and stores the new ones.
* **Gateway** supplies the shared corpus tools over MCP, subject to its Cedar
  policy engine.
* The **financial guardrail** meters every model call and tool call and stops
  the run when the session budget is spent or the agent starts looping.

Run locally with ``python -m factor.runtime.app`` (serves on port 8080).

Request payload::

    {"prompt": "...", "deal_id": "deal_001", "actor_id": "user-123"}

Streamed events: ``text``, ``tool``, ``notice``, then either ``result`` or
``guardrail_halt``.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable

from bedrock_agentcore.runtime import BedrockAgentCoreApp
from opentelemetry import baggage
from opentelemetry import context as otel_context

from factor import DISCLAIMER
from factor.aws.gateway import AgentCoreGateway
from factor.aws.memory import AgentCoreMemory
from factor.config import settings
from factor.harness.exceptions import CircuitBreakerTripped
from factor.harness.guardrail import get_guardrail

logger = logging.getLogger(__name__)

app = BedrockAgentCoreApp()


def build_prompt(payload: dict) -> str:
    """Turn the request payload into the instruction given to the agent."""
    prompt = str(payload.get("prompt") or "").strip()
    deal_id = str(payload.get("deal_id") or "").strip()
    if deal_id:
        instruction = (
            f"Analyze deal room {deal_id}. Fetch its documents with fetch_deal_documents, "
            "ingest and analyze them, and report the risks, missing provisions, and "
            "cross-document inconsistencies."
        )
        prompt = f"{instruction}\n\n{prompt}" if prompt else instruction
    return prompt


def to_messages(turns: list[dict]) -> list[dict]:
    """Convert stored Memory turns to Bedrock Converse messages.

    Converse requires the conversation to start with a user turn and to
    alternate roles, so leading assistant turns are dropped and consecutive
    turns from the same role are merged.
    """
    messages: list[dict] = []
    for turn in turns:
        if not messages and turn["role"] != "user":
            continue
        if messages and messages[-1]["role"] == turn["role"]:
            messages[-1]["content"].append({"text": turn["text"]})
        else:
            messages.append({"role": turn["role"], "content": [{"text": turn["text"]}]})
    # The new prompt is a user turn, so history must end with the assistant.
    if messages and messages[-1]["role"] == "user":
        messages.pop()
    return messages


def _default_agent_factory(breaker, extra_tools, messages):
    from factor.agents.coordinator import create_coordinator_agent
    from factor.tools.corpus import fetch_deal_documents

    return create_coordinator_agent(
        breaker=breaker,
        extra_tools=[fetch_deal_documents, *extra_tools],
        messages=messages,
    )


async def run_session(
    payload: dict,
    session_id: str,
    *,
    agent_factory: Callable | None = None,
    memory: AgentCoreMemory | None = None,
    gateway: AgentCoreGateway | None = None,
) -> AsyncIterator[dict]:
    """Run one turn of the Coordinator agent and yield its events."""
    prompt = build_prompt(payload)
    if not prompt:
        yield {"type": "error", "message": "Request needs a 'prompt' or a 'deal_id'."}
        return

    actor_id = str(payload.get("actor_id") or "anonymous")
    memory = memory or AgentCoreMemory()
    gateway = gateway or AgentCoreGateway()
    guardrail = get_guardrail()
    breaker = guardrail.register_session(session_id) if settings.guardrail_enabled else None

    gateway_client = None
    gateway_tools: list = []
    try:
        history = []
        try:
            history = to_messages(memory.load_turns(actor_id, session_id))
        except Exception as exc:  # Memory must never block the analysis itself.
            logger.warning("Could not load memory for session %s: %s", session_id, exc)
            yield {"type": "notice", "message": "Session memory unavailable; starting fresh."}

        if gateway.is_configured:
            try:
                gateway_client = gateway.mcp_client()
                gateway_client.__enter__()
                gateway_tools = list(gateway_client.list_tools_sync())
            except Exception as exc:
                logger.warning("Could not connect to AgentCore Gateway: %s", exc)
                gateway_client = None
                yield {"type": "notice", "message": "Gateway tools unavailable for this turn."}

        agent = (agent_factory or _default_agent_factory)(breaker, gateway_tools, history)

        text_parts: list[str] = []
        model_calls = 0
        async for event in agent.stream_async(prompt):
            if "data" in event:
                text_parts.append(event["data"])
                yield {"type": "text", "data": event["data"]}
                continue

            # Token usage arrives once per model call; charge it to the session.
            usage = event.get("event", {}).get("metadata", {}).get("usage")
            if usage and breaker:
                model_calls += 1
                breaker.record_step(
                    input_tokens=int(usage.get("inputTokens", 0)),
                    output_tokens=int(usage.get("outputTokens", 0)),
                    action="model_call",
                    meta={"call": model_calls},
                )

            # A completed assistant message lists the tools it decided to call.
            # Identical repeated calls are what the loop detector looks for.
            message = event.get("message")
            if message and message.get("role") == "assistant":
                for block in message.get("content", []):
                    tool_use = block.get("toolUse")
                    if not tool_use:
                        continue
                    yield {"type": "tool", "name": tool_use.get("name", "")}
                    if breaker:
                        breaker.record_step(
                            action=f"tool:{tool_use.get('name', '')}",
                            meta={"input": json.dumps(tool_use.get("input", {}), sort_keys=True,
                                                      default=str)},
                        )

        final_text = "".join(text_parts)
        try:
            memory.store_turn(actor_id, session_id, "user", prompt)
            memory.store_turn(actor_id, session_id, "assistant", final_text)
        except Exception as exc:
            logger.warning("Could not store memory for session %s: %s", session_id, exc)

        yield {
            "type": "result",
            "session_id": session_id,
            "text": final_text,
            "guardrail": breaker.status() if breaker else None,
            "disclaimer": DISCLAIMER,
        }

    except CircuitBreakerTripped as exc:
        logger.warning("Financial guardrail halted session %s: %s", session_id, exc)
        yield {
            "type": "guardrail_halt",
            "session_id": session_id,
            "message": str(exc),
            "guardrail": exc.status,
            "disclaimer": DISCLAIMER,
        }
    except Exception as exc:
        # Report the failure as an event; the full traceback goes to the Runtime logs.
        logger.exception("Agent run failed for session %s", session_id)
        yield {
            "type": "error",
            "session_id": session_id,
            "message": f"Agent run failed: {type(exc).__name__}",
        }
    finally:
        if gateway_client is not None:
            try:
                gateway_client.__exit__(None, None, None)
            except Exception:  # pragma: no cover - best-effort cleanup
                logger.debug("Gateway client close failed", exc_info=True)
        if breaker:
            guardrail.remove_session(session_id)


@app.entrypoint
async def invoke(payload: dict, context=None):
    """AgentCore Runtime entry point. Streams the agent's events to the caller."""
    session_id = getattr(context, "session_id", None) or f"local-{uuid.uuid4().hex}"
    # Tag this request's telemetry with the session so AgentCore Observability
    # groups its traces together.
    otel_context.attach(baggage.set_baggage("session.id", session_id))
    async for event in run_session(payload or {}, session_id):
        yield event


if __name__ == "__main__":
    logging.basicConfig(level=settings.factor_log_level.upper())
    app.run()
