"""Amazon Bedrock Knowledge Base client — managed RAG over the contract corpus.

The Knowledge Base is provisioned by ``infra/stacks/knowledge_base_stack.py``
with Amazon S3 Vectors as its vector store. This module only queries it and
triggers ingestion; it never creates a Knowledge Base, so it cannot cause one
to be created with a different (for example OpenSearch) vector store.
"""

from __future__ import annotations

import logging

import boto3

from factor.config import settings

logger = logging.getLogger(__name__)

MAX_RESULTS = 20


class KnowledgeBaseNotConfigured(RuntimeError):
    """Raised when the Knowledge Base IDs are missing from settings."""


class BedrockKnowledgeBase:
    """Query and sync the Bedrock Knowledge Base that indexes the contract corpus."""

    def __init__(
        self,
        knowledge_base_id: str | None = None,
        data_source_id: str | None = None,
        region_name: str | None = None,
    ):
        self.knowledge_base_id = knowledge_base_id or settings.bedrock_knowledge_base_id
        self.data_source_id = data_source_id or settings.bedrock_kb_data_source_id
        self.region_name = region_name or settings.aws_region
        self._runtime_client = None
        self._agent_client = None

    @property
    def is_configured(self) -> bool:
        return bool(self.knowledge_base_id)

    @property
    def runtime_client(self):
        if self._runtime_client is None:
            self._runtime_client = boto3.client(
                "bedrock-agent-runtime", region_name=self.region_name
            )
        return self._runtime_client

    @property
    def agent_client(self):
        if self._agent_client is None:
            self._agent_client = boto3.client("bedrock-agent", region_name=self.region_name)
        return self._agent_client

    def retrieve(self, query: str, top_k: int = 5) -> list[dict]:
        """Semantic search over the contract corpus.

        Args:
            query: Natural-language query.
            top_k: Number of chunks to return (capped at 20).

        Returns:
            List of hits with chunk text, relevance score, and source S3 URI.
        """
        if not self.is_configured:
            raise KnowledgeBaseNotConfigured(
                "BEDROCK_KNOWLEDGE_BASE_ID is not set. Deploy the FactorKnowledgeBase "
                "stack and copy its KnowledgeBaseId output into the environment."
            )

        response = self.runtime_client.retrieve(
            knowledgeBaseId=self.knowledge_base_id,
            retrievalQuery={"text": query},
            retrievalConfiguration={
                "vectorSearchConfiguration": {
                    "numberOfResults": max(1, min(top_k, MAX_RESULTS)),
                },
            },
        )

        hits = []
        for result in response.get("retrievalResults", []):
            location = result.get("location", {})
            hits.append({
                "content": result.get("content", {}).get("text", ""),
                "score": result.get("score"),
                "source_uri": location.get("s3Location", {}).get("uri", ""),
                "metadata": result.get("metadata", {}),
            })

        logger.info(
            "Knowledge Base retrieve: kb=%s query=%r results=%d",
            self.knowledge_base_id, query[:50], len(hits),
        )
        return hits

    def start_ingestion(self) -> dict:
        """Start an ingestion job so the Knowledge Base re-syncs with the S3 corpus.

        Returns:
            Dict with the ingestion job ID and its initial status.
        """
        if not self.knowledge_base_id or not self.data_source_id:
            raise KnowledgeBaseNotConfigured(
                "BEDROCK_KNOWLEDGE_BASE_ID and BEDROCK_KB_DATA_SOURCE_ID must both be set."
            )

        response = self.agent_client.start_ingestion_job(
            knowledgeBaseId=self.knowledge_base_id,
            dataSourceId=self.data_source_id,
        )
        job = response.get("ingestionJob", {})
        logger.info("Started ingestion job %s", job.get("ingestionJobId"))
        return {"job_id": job.get("ingestionJobId", ""), "status": job.get("status", "")}

    def get_ingestion_status(self, job_id: str) -> dict:
        """Get the status and document statistics of an ingestion job."""
        response = self.agent_client.get_ingestion_job(
            knowledgeBaseId=self.knowledge_base_id,
            dataSourceId=self.data_source_id,
            ingestionJobId=job_id,
        )
        job = response.get("ingestionJob", {})
        return {
            "job_id": job.get("ingestionJobId", job_id),
            "status": job.get("status", ""),
            "statistics": job.get("statistics", {}),
            "failure_reasons": job.get("failureReasons", []),
        }
