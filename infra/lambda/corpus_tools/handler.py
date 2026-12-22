"""Lambda target for the Factor AgentCore Gateway: corpus tools.

AgentCore Gateway invokes this function once per tool call. The tool's
arguments are the event, and the tool name arrives in the client context as
``<target-name>___<tool-name>``.

Tools:
    list_deal_documents     List the contracts in a deal room of the S3 corpus.
    search_contract_corpus  Semantic search over the corpus (Bedrock Knowledge Base).

WARNING: the corpus is synthetic.
"""

import json
import os
import random
import re
import time

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

BUCKET = os.environ["CORPUS_BUCKET"]
CORPUS_PREFIX = os.environ.get("CORPUS_PREFIX", "corpus/").strip("/")
KNOWLEDGE_BASE_ID = os.environ.get("KNOWLEDGE_BASE_ID", "")

DEAL_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TOOL_NAME_DELIMITER = "___"
MAX_RESULTS = 20
# Set by the CDK stack from infra/cdk.json; the fallbacks only apply to a local run.
DEFAULT_RESULTS = int(os.environ.get("KB_NUMBER_OF_RESULTS", "15"))
SEARCH_TYPE = os.environ.get("KB_SEARCH_TYPE", "")
RETRY_BUDGET_SECONDS = float(os.environ.get("KB_RETRY_BUDGET_SECONDS", "75"))

# The Aurora knowledge base pauses when idle; the first query afterwards can fail
# while it resumes, so retrieval is retried with backoff and jitter.
RETRYABLE_CODES = {
    "ThrottlingException", "ServiceUnavailableException", "InternalServerException",
    "DependencyFailedException", "BadGatewayException", "DatabaseResumingException",
}
RESUMING_HINTS = ("resum", "auto-pause", "autopause", "paused")

_s3 = boto3.client("s3")
_kb = boto3.client(
    "bedrock-agent-runtime",
    config=Config(connect_timeout=10, read_timeout=60, retries={"max_attempts": 1}),
)


def is_retryable(error):
    if isinstance(error, ClientError):
        details = error.response.get("Error", {})
        message = str(details.get("Message", "")).lower()
        return details.get("Code") in RETRYABLE_CODES or any(h in message for h in RESUMING_HINTS)
    return isinstance(error, BotoCoreError)  # timeouts and connection errors


def call_with_retry(operation, budget_seconds=None, sleep=time.sleep, clock=time.monotonic):
    budget_seconds = RETRY_BUDGET_SECONDS if budget_seconds is None else budget_seconds
    deadline = clock() + budget_seconds
    attempt = 0
    while True:
        try:
            return operation()
        except Exception as error:
            if not is_retryable(error):
                raise
            attempt += 1
            ceiling = min(15.0, 2.0 ** (attempt - 1))
            delay = random.uniform(ceiling / 2, ceiling)
            if clock() + delay > deadline:
                raise
            sleep(delay)


def list_deal_documents(event):
    deal_id = str(event.get("deal_id", ""))
    if not DEAL_ID_PATTERN.match(deal_id):
        return {"error": f"Invalid deal_id: {deal_id!r}"}

    prefix = f"{CORPUS_PREFIX}/{deal_id}/"
    documents = []
    for page in _s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix):
        for obj in page.get("Contents", []):
            name = obj["Key"].rsplit("/", 1)[-1]
            if name and not name.endswith(".metadata.json"):
                documents.append({"filename": name, "key": obj["Key"], "size": obj["Size"]})

    return {"deal_id": deal_id, "documents": documents, "count": len(documents),
            "is_synthetic": True}


def search_contract_corpus(event):
    query = str(event.get("query", "")).strip()
    if not query:
        return {"error": "query is required"}
    if not KNOWLEDGE_BASE_ID:
        return {"error": "Knowledge Base is not configured"}

    top_k = max(1, min(int(event.get("top_k") or DEFAULT_RESULTS), MAX_RESULTS))
    vector_search = {"numberOfResults": top_k}
    if SEARCH_TYPE:
        vector_search["overrideSearchType"] = SEARCH_TYPE
    response = call_with_retry(lambda: _kb.retrieve(
        knowledgeBaseId=KNOWLEDGE_BASE_ID,
        retrievalQuery={"text": query},
        retrievalConfiguration={"vectorSearchConfiguration": vector_search},
    ))
    passages = [passage_from(result) for result in response.get("retrievalResults", [])]
    # With hierarchical chunking, passages that share a parent section are merged,
    # so count can be lower than requested.
    return {"query": query, "passages": passages, "count": len(passages),
            "requested": top_k, "is_synthetic": True}


def passage_from(result):
    content = result.get("content", {})
    metadata = result.get("metadata", {}) or {}
    source_uri = result.get("location", {}).get("s3Location", {}).get("uri", "")
    return {
        "content": content.get("text", ""),
        "content_type": content.get("type", "TEXT"),
        "score": result.get("score"),
        "source_uri": source_uri,
        # Images the parser extracted, stored in the multimodal bucket.
        "image_uris": sorted({
            v for v in metadata.values()
            if isinstance(v, str) and v.startswith("s3://") and v != source_uri
        }),
    }


TOOLS = {
    "list_deal_documents": list_deal_documents,
    "search_contract_corpus": search_contract_corpus,
}


def tool_name_from_context(context):
    """Return the bare tool name, without the Gateway's target-name prefix."""
    custom = getattr(getattr(context, "client_context", None), "custom", None) or {}
    full_name = custom.get("bedrockAgentCoreToolName", "")
    return full_name.split(TOOL_NAME_DELIMITER, 1)[-1]


def handler(event, context):
    name = tool_name_from_context(context)
    tool = TOOLS.get(name)
    if tool is None:
        return {"error": f"Unknown tool: {name!r}"}
    try:
        return tool(event or {})
    except Exception as exc:  # return the failure to the agent rather than a 500
        return {"error": f"{type(exc).__name__}: {exc}"}


if __name__ == "__main__":  # pragma: no cover
    print(json.dumps(sorted(TOOLS)))
