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
import re

import boto3

BUCKET = os.environ["CORPUS_BUCKET"]
CORPUS_PREFIX = os.environ.get("CORPUS_PREFIX", "corpus/").strip("/")
KNOWLEDGE_BASE_ID = os.environ.get("KNOWLEDGE_BASE_ID", "")

DEAL_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TOOL_NAME_DELIMITER = "___"
MAX_RESULTS = 20

_s3 = boto3.client("s3")
_kb = boto3.client("bedrock-agent-runtime")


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

    top_k = max(1, min(int(event.get("top_k", 5)), MAX_RESULTS))
    response = _kb.retrieve(
        knowledgeBaseId=KNOWLEDGE_BASE_ID,
        retrievalQuery={"text": query},
        retrievalConfiguration={"vectorSearchConfiguration": {"numberOfResults": top_k}},
    )
    passages = [
        {
            "content": result.get("content", {}).get("text", ""),
            "score": result.get("score"),
            "source_uri": result.get("location", {}).get("s3Location", {}).get("uri", ""),
        }
        for result in response.get("retrievalResults", [])
    ]
    return {"query": query, "passages": passages, "count": len(passages), "is_synthetic": True}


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
