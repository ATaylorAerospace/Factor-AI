#!/usr/bin/env python3
"""Verify the Aurora knowledge base after deploying and ingesting.

Runs the acceptance checks and prints the evidence for each. It reads stack
outputs, queries the table through the RDS Data API, and calls Retrieve. It
changes nothing and deletes nothing.

    cd infra && cdk deploy FactorStorage FactorAurora FactorKnowledgeBase
    python scripts/sync_corpus.py <corpus folder> --wait      # with the Aurora IDs exported
    python scripts/verify_knowledge_base.py \\
        --text-query "What is the liability cap in the master services agreement?" \\
        --text-source deal_001_doc_02 \\
        --image-query "Which entity sits at the top of the post-closing structure chart?" \\
        --image-source deal_001_doc_04

``--*-source`` is a substring expected in the returned source URI. Pick the
image query so its answer appears only inside an image: if the parser failed on
a file, Bedrock falls back to text-only parsing, ingestion still succeeds, and
this is the check that catches it.

The pause checks wait for the cluster to go idle, so the whole run takes at
least the auto-pause period (pass --skip-pause to leave them out).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

import boto3  # noqa: E402

from factor.aws.knowledge_base import BedrockKnowledgeBase  # noqa: E402

CHARS_PER_TOKEN = 4  # rough English average, enough to tell 300 tokens from 1500
results: list[tuple[str, bool | None, str]] = []


def record(name: str, passed: bool | None, evidence: str) -> None:
    results.append((name, passed, evidence))
    mark = {True: "PASS", False: "FAIL", None: "SKIP"}[passed]
    print(f"[{mark}] {name}\n       {evidence}")


def outputs(cloudformation, stack: str) -> dict[str, str]:
    described = cloudformation.describe_stacks(StackName=stack)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in described.get("Outputs", [])}


def sql(rds_data, cluster_arn, secret_arn, database, statement):
    for _ in range(12):
        try:
            return rds_data.execute_statement(
                resourceArn=cluster_arn, secretArn=secret_arn, database=database, sql=statement,
            )["records"]
        except rds_data.exceptions.DatabaseResumingException:
            time.sleep(10)
    raise TimeoutError("Aurora did not resume")


def current_capacity(cloudwatch, cluster_id: str) -> float | None:
    now = datetime.now(timezone.utc)
    points = cloudwatch.get_metric_statistics(
        Namespace="AWS/RDS", MetricName="ServerlessDatabaseCapacity",
        Dimensions=[{"Name": "DBClusterIdentifier", "Value": cluster_id}],
        StartTime=now - timedelta(minutes=5), EndTime=now, Period=60, Statistics=["Maximum"],
    )["Datapoints"]
    return max(points, key=lambda p: p["Timestamp"])["Maximum"] if points else None


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify the Aurora knowledge base")
    parser.add_argument("--region", default="us-west-2")
    parser.add_argument("--text-query", required=True)
    parser.add_argument("--text-source", required=True)
    parser.add_argument("--image-query", required=True)
    parser.add_argument("--image-source", required=True)
    parser.add_argument("--skip-pause", action="store_true")
    parser.add_argument("--pause-wait-seconds", type=int, default=900)
    args = parser.parse_args()

    session = boto3.Session(region_name=args.region)
    cloudformation = session.client("cloudformation")
    aurora = outputs(cloudformation, "FactorAurora")
    kb_out = outputs(cloudformation, "FactorKnowledgeBase")
    context = json.loads((REPO_ROOT / "infra" / "cdk.json").read_text())["context"]
    table, dimension = context["aurora_table_name"], int(context["kb_embedding_dimension"])
    parent_tokens, child_tokens = context["kb_parent_chunk_tokens"], context["kb_child_chunk_tokens"]

    rds_data = session.client("rds-data")
    db = (aurora["ClusterArn"], aurora["BedrockUserSecretArn"], aurora["DatabaseName"])
    kb = BedrockKnowledgeBase(
        knowledge_base_id=kb_out["AuroraKnowledgeBaseId"],
        data_source_id=kb_out["AuroraDataSourceId"], region_name=args.region,
    )

    # 1. Rows exist and vectors have the embedding model's dimension.
    rows = sql(rds_data, *db, f"SELECT count(*), min(vector_dims(embedding)), "
                              f"max(vector_dims(embedding)) FROM {table}")[0]
    count, low, high = (list(v.values())[0] for v in rows)
    record("Table has rows and vectors match the embedding dimension",
           bool(count) and low == high == dimension,
           f"{count} rows; vector dimensions min={low} max={high}; expected {dimension}")

    # 2-3. Text and image answers come back from the right document.
    for label, query, expected in (
        ("Text", args.text_query, args.text_source),
        ("Image-only", args.image_query, args.image_source),
    ):
        hits = kb.retrieve(query)
        sources = [h["source_uri"] for h in hits]
        found = [h for h in hits if expected in h["source_uri"]]
        detail = f"{len(hits)} results; top sources: {sources[:3]}"
        if found:
            detail += f"; matched content type {found[0]['content_type']}, images {found[0]['image_uris']}"
        record(f"{label} query returns the correct source", bool(found), detail)

    # 4. Extracted images exist in the multimodal bucket.
    listing = session.client("s3").list_objects_v2(
        Bucket=kb_out["MultimodalBucketName"], MaxKeys=1000,
    )
    keys = [o["Key"] for o in listing.get("Contents", [])]
    record("Extracted images exist in the multimodal storage bucket", bool(keys),
           f"{len(keys)}{'+' if listing.get('IsTruncated') else ''} objects; e.g. {keys[:2]}")

    # 5. Returned chunks are parents, not ~300-token children.
    lengths = sorted(len(h["content"]) // CHARS_PER_TOKEN for h in kb.retrieve(args.text_query))
    largest = lengths[-1] if lengths else 0
    record("Returned chunks are parent sized", largest > child_tokens * 1.5,
           f"approx. tokens per result: {lengths} (child {child_tokens}, parent up to {parent_tokens})")

    # 6-7. The cluster pauses when idle, and the first query afterwards succeeds.
    if args.skip_pause:
        record("Cluster drops to 0 ACU after the idle period", None, "skipped (--skip-pause)")
        record("First query after a pause succeeds through the retry logic", None, "skipped")
    else:
        cloudwatch = session.client("cloudwatch")
        cluster_id = aurora["ClusterIdentifier"]
        deadline = time.monotonic() + args.pause_wait_seconds
        capacity = current_capacity(cloudwatch, cluster_id)
        print(f"Waiting up to {args.pause_wait_seconds}s for the cluster to pause...")
        while capacity != 0 and time.monotonic() < deadline:
            time.sleep(60)  # CloudWatch only; nothing here connects to the database
            capacity = current_capacity(cloudwatch, cluster_id)
        record("Cluster drops to 0 ACU after the idle period", capacity == 0,
               f"ServerlessDatabaseCapacity = {capacity}")
        if capacity == 0:
            started = time.monotonic()
            try:
                hits = kb.retrieve(args.text_query)
                record("First query after a pause succeeds through the retry logic", True,
                       f"{len(hits)} results after {time.monotonic() - started:.1f}s")
            except Exception as error:
                record("First query after a pause succeeds through the retry logic", False,
                       f"{type(error).__name__}: {error}")
        else:
            record("First query after a pause succeeds through the retry logic", None,
                   "skipped: the cluster did not pause")

    failed = [name for name, passed, _ in results if passed is False]
    print(f"\n{sum(1 for _, p, _ in results if p)} passed, {len(failed)} failed, "
          f"{sum(1 for _, p, _ in results if p is None)} skipped")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
