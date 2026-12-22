"""Amazon Bedrock Knowledge Base client — managed RAG over the contract corpus.

The knowledge bases are provisioned by ``infra/stacks/knowledge_base_stack.py``
(Amazon S3 Vectors, and Aurora PostgreSQL with pgvector). This module only
queries one and triggers ingestion; which one is decided by the configured IDs.
It never creates a knowledge base, so it cannot cause one to be created with a
different vector store.

The Aurora cluster pauses when idle, so every call here is retried while it
resumes. Nothing in this module holds a connection or polls the database:
doing so would stop it from pausing.
"""

from __future__ import annotations

import logging

import boto3
from botocore.config import Config

from factor.aws.retry import call_with_retry
from factor.config import settings

logger = logging.getLogger(__name__)

MAX_RESULTS = 20
# One request may wait for a resuming database; our own retry loop handles the
# rest, so botocore's built-in retries are kept to a single attempt.
CLIENT_CONFIG = Config(
    connect_timeout=10, read_timeout=60, retries={"max_attempts": 1, "mode": "standard"},
)


class KnowledgeBaseNotConfigured(RuntimeError):
    """Raised when the Knowledge Base IDs are missing from settings."""


class BedrockKnowledgeBase:
    """Query and sync the Bedrock Knowledge Base that indexes the contract corpus."""

    def __init__(
        self,
        knowledge_base_id: str | None = None,
        data_source_id: str | None = None,
        region_name: str | None = None,
        retry_budget_seconds: float | None = None,
    ):
        self.knowledge_base_id = knowledge_base_id or settings.bedrock_knowledge_base_id
        self.data_source_id = data_source_id or settings.bedrock_kb_data_source_id
        self.region_name = region_name or settings.aws_region
        self.retry_budget_seconds = (
            settings.bedrock_kb_retry_budget_seconds
            if retry_budget_seconds is None else retry_budget_seconds
        )
        self._runtime_client = None
        self._agent_client = None

    @property
    def is_configured(self) -> bool:
        return bool(self.knowledge_base_id)

    @property
    def runtime_client(self):
        if self._runtime_client is None:
            self._runtime_client = boto3.client(
                "bedrock-agent-runtime", region_name=self.region_name, config=CLIENT_CONFIG,
            )
        return self._runtime_client

    @property
    def agent_client(self):
        if self._agent_client is None:
            self._agent_client = boto3.client(
                "bedrock-agent", region_name=self.region_name, config=CLIENT_CONFIG,
            )
        return self._agent_client

    def _retry(self, operation, description: str):
        return call_with_retry(
            operation, budget_seconds=self.retry_budget_seconds, description=description,
        )

    def retrieve(
        self,
        query: str,
        top_k: int | None = None,
        search_type: str | None = None,
    ) -> list[dict]:
        """Search the contract corpus.

        Args:
            query: Natural-language query.
            top_k: Results to request (capped at 20). Defaults to the configured
                ``bedrock_kb_number_of_results``.
            search_type: ``"HYBRID"`` or ``"SEMANTIC"`` to override the search
                type; defaults to the configured value (unset lets Bedrock choose).

        Returns:
            List of hits with chunk text, relevance score, source S3 URI and, for
            content parsed from images, the related image locations. The list can
            be shorter than ``top_k``: with hierarchical chunking, child chunks
            that share a parent are returned once, as the parent.
        """
        if not self.is_configured:
            raise KnowledgeBaseNotConfigured(
                "BEDROCK_KNOWLEDGE_BASE_ID is not set. Deploy the FactorKnowledgeBase "
                "stack and copy its ActiveKnowledgeBaseId output into the environment."
            )

        requested = top_k if top_k is not None else settings.bedrock_kb_number_of_results
        vector_search = {"numberOfResults": max(1, min(int(requested), MAX_RESULTS))}
        search_type = settings.bedrock_kb_search_type if search_type is None else search_type
        if search_type:
            vector_search["overrideSearchType"] = search_type

        response = self._retry(
            lambda: self.runtime_client.retrieve(
                knowledgeBaseId=self.knowledge_base_id,
                retrievalQuery={"text": query},
                retrievalConfiguration={"vectorSearchConfiguration": vector_search},
            ),
            "Knowledge Base retrieve",
        )

        hits = [parse_result(result) for result in response.get("retrievalResults", [])]
        logger.info(
            "Knowledge Base retrieve: kb=%s query=%r requested=%d returned=%d",
            self.knowledge_base_id, query[:50], vector_search["numberOfResults"], len(hits),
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

        response = self._retry(
            lambda: self.agent_client.start_ingestion_job(
                knowledgeBaseId=self.knowledge_base_id,
                dataSourceId=self.data_source_id,
            ),
            "Knowledge Base start ingestion",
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


def parse_result(result: dict) -> dict:
    """Flatten one Retrieve result, keeping references to images.

    Text results carry their text; results parsed from an image carry a
    description as text and point at the extracted image in the multimodal
    storage bucket. Any other S3 location in the result's metadata is returned
    in ``image_uris`` so a caller can show the image next to its source.
    """
    content = result.get("content", {})
    metadata = result.get("metadata", {}) or {}
    source_uri = result.get("location", {}).get("s3Location", {}).get("uri", "")
    image_uris = sorted({
        value for value in metadata.values()
        if isinstance(value, str) and value.startswith("s3://") and value != source_uri
    })
    return {
        "content": content.get("text", ""),
        "content_type": content.get("type", "TEXT"),
        "score": result.get("score"),
        "source_uri": source_uri,
        "image_uris": image_uris,
        "metadata": metadata,
    }
