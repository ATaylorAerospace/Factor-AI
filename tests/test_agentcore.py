"""Tests for the Bedrock AgentCore integration: Runtime app and client, Memory, Gateway."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import boto3
import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.testclient import TestClient as StarletteTestClient

from factor.aws.agentcore import (
    AgentCoreNotConfigured,
    AgentCoreRuntime,
    new_session_id,
    parse_sse_line,
)
from factor.aws.gateway import AgentCoreGateway, GatewayNotConfigured
from factor.aws.memory import AgentCoreMemory
from factor.aws.sigv4 import SigV4HttpxAuth
from factor.config import settings
from factor.runtime import app as runtime_app

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ARN = "arn:aws:bedrock-agentcore:us-west-2:123456789012:runtime/factor_coordinator-abc"
SESSION_ID = "factor-tester-" + "a" * 32


# --------------------------------------------------------------------------- #
# Runtime client
# --------------------------------------------------------------------------- #

class _SseBody:
    def __init__(self, events):
        self._lines = [f"data: {json.dumps(e)}".encode() for e in events]

    def iter_lines(self):
        yield from self._lines
        yield b""  # blank keep-alive lines must be ignored


def _runtime(response) -> AgentCoreRuntime:
    runtime = AgentCoreRuntime(runtime_arn=RUNTIME_ARN, region_name="us-west-2")
    runtime._client = MagicMock()
    runtime._client.invoke_agent_runtime.return_value = response
    return runtime


def test_session_ids_meet_the_runtime_minimum_length():
    assert len(new_session_id("u")) >= 33
    assert len(new_session_id("")) >= 33
    assert new_session_id("a/b c").startswith("factor-abc-")


def test_runtime_uses_the_agentcore_data_plane(monkeypatch):
    captured = {}
    monkeypatch.setattr(boto3, "client", lambda name, **kw: captured.setdefault("name", name))
    AgentCoreRuntime(runtime_arn=RUNTIME_ARN).client
    assert captured["name"] == "bedrock-agentcore"  # not bedrock-agent-runtime


def test_stream_sends_payload_and_yields_sse_events():
    runtime = _runtime({
        "runtimeSessionId": SESSION_ID,
        "contentType": "text/event-stream",
        "response": _SseBody([
            {"type": "text", "data": "Hello"},
            {"type": "result", "text": "Hello", "guardrail": {"steps": 1}},
        ]),
    })

    events = list(runtime.stream("hi", session_id=SESSION_ID, user_id="tester", deal_id="deal_001"))

    assert [e["type"] for e in events] == ["session", "text", "result"]
    call = runtime._client.invoke_agent_runtime.call_args.kwargs
    assert call["agentRuntimeArn"] == RUNTIME_ARN
    assert call["runtimeSessionId"] == SESSION_ID
    assert call["runtimeUserId"] == "tester"
    assert call["qualifier"] == "DEFAULT"
    assert json.loads(call["payload"]) == {
        "prompt": "hi", "actor_id": "tester", "deal_id": "deal_001",
    }


def test_invoke_collects_a_json_response():
    runtime = _runtime({
        "contentType": "application/json",
        "response": io.BytesIO(json.dumps({"type": "result", "text": "done"}).encode()),
    })
    result = runtime.invoke("hi")
    assert result["output"] == "done"
    assert result["halted"] is False
    assert len(result["session_id"]) >= 33


def test_invoke_reports_a_guardrail_halt():
    runtime = _runtime({
        "contentType": "text/event-stream",
        "response": _SseBody([
            {"type": "text", "data": "partial"},
            {"type": "guardrail_halt", "guardrail": {"reason": "budget_exceeded"}},
        ]),
    })
    result = runtime.invoke("hi", session_id=SESSION_ID)
    assert result["halted"] is True
    assert result["guardrail"] == {"reason": "budget_exceeded"}
    assert result["output"] == "partial"


def test_stream_requires_configuration_and_a_long_session_id(monkeypatch):
    monkeypatch.setattr(settings, "agentcore_runtime_arn", "")
    with pytest.raises(AgentCoreNotConfigured):
        list(AgentCoreRuntime().stream("hi"))
    with pytest.raises(ValueError):
        list(_runtime({}).stream("hi", session_id="too-short"))


def test_parse_sse_line():
    assert parse_sse_line(b'data: {"type": "text", "data": "x"}') == {"type": "text", "data": "x"}
    assert parse_sse_line('data: "plain"') == {"type": "text", "data": "plain"}
    assert parse_sse_line("data: not json") == {"type": "text", "data": "not json"}
    assert parse_sse_line(b"") is None
    assert parse_sse_line(": keep-alive") is None


# --------------------------------------------------------------------------- #
# Memory
# --------------------------------------------------------------------------- #

def _memory() -> AgentCoreMemory:
    memory = AgentCoreMemory(memory_id="factor_memory-xyz", region_name="us-west-2")
    memory._client = MagicMock()
    return memory


def test_store_turn_creates_a_conversational_event():
    memory = _memory()
    memory._client.create_event.return_value = {"event": {"eventId": "evt-1"}}

    assert memory.store_turn("user-1", SESSION_ID, "assistant", "The cap is $500,000.") == "evt-1"

    call = memory._client.create_event.call_args.kwargs
    assert call["memoryId"] == "factor_memory-xyz"
    assert call["actorId"] == "user-1"
    assert call["sessionId"] == SESSION_ID
    assert call["payload"] == [{
        "conversational": {"role": "ASSISTANT", "content": {"text": "The cap is $500,000."}},
    }]
    assert call["eventTimestamp"].tzinfo is not None


def test_load_turns_returns_oldest_first():
    memory = _memory()
    now = datetime.now(timezone.utc)

    def event(offset, role, text):
        return {
            "eventTimestamp": now + timedelta(seconds=offset),
            "payload": [{"conversational": {"role": role, "content": {"text": text}}}],
        }

    memory._client.list_events.return_value = {"events": [
        event(2, "ASSISTANT", "answer"), event(1, "USER", "question"),
        {"eventTimestamp": now, "payload": [{"blob": "ignored"}]},
    ]}

    assert memory.load_turns("user-1", SESSION_ID) == [
        {"role": "user", "text": "question"},
        {"role": "assistant", "text": "answer"},
    ]
    assert memory._client.list_events.call_args.kwargs["includePayloads"] is True


def test_memory_is_a_no_op_when_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "agentcore_memory_id", "")
    memory = AgentCoreMemory()
    memory._client = MagicMock()
    assert memory.store_turn("u", SESSION_ID, "user", "hi") is None
    assert memory.load_turns("u", SESSION_ID) == []
    assert memory.clear_session("u", SESSION_ID) == 0
    memory._client.assert_not_called()


def test_clear_session_deletes_every_page():
    memory = _memory()
    memory._client.list_events.side_effect = [
        {"events": [{"eventId": "a"}, {"eventId": "b"}], "nextToken": "t"},
        {"events": [{"eventId": "c"}]},
    ]
    assert memory.clear_session("user-1", SESSION_ID) == 3
    deleted = [c.kwargs["eventId"] for c in memory._client.delete_event.call_args_list]
    assert deleted == ["a", "b", "c"]


# --------------------------------------------------------------------------- #
# Gateway and request signing
# --------------------------------------------------------------------------- #

def test_gateway_requires_a_url(monkeypatch):
    monkeypatch.setattr(settings, "agentcore_gateway_url", "")
    gateway = AgentCoreGateway()
    assert not gateway.is_configured
    with pytest.raises(GatewayNotConfigured):
        gateway.mcp_client()


def test_gateway_client_is_an_mcp_client_with_sigv4(monkeypatch):
    import strands.tools.mcp as strands_mcp

    created = {}
    monkeypatch.setattr(strands_mcp, "MCPClient", lambda **kw: created.update(kw) or "client")
    url = "https://factor-gateway-abc.gateway.bedrock-agentcore.us-west-2.amazonaws.com/mcp"

    assert AgentCoreGateway(url, "us-west-2").mcp_client() == "client"
    assert created["url"] == url
    assert isinstance(created["auth_provider"], SigV4HttpxAuth)
    assert created["auth_provider"].service == "bedrock-agentcore"


def test_sigv4_auth_signs_the_request():
    session = boto3.Session(
        aws_access_key_id="AKIAEXAMPLE", aws_secret_access_key="secret", region_name="us-west-2",
    )
    auth = SigV4HttpxAuth(region_name="us-west-2", session=session)
    request = httpx.Request(
        "POST", "https://gw.example.amazonaws.com/mcp",
        content=b'{"jsonrpc": "2.0"}', headers={"content-type": "application/json"},
    )

    signed = next(auth.auth_flow(request))

    authorization = signed.headers["authorization"]
    assert authorization.startswith("AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/")
    assert "/us-west-2/bedrock-agentcore/aws4_request" in authorization
    assert "x-amz-date" in signed.headers


# --------------------------------------------------------------------------- #
# Runtime application
# --------------------------------------------------------------------------- #

def _usage(inp, out):
    return {"event": {"metadata": {"usage": {"inputTokens": inp, "outputTokens": out}}}}


def _tool_message(name, tool_input):
    return {"message": {"role": "assistant", "content": [
        {"toolUse": {"name": name, "toolUseId": "t1", "input": tool_input}},
    ]}}


class FakeAgent:
    def __init__(self, events):
        self.events = events
        self.prompt = None

    async def stream_async(self, prompt):
        self.prompt = prompt
        for event in self.events:
            yield event


async def _collect(payload, events, memory=None, gateway=None, captured=None):
    agent = FakeAgent(events)

    def factory(breaker, extra_tools, messages):
        if captured is not None:
            captured.update(breaker=breaker, extra_tools=extra_tools, messages=messages)
        return agent

    memory = memory or MagicMock(load_turns=MagicMock(return_value=[]))
    gateway = gateway or SimpleNamespace(is_configured=False)
    out = [e async for e in runtime_app.run_session(
        payload, SESSION_ID, agent_factory=factory, memory=memory, gateway=gateway,
    )]
    return out, agent, memory


async def test_run_session_streams_text_tools_and_result():
    captured = {}
    events, agent, memory = await _collect(
        {"prompt": "Review the NDA", "actor_id": "user-1"},
        [
            _tool_message("ingest_documents", {"file_paths": ["a.pdf"]}),
            _usage(1000, 200),
            {"data": "The NDA "},
            {"data": "is low risk."},
            _usage(1500, 100),
        ],
        captured=captured,
    )

    assert [e["type"] for e in events] == ["tool", "text", "text", "result"]
    result = events[-1]
    assert result["text"] == "The NDA is low risk."
    assert result["guardrail"]["input_tokens"] == 2500
    assert result["guardrail"]["output_tokens"] == 300
    assert result["guardrail"]["tripped"] is False
    assert agent.prompt == "Review the NDA"
    assert captured["breaker"] is not None
    assert [c.args[2:] for c in memory.store_turn.call_args_list] == [
        ("user", "Review the NDA"), ("assistant", "The NDA is low risk."),
    ]
    # The session's breaker is released when the turn ends.
    from factor.harness.guardrail import get_guardrail
    assert get_guardrail().session_status(SESSION_ID) is None


async def test_run_session_halts_when_the_budget_is_spent(monkeypatch):
    monkeypatch.setattr(settings, "guardrail_session_budget_usd", 0.001)
    events, _, memory = await _collect(
        {"prompt": "Analyze everything"},
        [_usage(1_000_000, 0), {"data": "never reached"}],
    )
    assert [e["type"] for e in events] == ["guardrail_halt"]
    assert events[0]["guardrail"]["reason"] == "budget_exceeded"
    memory.store_turn.assert_not_called()


async def test_run_session_halts_on_a_repeated_identical_tool_call(monkeypatch):
    monkeypatch.setattr(settings, "guardrail_loop_threshold", 3)
    repeated = _tool_message("fetch_deal_documents", {"deal_id": "deal_001"})
    events, _, _ = await _collect({"prompt": "go"}, [repeated] * 6)
    assert events[-1]["type"] == "guardrail_halt"
    assert events[-1]["guardrail"]["reason"] == "reasoning_loop"


async def test_distinct_tool_calls_are_not_a_loop(monkeypatch):
    monkeypatch.setattr(settings, "guardrail_loop_threshold", 3)
    calls = [_tool_message("fetch_deal_documents", {"deal_id": f"deal_{i:03d}"}) for i in range(8)]
    events, _, _ = await _collect({"prompt": "go"}, calls)
    assert events[-1]["type"] == "result"


async def test_run_session_resumes_from_memory_and_uses_gateway_tools():
    memory = MagicMock()
    memory.load_turns.return_value = [
        {"role": "user", "text": "What is the cap?"},
        {"role": "assistant", "text": "$500,000."},
    ]
    client = MagicMock()
    client.list_tools_sync.return_value = ["gateway-tool"]
    gateway = SimpleNamespace(is_configured=True, mcp_client=lambda: client)
    captured = {}

    events, _, _ = await _collect(
        {"prompt": "And the governing law?"}, [{"data": "Delaware."}],
        memory=memory, gateway=gateway, captured=captured,
    )

    assert events[-1]["type"] == "result"
    assert captured["extra_tools"] == ["gateway-tool"]
    assert captured["messages"] == [
        {"role": "user", "content": [{"text": "What is the cap?"}]},
        {"role": "assistant", "content": [{"text": "$500,000."}]},
    ]
    client.__enter__.assert_called_once()
    client.__exit__.assert_called_once()


async def test_run_session_continues_when_memory_and_gateway_fail():
    memory = MagicMock()
    memory.load_turns.side_effect = RuntimeError("memory down")
    memory.store_turn.side_effect = RuntimeError("memory down")

    def broken_client():
        raise RuntimeError("gateway down")

    gateway = SimpleNamespace(is_configured=True, mcp_client=broken_client)
    events, _, _ = await _collect({"prompt": "hi"}, [{"data": "ok"}], memory=memory,
                                  gateway=gateway)
    assert [e["type"] for e in events] == ["notice", "notice", "text", "result"]


async def test_run_session_reports_agent_failures_as_an_event():
    def factory(breaker, extra_tools, messages):
        raise RuntimeError("model unavailable: secret detail")

    events = [e async for e in runtime_app.run_session(
        {"prompt": "hi"}, SESSION_ID, agent_factory=factory,
        memory=MagicMock(load_turns=MagicMock(return_value=[])),
        gateway=SimpleNamespace(is_configured=False),
    )]
    assert [e["type"] for e in events] == ["error"]
    assert events[0]["message"] == "Agent run failed: RuntimeError"  # no internal detail


async def test_run_session_rejects_an_empty_request():
    events, _, _ = await _collect({}, [])
    assert events == [{"type": "error", "message": "Request needs a 'prompt' or a 'deal_id'."}]


def test_build_prompt_adds_deal_room_instructions():
    assert runtime_app.build_prompt({"prompt": " hi "}) == "hi"
    prompt = runtime_app.build_prompt({"deal_id": "deal_007", "prompt": "Focus on caps."})
    assert "deal_007" in prompt and "fetch_deal_documents" in prompt
    assert prompt.endswith("Focus on caps.")


def test_to_messages_produces_a_valid_converse_history():
    turns = [
        {"role": "assistant", "text": "orphan"},
        {"role": "user", "text": "q1"},
        {"role": "user", "text": "q1b"},
        {"role": "assistant", "text": "a1"},
        {"role": "user", "text": "unanswered"},
    ]
    assert runtime_app.to_messages(turns) == [
        {"role": "user", "content": [{"text": "q1"}, {"text": "q1b"}]},
        {"role": "assistant", "content": [{"text": "a1"}]},
    ]
    assert runtime_app.to_messages([]) == []


def test_runtime_container_contract_ping_and_invocations(monkeypatch):
    """AgentCore Runtime calls GET /ping and POST /invocations on port 8080."""
    monkeypatch.setattr(
        runtime_app, "_default_agent_factory",
        lambda breaker, extra_tools, messages: FakeAgent([{"data": "pong"}, _usage(10, 5)]),
    )
    monkeypatch.setattr(settings, "agentcore_memory_id", "")
    monkeypatch.setattr(settings, "agentcore_gateway_url", "")
    client = StarletteTestClient(runtime_app.app)

    assert client.get("/ping").status_code == 200

    response = client.post(
        "/invocations", json={"prompt": "ping?"},
        headers={"X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": SESSION_ID},
    )
    assert response.status_code == 200
    events = [parse_sse_line(line) for line in response.text.splitlines()]
    events = [e for e in events if e]
    assert [e["type"] for e in events] == ["text", "result"]
    assert events[-1]["session_id"] == SESSION_ID
    assert events[-1]["text"] == "pong"


# --------------------------------------------------------------------------- #
# S3 corpus tool
# --------------------------------------------------------------------------- #

def test_fetch_deal_documents_downloads_only_contracts(monkeypatch):
    from factor.tools import corpus

    client = MagicMock()
    client.get_paginator.return_value.paginate.return_value = [{"Contents": [
        {"Key": "corpus/deal_001/deal_001_doc_01_nda.pdf"},
        {"Key": "corpus/deal_001/deal_001_doc_01_nda.pdf.metadata.json"},
        {"Key": "corpus/deal_001/deal_001_doc_02_lease.docx"},
    ]}]
    monkeypatch.setattr(corpus, "_s3_client", lambda: client)
    monkeypatch.setattr(settings, "factor_s3_bucket", "bucket")

    result = corpus.fetch_deal_documents(deal_id="deal_001")

    assert result["count"] == 2
    assert [Path(p).name for p in result["file_paths"]] == [
        "deal_001_doc_01_nda.pdf", "deal_001_doc_02_lease.docx",
    ]
    paginate = client.get_paginator.return_value.paginate.call_args.kwargs
    assert paginate == {"Bucket": "bucket", "Prefix": "corpus/deal_001/"}
    assert client.download_file.call_count == 2


def test_fetch_deal_documents_rejects_path_traversal(monkeypatch):
    from factor.tools import corpus

    client = MagicMock()
    monkeypatch.setattr(corpus, "_s3_client", lambda: client)
    result = corpus.fetch_deal_documents(deal_id="../secrets")
    assert "error" in result and result["count"] == 0
    client.get_paginator.assert_not_called()


# --------------------------------------------------------------------------- #
# Gateway Lambda target
# --------------------------------------------------------------------------- #

@pytest.fixture
def corpus_handler(monkeypatch):
    monkeypatch.setenv("CORPUS_BUCKET", "bucket")
    monkeypatch.setenv("KNOWLEDGE_BASE_ID", "KB123")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    path = REPO_ROOT / "infra" / "lambda" / "corpus_tools" / "handler.py"
    spec = importlib.util.spec_from_file_location("corpus_tools_handler", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._s3 = MagicMock()
    module._kb = MagicMock()
    return module


def _lambda_context(tool_name):
    return SimpleNamespace(client_context=SimpleNamespace(
        custom={"bedrockAgentCoreToolName": tool_name},
    ))


def test_lambda_strips_the_target_prefix_and_lists_documents(corpus_handler):
    corpus_handler._s3.get_paginator.return_value.paginate.return_value = [{"Contents": [
        {"Key": "corpus/deal_001/a.pdf", "Size": 10},
        {"Key": "corpus/deal_001/a.pdf.metadata.json", "Size": 2},
    ]}]
    result = corpus_handler.handler(
        {"deal_id": "deal_001"}, _lambda_context("corpus-tools___list_deal_documents"),
    )
    assert result["count"] == 1
    assert result["documents"][0]["filename"] == "a.pdf"


def test_lambda_search_caps_top_k(corpus_handler):
    corpus_handler._kb.retrieve.return_value = {"retrievalResults": [
        {"content": {"text": "cap"}, "score": 0.9,
         "location": {"s3Location": {"uri": "s3://bucket/corpus/deal_001/a.pdf"}}},
    ]}
    result = corpus_handler.handler(
        {"query": "liability cap", "top_k": 999},
        _lambda_context("corpus-tools___search_contract_corpus"),
    )
    assert result["count"] == 1
    config = corpus_handler._kb.retrieve.call_args.kwargs["retrievalConfiguration"]
    assert config["vectorSearchConfiguration"]["numberOfResults"] == 20


def test_lambda_rejects_unknown_tools_and_bad_input(corpus_handler):
    assert "Unknown tool" in corpus_handler.handler({}, _lambda_context("corpus-tools___drop"))["error"]
    assert "Unknown tool" in corpus_handler.handler({}, SimpleNamespace())["error"]
    bad = corpus_handler.handler({"deal_id": "../x"}, _lambda_context("list_deal_documents"))
    assert "Invalid deal_id" in bad["error"]


# --------------------------------------------------------------------------- #
# API endpoints and deploy helper
# --------------------------------------------------------------------------- #

def test_agent_status_reports_configuration(monkeypatch):
    from factor.app import app

    monkeypatch.setattr(settings, "agentcore_runtime_arn", RUNTIME_ARN)
    monkeypatch.setattr(settings, "agentcore_memory_id", "")
    body = TestClient(app).get("/api/v1/agent/status").json()
    assert body["runtime_configured"] is True
    assert body["memory_configured"] is False


def test_agent_invoke_needs_a_configured_runtime(monkeypatch):
    from factor.app import app

    monkeypatch.setattr(settings, "agentcore_runtime_arn", "")
    assert TestClient(app).post("/api/v1/agent/invoke", json={"prompt": "hi"}).status_code == 503


def test_agent_invoke_streams_runtime_events(monkeypatch):
    from factor.app import app

    monkeypatch.setattr(settings, "agentcore_runtime_arn", RUNTIME_ARN)
    calls = {}

    def fake_stream(self, prompt, session_id=None, user_id="anonymous", deal_id=None):
        calls.update(prompt=prompt, deal_id=deal_id)
        yield {"type": "session", "session_id": SESSION_ID}
        yield {"type": "result", "text": "done"}

    monkeypatch.setattr(AgentCoreRuntime, "stream", fake_stream)
    client = TestClient(app)

    response = client.post("/api/v1/agent/invoke", json={"deal_id": "deal_001"})
    assert response.status_code == 200
    assert "event: session" in response.text and "event: result" in response.text
    assert calls == {"prompt": "", "deal_id": "deal_001"}

    assert client.post("/api/v1/agent/invoke", json={}).status_code == 400
    assert client.post("/api/v1/agent/invoke", json={"deal_id": "../x"}).status_code == 422


def test_deploy_script_maps_stack_outputs_to_settings():
    path = REPO_ROOT / "scripts" / "deploy_agentcore.py"
    spec = importlib.util.spec_from_file_location("deploy_agentcore", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["deploy_agentcore"] = module
    spec.loader.exec_module(module)

    env = module.env_from_outputs(
        {"RuntimeArn": RUNTIME_ARN, "MemoryId": "mem-1", "GatewayUrl": "https://gw/mcp"},
        {"BucketName": "factor-documents-123"},
    )
    assert env["AGENTCORE_RUNTIME_ARN"] == RUNTIME_ARN
    assert env["AGENTCORE_MEMORY_ID"] == "mem-1"
    assert env["AGENTCORE_GATEWAY_URL"] == "https://gw/mcp"
    assert env["FACTOR_S3_BUCKET"] == "factor-documents-123"
    # Every variable written must be a real setting, or it would be silently ignored.
    assert all(name.lower() in type(settings).model_fields for name in env)
    with pytest.raises(KeyError):
        module.env_from_outputs({"RuntimeArn": RUNTIME_ARN}, {})


# --------------------------------------------------------------------------- #
# End to end with a real Strands agent (scripted model, no AWS)
# --------------------------------------------------------------------------- #

async def test_run_session_with_a_real_strands_agent():
    """The guardrail must see real Strands usage and tool-call events."""
    from strands import Agent, tool
    from strands.models import Model

    class ScriptedModel(Model):
        def __init__(self):
            self.calls = 0

        def update_config(self, **config):
            pass

        def get_config(self):
            return {}

        async def structured_output(self, *args, **kwargs):
            if False:
                yield {}

        async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
            self.calls += 1
            yield {"messageStart": {"role": "assistant"}}
            if self.calls == 1:
                yield {"contentBlockStart": {"start": {"toolUse": {"name": "echo",
                                                                   "toolUseId": "t1"}}}}
                yield {"contentBlockDelta": {"delta": {"toolUse": {"input": '{"text": "hi"}'}}}}
                yield {"contentBlockStop": {}}
                yield {"messageStop": {"stopReason": "tool_use"}}
            else:
                yield {"contentBlockStart": {"start": {}}}
                yield {"contentBlockDelta": {"delta": {"text": "All done."}}}
                yield {"contentBlockStop": {}}
                yield {"messageStop": {"stopReason": "end_turn"}}
            yield {"metadata": {
                "usage": {"inputTokens": 100 * self.calls, "outputTokens": 10, "totalTokens": 0},
                "metrics": {"latencyMs": 1},
            }}

    @tool
    def echo(text: str) -> str:
        """Echo text."""
        return text

    def factory(breaker, extra_tools, messages):
        return Agent(model=ScriptedModel(), tools=[echo], callback_handler=None)

    events = [e async for e in runtime_app.run_session(
        {"prompt": "go"}, SESSION_ID, agent_factory=factory,
        memory=MagicMock(load_turns=MagicMock(return_value=[])),
        gateway=SimpleNamespace(is_configured=False),
    )]

    assert [e["type"] for e in events] == ["tool", "text", "result"]
    assert events[0]["name"] == "echo"
    guardrail = events[-1]["guardrail"]
    assert guardrail["input_tokens"] == 300   # 100 + 200 across two model calls
    assert guardrail["output_tokens"] == 20
    assert guardrail["steps"] == 3            # two model calls and one tool call
