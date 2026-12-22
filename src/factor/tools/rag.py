"""RAG tools — search the synthetic legal knowledge base and the contract corpus."""

from __future__ import annotations

import logging

from strands import tool

logger = logging.getLogger(__name__)


@tool
def search_synthetic_knowledge(query: str, domain: str | None = None, top_k: int = 5) -> list[dict]:
    """Search the SYNTHETIC legal knowledge base.

    WARNING: ALL results including citations are synthetically generated
    and NOT legally accurate. This dataset exists for research purposes only.

    Args:
        query: Search query string.
        domain: Optional legal domain filter (one of 13 domains).
        top_k: Number of results to return.

    Returns:
        List of result dictionaries with synthetic content and metadata.
    """
    try:
        from factor.knowledge.vectorstore import query as vector_query

        hits = [
            {
                "content": hit["content"],
                "legal_domain": (hit["metadata"] or {}).get("legal_domain", "unknown"),
                "source": "Taylor658/synthetic-legal",
                "is_synthetic": True,
                "disclaimer": (
                    "ALL content including citations is synthetically generated "
                    "and NOT legally accurate."
                ),
                "score": hit["distance"],
                "id": hit["id"],
            }
            for hit in vector_query(query, n_results=min(top_k, 20), domain_filter=domain)
        ]

        logger.info(
            "Knowledge search: query=%r, domain=%s, results=%d",
            query[:50], domain, len(hits),
        )
        return hits

    except Exception as e:
        logger.warning("Knowledge base not available: %s", e)
        return [{
            "content": "Knowledge base not initialized. Run scripts/seed_knowledge_base.py first.",
            "is_synthetic": True,
            "error": str(e),
        }]


@tool
def search_contract_corpus(query: str, top_k: int | None = None) -> list[dict]:
    """Search the SYNTHETIC contract corpus through the Bedrock Knowledge Base.

    Uses the managed Bedrock path: contracts in S3 are parsed (including the
    content of images), embedded with Titan Text Embeddings V2, and indexed in
    the configured vector store. Use this for
    questions that span a deal room, such as "which agreements lack a cure
    period?". WARNING: every contract in the corpus is synthetically generated.

    Args:
        query: Natural-language search query.
        top_k: Number of passages to request; fewer may come back, because
            passages from the same section are merged. Defaults to the
            configured number.

    Returns:
        List of passages with content, relevance score, source document URI,
        and the locations of any related images.
    """
    try:
        from factor.aws.knowledge_base import BedrockKnowledgeBase

        hits = BedrockKnowledgeBase().retrieve(query=query, top_k=top_k)
    except Exception as e:
        logger.warning("Contract Knowledge Base not available: %s", e)
        return [{
            "content": (
                "Contract Knowledge Base not available. Deploy the FactorKnowledgeBase "
                "stack, set BEDROCK_KNOWLEDGE_BASE_ID, and run scripts/sync_corpus.py."
            ),
            "is_synthetic": True,
            "error": str(e),
        }]

    return [
        {
            **hit,
            "source": "Bedrock Knowledge Base",
            "is_synthetic": True,
            "disclaimer": "All contracts in this corpus are synthetically generated.",
        }
        for hit in hits
    ]
