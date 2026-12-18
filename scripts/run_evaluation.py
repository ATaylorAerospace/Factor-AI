#!/usr/bin/env python3
"""Start a hallucination evaluation job on demand, or collect finished ones.

By default the FactorEvaluation stack does not schedule evaluation jobs, so
they cost nothing until someone runs this. It invokes the deployed monitor
function, which starts the Bedrock evaluation job. Results are collected,
logged, and alerted on automatically within 30 minutes of the job finishing;
``--collect`` does that step immediately instead.

Usage:
    python scripts/run_evaluation.py              # start a job
    python scripts/run_evaluation.py --collect    # process finished jobs now
"""

from __future__ import annotations

import argparse
import json
import sys

import boto3

DEFAULT_FUNCTION_NAME = "factor-hallucination-monitor"


def invoke(action: str, function_name: str, region: str | None, client=None) -> dict:
    """Invoke the monitor function synchronously and return its result."""
    client = client or boto3.client("lambda", region_name=region)
    response = client.invoke(
        FunctionName=function_name,
        InvocationType="RequestResponse",
        Payload=json.dumps({"action": action}).encode("utf-8"),
    )
    payload = json.loads(response["Payload"].read() or b"null")
    if response.get("FunctionError"):
        raise RuntimeError(f"Monitor function failed: {json.dumps(payload)}")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the hallucination evaluation on demand")
    parser.add_argument("--collect", action="store_true", help="Process finished jobs now")
    parser.add_argument("--function-name", default=DEFAULT_FUNCTION_NAME)
    parser.add_argument("--region", default=None, help="Defaults to the configured AWS region")
    args = parser.parse_args()

    try:
        result = invoke("collect" if args.collect else "start", args.function_name, args.region)
    except Exception as exc:  # noqa: BLE001 - report any AWS or function failure plainly
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2))
    if not args.collect and not result.get("started"):
        print("No job was started: one is already in progress.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
