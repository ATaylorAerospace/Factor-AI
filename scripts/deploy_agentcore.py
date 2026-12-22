#!/usr/bin/env python3
"""Connect this checkout to the deployed Factor AgentCore resources.

The AgentCore Runtime, Memory, Gateway, and policy engine are created by CDK:

    cd infra && cdk deploy FactorStorage FactorKnowledgeBase FactorAgentCore

This script then reads the FactorAgentCore stack outputs and:

1. writes them to ``.env.agentcore`` in the form the application's settings
   expect (append it to ``.env`` or export it), and
2. with ``--smoke-test``, lists the Gateway's tools and invokes the agent on
   AgentCore Runtime once, printing the streamed events.

It never creates or changes AWS resources.

Usage:
    python scripts/deploy_agentcore.py [--region us-west-2] [--smoke-test]
        [--prompt "Summarise what you can do."] [--deal-id deal_001]
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

import boto3  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

STACK_NAME = "FactorAgentCore"
STORAGE_STACK_NAME = "FactorStorage"

# CloudFormation output key -> environment variable read by factor.config.
OUTPUT_TO_ENV = {
    "RuntimeArn": "AGENTCORE_RUNTIME_ARN",
    "MemoryId": "AGENTCORE_MEMORY_ID",
    "GatewayUrl": "AGENTCORE_GATEWAY_URL",
}


def stack_outputs(cloudformation, stack_name: str) -> dict[str, str]:
    """Return a stack's outputs as ``{OutputKey: OutputValue}``."""
    stacks = cloudformation.describe_stacks(StackName=stack_name)["Stacks"]
    return {o["OutputKey"]: o["OutputValue"] for o in stacks[0].get("Outputs", [])}


def env_from_outputs(agentcore_outputs: dict[str, str], storage_outputs: dict[str, str]) -> dict:
    """Map stack outputs to the environment variables the application reads."""
    missing = [key for key in OUTPUT_TO_ENV if key not in agentcore_outputs]
    if missing:
        raise KeyError(f"{STACK_NAME} is missing outputs: {', '.join(missing)}")

    env = {env_name: agentcore_outputs[key] for key, env_name in OUTPUT_TO_ENV.items()}
    env["AGENTCORE_RUNTIME_QUALIFIER"] = "DEFAULT"
    if "BucketName" in storage_outputs:
        env["FACTOR_S3_BUCKET"] = storage_outputs["BucketName"]
    return env


def write_env_file(env: dict[str, str], path: Path) -> None:
    lines = ["# Written by scripts/deploy_agentcore.py from CloudFormation outputs."]
    lines += [f"{name}={value}" for name, value in env.items()]
    path.write_text("\n".join(lines) + "\n")


def smoke_test(env: dict[str, str], region: str, prompt: str, deal_id: str | None) -> bool:
    """List the Gateway tools, then invoke the agent once on AgentCore Runtime."""
    from factor.aws.agentcore import AgentCoreRuntime
    from factor.aws.gateway import AgentCoreGateway

    tools = AgentCoreGateway(env["AGENTCORE_GATEWAY_URL"], region).list_tools()
    logger.info("Gateway exposes %d tools: %s", len(tools), ", ".join(t["name"] for t in tools))

    runtime = AgentCoreRuntime(env["AGENTCORE_RUNTIME_ARN"], region_name=region)
    succeeded = False
    for event in runtime.stream(prompt, deal_id=deal_id):
        kind = event.get("type")
        if kind == "text":
            print(event.get("data", ""), end="", flush=True)
        elif kind == "result":
            print()
            logger.info("Run finished; guardrail status: %s", event.get("guardrail"))
            succeeded = True
        else:
            print()
            logger.info("%s: %s", kind, {k: v for k, v in event.items() if k != "type"})
    return succeeded


def main() -> int:
    parser = argparse.ArgumentParser(description="Wire this checkout to Factor on AgentCore")
    parser.add_argument("--region", default="us-west-2")
    parser.add_argument("--env-file", type=Path, default=REPO_ROOT / ".env.agentcore")
    parser.add_argument("--smoke-test", action="store_true",
                        help="List Gateway tools and invoke the agent once")
    parser.add_argument("--prompt", default="In two sentences, say what you can analyze.")
    parser.add_argument("--deal-id", default=None, help="Deal room to analyze in the smoke test")
    args = parser.parse_args()

    cloudformation = boto3.client("cloudformation", region_name=args.region)
    env = env_from_outputs(
        stack_outputs(cloudformation, STACK_NAME),
        stack_outputs(cloudformation, STORAGE_STACK_NAME),
    )
    write_env_file(env, args.env_file)
    logger.info("Wrote %s", args.env_file)
    for name, value in env.items():
        logger.info("  %s=%s", name, value)

    if args.smoke_test and not smoke_test(env, args.region, args.prompt, args.deal_id):
        logger.error("Smoke test did not complete")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
