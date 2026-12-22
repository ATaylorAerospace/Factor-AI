"""Corpus tools — pull a deal room's contracts from the S3 corpus."""

from __future__ import annotations

import logging
import re
import tempfile
from pathlib import Path

import boto3
from strands import tool

from factor.config import settings

logger = logging.getLogger(__name__)

DEAL_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".doc", ".txt"}


def _s3_client():
    return boto3.client("s3", region_name=settings.aws_region)


@tool
def fetch_deal_documents(deal_id: str) -> dict:
    """Download every contract in a deal room from the S3 corpus.

    Call this first when asked to analyze a deal room by ID, then pass the
    returned file paths to ingest_documents. WARNING: the corpus is synthetic.

    Args:
        deal_id: Deal room identifier, for example "deal_001".

    Returns:
        Dictionary with the local file paths of the downloaded documents.
    """
    if not DEAL_ID_PATTERN.match(deal_id):
        return {"error": f"Invalid deal_id: {deal_id!r}", "file_paths": [], "count": 0}

    bucket = settings.factor_s3_bucket
    prefix = f"{settings.factor_corpus_prefix.strip('/')}/{deal_id}/"
    client = _s3_client()

    keys: list[str] = []
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            if Path(obj["Key"]).suffix.lower() in DOCUMENT_EXTENSIONS:
                keys.append(obj["Key"])
    keys = sorted(keys)[: settings.factor_max_batch_size]

    if not keys:
        return {
            "error": f"No documents found for deal room {deal_id}",
            "file_paths": [],
            "count": 0,
        }

    target_dir = Path(tempfile.mkdtemp(prefix=f"factor-{deal_id}-"))
    file_paths = []
    for key in keys:
        local_path = target_dir / Path(key).name
        client.download_file(bucket, key, str(local_path))
        file_paths.append(str(local_path))

    logger.info("Fetched %d documents for deal room %s", len(file_paths), deal_id)
    return {
        "deal_id": deal_id,
        "file_paths": file_paths,
        "count": len(file_paths),
        "is_synthetic": True,
    }
