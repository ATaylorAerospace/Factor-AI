#!/usr/bin/env python3
"""Upload a local contract corpus to S3 and sync the Bedrock Knowledge Base.

The Knowledge Bases (S3 Vectors and Aurora) are created by the FactorKnowledgeBase CDK
stack. This script only uploads files under the corpus prefix and starts an
ingestion job; it never creates a Knowledge Base or a vector store.

WARNING: the corpus is synthetic. Do not upload real contracts.

Prerequisites:
    cd infra && cdk deploy FactorStorage FactorAurora FactorKnowledgeBase
    export FACTOR_S3_BUCKET=<BucketName output>
    export BEDROCK_KNOWLEDGE_BASE_ID=<ActiveKnowledgeBaseId output>
    export BEDROCK_KB_DATA_SOURCE_ID=<ActiveDataSourceId output>
    (or the AuroraKnowledgeBaseId / AuroraDataSourceId pair to load the Aurora one)

Usage:
    python scripts/sync_corpus.py data/sample_docs [--no-ingest] [--wait]
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import boto3  # noqa: E402

from factor.aws.knowledge_base import BedrockKnowledgeBase  # noqa: E402
from factor.config import settings  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# Formats the Knowledge Base default parser reads without extra parsing charges.
CORPUS_EXTENSIONS = {".pdf", ".docx", ".doc", ".txt", ".md", ".html"}
TERMINAL_STATUSES = {"COMPLETE", "FAILED", "STOPPED"}


def find_corpus_files(source_dir: Path) -> list[Path]:
    """Return corpus files under ``source_dir``, plus their metadata sidecars."""
    files = []
    for path in sorted(source_dir.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix.lower() in CORPUS_EXTENSIONS or path.name.endswith(".metadata.json"):
            files.append(path)
    return files


def corpus_key(source_dir: Path, path: Path, prefix: str) -> str:
    """S3 key for a corpus file: ``<prefix>/<path relative to source_dir>``."""
    return f"{prefix.strip('/')}/{path.relative_to(source_dir).as_posix()}"


def upload_corpus(source_dir: Path, bucket: str, prefix: str, region: str) -> int:
    client = boto3.client("s3", region_name=region)
    files = find_corpus_files(source_dir)
    for path in files:
        key = corpus_key(source_dir, path, prefix)
        client.upload_file(str(path), bucket, key)
        logger.info("Uploaded s3://%s/%s", bucket, key)
    return len(files)


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync the contract corpus to the Knowledge Base")
    parser.add_argument("source_dir", type=Path, help="Local directory holding the corpus")
    parser.add_argument("--bucket", default=settings.factor_s3_bucket)
    parser.add_argument("--prefix", default=settings.factor_corpus_prefix)
    parser.add_argument("--region", default=settings.aws_region)
    parser.add_argument("--no-ingest", action="store_true", help="Upload only")
    parser.add_argument("--wait", action="store_true", help="Wait for ingestion to finish")
    parser.add_argument("--timeout", type=int, default=1800, help="Max seconds to wait")
    args = parser.parse_args()

    if not args.source_dir.is_dir():
        logger.error("Not a directory: %s", args.source_dir)
        return 1

    count = upload_corpus(args.source_dir, args.bucket, args.prefix, args.region)
    logger.info("Uploaded %d files to s3://%s/%s", count, args.bucket, args.prefix)
    if count == 0:
        logger.error("No corpus files found in %s", args.source_dir)
        return 1
    if args.no_ingest:
        return 0

    kb = BedrockKnowledgeBase(region_name=args.region)
    job = kb.start_ingestion()
    logger.info("Ingestion job %s started (%s)", job["job_id"], job["status"])

    deadline = time.monotonic() + args.timeout
    while args.wait and job["status"] not in TERMINAL_STATUSES:
        if time.monotonic() > deadline:
            logger.error("Timed out waiting for ingestion job %s", job["job_id"])
            return 1
        time.sleep(10)
        job = kb.get_ingestion_status(job["job_id"])
        logger.info("Ingestion %s: %s", job["status"], job.get("statistics", {}))

    if job["status"] == "FAILED":
        logger.error("Ingestion failed: %s", job.get("failure_reasons"))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
