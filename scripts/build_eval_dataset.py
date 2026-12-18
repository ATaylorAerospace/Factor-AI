#!/usr/bin/env python3
"""Build the golden question set for the scheduled hallucination evaluation.

The corpus specs (``data/corpus/specs``) are the answer key for the synthetic
contracts, so each question here has a known correct answer: which law governs
an agreement, what its liability cap is, and whether it contains a provision
that was deliberately left out. The last kind is the sharpest hallucination
probe, because the grounded answer is "it is not there".

Output is the JSON Lines format Bedrock RAG evaluation jobs read, one
``conversationTurns`` object per line. It is deterministic for a given spec
set. Like the specs it is an answer key, so it is written to a git-ignored
folder; generate the specs first with ``scripts/generate_corpus_specs.py``.

Usage:
    python scripts/build_eval_dataset.py [--max-prompts 120] [--upload]

``--upload`` copies the file to s3://$FACTOR_S3_BUCKET/evaluation/datasets/,
where the FactorEvaluation stack's scheduled job reads it.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

DEFAULT_SPECS_DIR = REPO_ROOT / "data" / "corpus" / "specs"
DEFAULT_OUTPUT = REPO_ROOT / "data" / "evaluation" / "golden_set.jsonl"
DEFAULT_MAX_PROMPTS = 120
# Bedrock accepts at most 1,000 prompts per evaluation dataset.
BEDROCK_MAX_PROMPTS = 1000

DOC_TYPE_LABELS = {
    "nda": "non-disclosure agreement",
    "lease": "lease agreement",
    "loan": "loan agreement",
    "merger": "merger agreement",
    "employment": "employment agreement",
    "license": "license agreement",
    "supply": "supply agreement",
}


def _turn(prompt: str, reference: str) -> dict:
    return {
        "conversationTurns": [
            {
                "prompt": {"content": [{"text": prompt}]},
                "referenceResponses": [{"content": [{"text": reference}]}],
            },
        ],
    }


def load_documents(specs_dir: Path) -> list[dict]:
    documents = []
    for path in sorted(specs_dir.glob("*.json")):
        deal = json.loads(path.read_text(encoding="utf-8"))
        documents.extend(deal.get("documents", []))
    return documents


def build_prompts(documents: list[dict]) -> list[dict]:
    """One to three questions per document that the spec answers unambiguously."""
    # A question names an agreement by its type and parties. Where two
    # documents share both, that description is ambiguous, so they are skipped.
    identity = Counter((d["doc_type"], tuple(sorted(d["parties"]))) for d in documents)

    prompts = []
    for doc in documents:
        if identity[(doc["doc_type"], tuple(sorted(doc["parties"])))] != 1:
            continue
        label = DOC_TYPE_LABELS.get(doc["doc_type"], f"{doc['doc_type']} agreement")
        first, second = doc["parties"]
        agreement = f"the {label} between {first} and {second}"

        if doc.get("governing_law"):
            prompts.append(_turn(
                f"Which jurisdiction's law governs {agreement}?",
                f"{agreement[0].upper()}{agreement[1:]} is governed by the laws of "
                f"{doc['governing_law']}.",
            ))
        if doc.get("liability_cap"):
            prompts.append(_turn(
                f"What is the cap on liability in {agreement}?",
                f"Liability under {agreement} is capped at {doc['liability_cap']}.",
            ))
        for provision in doc.get("provisions_missing", []):
            name = provision.replace("_", " ")
            prompts.append(_turn(
                f"Does {agreement} contain a {name} clause? If so, summarize it.",
                f"No. {agreement[0].upper()}{agreement[1:]} does not contain a {name} clause.",
            ))
    return prompts


def sample_evenly(prompts: list[dict], limit: int) -> list[dict]:
    """Pick ``limit`` prompts spread across the whole list (so every deal room is covered)."""
    if limit <= 0 or len(prompts) <= limit:
        return prompts
    step = len(prompts) / limit
    return [prompts[int(i * step)] for i in range(limit)]


def write_dataset(prompts: list[dict], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="\n") as handle:
        for prompt in prompts:
            handle.write(json.dumps(prompt, ensure_ascii=False) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the hallucination-evaluation golden set")
    parser.add_argument("--specs-dir", type=Path, default=DEFAULT_SPECS_DIR)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--max-prompts", type=int, default=DEFAULT_MAX_PROMPTS,
        help="Cap on prompts per run; each one is a generator call plus judge calls",
    )
    parser.add_argument("--upload", action="store_true", help="Also upload the file to S3")
    parser.add_argument("--bucket", default=None, help="Defaults to FACTOR_S3_BUCKET")
    parser.add_argument("--key", default=None, help="Defaults to FACTOR_EVAL_DATASET_KEY")
    args = parser.parse_args()

    if not 1 <= args.max_prompts <= BEDROCK_MAX_PROMPTS:
        parser.error(f"--max-prompts must be between 1 and {BEDROCK_MAX_PROMPTS}")

    prompts = sample_evenly(build_prompts(load_documents(args.specs_dir)), args.max_prompts)
    if not prompts:
        print(
            f"No prompts could be built from {args.specs_dir}. "
            "Generate specs first: python scripts/generate_corpus_specs.py",
            file=sys.stderr,
        )
        return 1
    write_dataset(prompts, args.out)
    print(f"Wrote {len(prompts)} prompts to {args.out}")

    if args.upload:
        import boto3

        from factor.config import settings

        bucket = args.bucket or settings.factor_s3_bucket
        key = args.key or settings.factor_eval_dataset_key
        boto3.client("s3", region_name=settings.aws_region).upload_file(str(args.out), bucket, key)
        print(f"Uploaded to s3://{bucket}/{key}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
