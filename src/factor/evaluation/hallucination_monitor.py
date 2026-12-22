"""Continuous hallucination monitoring with Amazon Bedrock evaluation jobs.

:func:`lambda_handler` takes two actions:

* ``{"action": "start"}``   — sent on demand by ``scripts/run_evaluation.py``,
  or by an optional EventBridge schedule. Submits a Bedrock *RAG evaluation* job. Bedrock
  runs every prompt of the golden dataset through ``RetrieveAndGenerate`` on
  the contract Knowledge Base and has a judge model score each answer with
  the built-in ``Builtin.Faithfulness`` metric (is every claim supported by
  the retrieved passages?) alongside correctness, completeness and citation
  metrics.
* ``{"action": "collect"}`` — sent by an EventBridge schedule. Reads the results of finished jobs from S3 and
  judges them against the drift policy. Bedrock does not emit EventBridge
  events for evaluation jobs, so completion is picked up by this second
  schedule rather than by a state-change rule.

Bedrock only produces scores; what counts as drift is defined here, in
:class:`MonitorConfig` (the drift policy) and :func:`assess`:

* an answer is *hallucinated* when its faithfulness score is below
  ``faithfulness_threshold``;
* a run *breaches* the policy when its hallucination rate exceeds
  ``max_hallucination_rate``, when mean faithfulness is under
  ``min_faithfulness``, or when a tracked metric has *drifted*: fallen more
  than ``max_metric_drop`` below the mean of the previous runs.

For every run the collector writes the hallucinated answers (question,
answer, score, and the judge's explanation) to a findings file in S3, stores
a summary, publishes CloudWatch metrics, and puts an event on EventBridge.
Rules in ``infra/stacks/evaluation_stack.py`` send every event to an audit
log group and send detections and failed jobs to an SNS topic, so a person is
told what to review without anyone watching a dashboard.

This file is deployed as the Lambda function's code on its own, so it must
stay importable with only the standard library and boto3: no ``factor.*`` or
third-party imports.
"""

from __future__ import annotations

import json
import logging
import os
import random
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

import boto3

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

FAITHFULNESS = "Builtin.Faithfulness"
DEFAULT_METRICS = (
    FAITHFULNESS,
    "Builtin.Correctness",
    "Builtin.Completeness",
    "Builtin.CitationPrecision",
    "Builtin.CitationCoverage",
)
METRIC_NAMESPACE = "Factor/Evaluation"
# Bedrock job names: lowercase letters, digits and hyphens, at most 63 characters.
MAX_JOB_NAME_CHARS = 63
# Prior runs averaged into the baseline that drift is measured against.
BASELINE_RUNS = 7
EVENT_SOURCE = "factor.evaluation"
EVENT_RUN_COMPLETED = "Evaluation Run Completed"
EVENT_DETECTED = "Hallucination Or Drift Detected"
EVENT_JOB_FAILED = "Evaluation Job Failed"
# Findings carried in the event itself; the full list is in the S3 findings file.
MAX_FINDINGS_IN_EVENT = 5
MAX_EVENT_TEXT_CHARS = 600
IN_PROGRESS = "InProgress"
COMPLETED = "Completed"
FAILED_STATUSES = ("Failed", "Stopped")


class MonitorNotConfigured(RuntimeError):
    """Raised when a setting the requested operation needs is missing."""


@dataclass(frozen=True)
class MonitorConfig:
    """Settings for the hallucination monitor.

    The Lambda function builds this from environment variables
    (:meth:`from_env`); the API builds it from application settings.
    """

    bucket: str
    region: str = "us-west-2"
    knowledge_base_id: str = ""
    role_arn: str = ""
    generator_model: str = ""
    evaluator_model: str = ""
    dataset_key: str = "evaluation/datasets/golden_set.jsonl"
    results_prefix: str = "evaluation/results/"
    summaries_prefix: str = "evaluation/summaries/"
    findings_prefix: str = "evaluation/findings/"
    job_prefix: str = "factor-hallucination"
    metrics: tuple[str, ...] = DEFAULT_METRICS
    retrieval_results: int = 5
    # Seconds to wait for a paused Aurora knowledge base to resume before a job
    # starts. 0 skips the warm-up (the S3 Vectors knowledge base never pauses).
    warmup_budget_seconds: float = 0.0
    lookback_days: int = 7
    event_bus_name: str = "default"

    # --- Drift policy: the definition of "hallucination" and "drift" ---
    # An answer scoring below this on Faithfulness (0–1) counts as hallucinated.
    faithfulness_threshold: float = 0.75
    # Share of scored answers (0–1) that may be hallucinated before a run breaches.
    max_hallucination_rate: float = 0.05
    # Lowest acceptable mean faithfulness for a run.
    min_faithfulness: float = 0.85
    # Metrics watched for drift, and how far one may fall below its baseline
    # (the mean of the previous BASELINE_RUNS completed runs).
    drift_metrics: tuple[str, ...] = (FAITHFULNESS, "Builtin.Correctness")
    max_metric_drop: float = 0.05

    def policy(self) -> dict:
        """The drift policy as stored with each summary and sent in each event."""
        return {
            "faithfulness_threshold": self.faithfulness_threshold,
            "max_hallucination_rate": self.max_hallucination_rate,
            "min_faithfulness": self.min_faithfulness,
            "drift_metrics": list(self.drift_metrics),
            "max_metric_drop": self.max_metric_drop,
            "baseline_runs": BASELINE_RUNS,
        }

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> MonitorConfig:
        env = os.environ if env is None else env
        defaults = cls(bucket="")

        def names(key: str) -> tuple[str, ...]:
            return tuple(m.strip() for m in env.get(key, "").split(",") if m.strip())

        def number(key: str, default: float) -> float:
            return float(env.get(key, default))

        return cls(
            bucket=env.get("EVAL_BUCKET", ""),
            region=env.get("AWS_REGION", defaults.region),
            knowledge_base_id=env.get("EVAL_KNOWLEDGE_BASE_ID", ""),
            role_arn=env.get("EVAL_ROLE_ARN", ""),
            generator_model=env.get("EVAL_GENERATOR_MODEL", ""),
            evaluator_model=env.get("EVAL_EVALUATOR_MODEL", ""),
            dataset_key=env.get("EVAL_DATASET_KEY", defaults.dataset_key),
            results_prefix=env.get("EVAL_RESULTS_PREFIX", defaults.results_prefix),
            summaries_prefix=env.get("EVAL_SUMMARIES_PREFIX", defaults.summaries_prefix),
            job_prefix=env.get("EVAL_JOB_PREFIX", defaults.job_prefix),
            findings_prefix=env.get("EVAL_FINDINGS_PREFIX", defaults.findings_prefix),
            metrics=names("EVAL_METRICS") or defaults.metrics,
            retrieval_results=int(env.get("EVAL_RETRIEVAL_RESULTS", defaults.retrieval_results)),
            warmup_budget_seconds=float(
                env.get("EVAL_WARMUP_BUDGET_SECONDS", defaults.warmup_budget_seconds)
            ),
            lookback_days=int(env.get("EVAL_LOOKBACK_DAYS", defaults.lookback_days)),
            event_bus_name=env.get("EVAL_EVENT_BUS", defaults.event_bus_name),
            faithfulness_threshold=number(
                "EVAL_FAITHFULNESS_THRESHOLD", defaults.faithfulness_threshold
            ),
            max_hallucination_rate=number(
                "EVAL_MAX_HALLUCINATION_RATE", defaults.max_hallucination_rate
            ),
            min_faithfulness=number("EVAL_MIN_FAITHFULNESS", defaults.min_faithfulness),
            drift_metrics=names("EVAL_DRIFT_METRICS") or defaults.drift_metrics,
            max_metric_drop=number("EVAL_MAX_METRIC_DROP", defaults.max_metric_drop),
        )


def extract_scores(record: Any) -> dict[str, float]:
    """Collect ``{metricName: result}`` pairs from one line of a results file.

    The scores sit a few levels down and the nesting differs between job
    types (``conversationTurns[].results[]`` for RAG jobs,
    ``automatedEvaluationResult.scores[]`` for model jobs), so this walks the
    whole record instead of assuming one layout. A null result, which Bedrock
    writes when the judge could not score an answer, is skipped.
    """
    scores: dict[str, float] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            name, result = node.get("metricName"), node.get("result")
            if (
                isinstance(name, str)
                and isinstance(result, (int, float))
                and not isinstance(result, bool)
            ):
                scores.setdefault(name, float(result))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(record)
    return scores


def summarize_records(records: list[dict], faithfulness_threshold: float) -> dict:
    """Aggregate per-prompt scores into per-metric means and a hallucination rate."""
    totals: dict[str, list[float]] = {}
    faithfulness: list[float] = []
    for record in records:
        scores = extract_scores(record)
        for name, value in scores.items():
            totals.setdefault(name, []).append(value)
        if FAITHFULNESS in scores:
            faithfulness.append(scores[FAITHFULNESS])

    hallucinated = sum(1 for score in faithfulness if score < faithfulness_threshold)
    return {
        "prompts_evaluated": len(records),
        "prompts_scored_for_faithfulness": len(faithfulness),
        "hallucinated_prompts": hallucinated,
        # None, not 0, when nothing was scored: "no data" must not read as "no hallucinations".
        "hallucination_rate": round(hallucinated / len(faithfulness), 4) if faithfulness else None,
        "metrics": {
            name: round(sum(values) / len(values), 4) for name, values in sorted(totals.items())
        },
    }


def _find_key(node: Any, key: str) -> Any:
    """First value stored under ``key`` anywhere in a nested record."""
    if isinstance(node, dict):
        if key in node:
            return node[key]
        children = node.values()
    elif isinstance(node, list):
        children = node
    else:
        return None
    for child in children:
        found = _find_key(child, key)
        if found is not None:
            return found
    return None


def _text_of(node: Any) -> str:
    """Plain text of a prompt/response node (a string or ``{"content": [{"text": …}]}``)."""
    if isinstance(node, str):
        return node
    text = _find_key(node, "text")
    return text if isinstance(text, str) else ""


def _judge_explanation(node: Any, metric: str) -> str:
    """The judge model's explanation for ``metric``, when the record carries one."""
    if isinstance(node, dict):
        if node.get("metricName") == metric:
            explanation = _find_key(node, "explanation")
            return explanation if isinstance(explanation, str) else ""
        children = node.values()
    elif isinstance(node, list):
        children = node
    else:
        return ""
    for child in children:
        explanation = _judge_explanation(child, metric)
        if explanation:
            return explanation
    return ""


def extract_findings(records: list[dict], faithfulness_threshold: float) -> list[dict]:
    """The hallucinated answers of a run, least faithful first, for human review."""
    findings = []
    for record in records:
        scores = extract_scores(record)
        score = scores.get(FAITHFULNESS)
        if score is None or score >= faithfulness_threshold:
            continue
        findings.append({
            "prompt": _text_of(_find_key(record, "prompt")),
            "generated_answer": _text_of(_find_key(record, "output")),
            "reference_answer": _text_of(_find_key(record, "referenceResponses")),
            "faithfulness": score,
            "scores": scores,
            "judge_explanation": _judge_explanation(record, FAITHFULNESS),
        })
    findings.sort(key=lambda finding: finding["faithfulness"])
    return findings


def assess(summary: dict, baseline: dict[str, float], config: MonitorConfig) -> dict:
    """Judge one run's summary against the drift policy.

    Returns the per-metric drift (current minus baseline) and the list of
    policy violations. Drift cannot be judged until a baseline exists, so the
    first run can only breach the absolute limits.
    """
    metrics = summary.get("metrics", {})
    violations = []

    rate = summary.get("hallucination_rate")
    if rate is not None and rate > config.max_hallucination_rate:
        violations.append({
            "type": "hallucination_rate",
            "metric": "HallucinationRate",
            "value": rate,
            "limit": config.max_hallucination_rate,
            "message": (
                f"{rate:.1%} of answers were hallucinated "
                f"(limit {config.max_hallucination_rate:.1%})"
            ),
        })

    faithfulness = metrics.get(FAITHFULNESS)
    if faithfulness is not None and faithfulness < config.min_faithfulness:
        violations.append({
            "type": "faithfulness_floor",
            "metric": FAITHFULNESS,
            "value": faithfulness,
            "limit": config.min_faithfulness,
            "message": (
                f"Mean faithfulness {faithfulness:.3f} is below the floor "
                f"{config.min_faithfulness:.3f}"
            ),
        })

    drift = {}
    for metric in config.drift_metrics:
        if metric not in metrics or metric not in baseline:
            continue
        change = round(metrics[metric] - baseline[metric], 4)
        drift[metric] = change
        if change < -config.max_metric_drop:
            violations.append({
                "type": "drift",
                "metric": metric,
                "value": metrics[metric],
                "baseline": baseline[metric],
                "change": change,
                "limit": -config.max_metric_drop,
                "message": (
                    f"{_short_metric_name(metric)} drifted {change:+.3f} against its "
                    f"baseline {baseline[metric]:.3f} (allowed drop {config.max_metric_drop:.3f})"
                ),
            })

    return {"baseline": baseline, "drift": drift, "violations": violations}


def _short_metric_name(metric: str) -> str:
    return metric.split(".", 1)[-1]


class HallucinationMonitor:
    """Starts Bedrock evaluation jobs and turns their results into metrics."""

    def __init__(
        self,
        config: MonitorConfig,
        bedrock_client=None,
        s3_client=None,
        cloudwatch_client=None,
        events_client=None,
        retrieval_client=None,
        sleep=time.sleep,
    ):
        self.config = config
        self._retrieval = retrieval_client
        self._sleep = sleep
        self._bedrock = bedrock_client
        self._s3 = s3_client
        self._cloudwatch = cloudwatch_client
        self._events = events_client

    @property
    def retrieval(self):
        if self._retrieval is None:
            self._retrieval = boto3.client("bedrock-agent-runtime", region_name=self.config.region)
        return self._retrieval

    def warm_up_knowledge_base(self) -> int:
        """Wake a paused Aurora knowledge base before an evaluation job starts.

        The job's own RetrieveAndGenerate calls are made by Bedrock and cannot be
        retried from here, so one Retrieve is retried with backoff and jitter
        until the database answers. Returns the number of attempts made.
        """
        budget = self.config.warmup_budget_seconds
        if budget <= 0:
            return 0
        deadline = time.monotonic() + budget
        attempt = 0
        while True:
            attempt += 1
            try:
                self.retrieval.retrieve(
                    knowledgeBaseId=self.config.knowledge_base_id,
                    retrievalQuery={"text": "warm-up"},
                    retrievalConfiguration={"vectorSearchConfiguration": {"numberOfResults": 1}},
                )
                return attempt
            except Exception as error:
                code = getattr(error, "response", {}).get("Error", {}).get("Code", "")
                if code in ("AccessDeniedException", "ResourceNotFoundException"):
                    raise
                ceiling = min(15.0, 2.0 ** (attempt - 1))
                delay = random.uniform(ceiling / 2, ceiling)
                if time.monotonic() + delay > deadline:
                    raise
                logger.info("Knowledge base not ready (%s); retry %d in %.1fs",
                            type(error).__name__, attempt, delay)
                self._sleep(delay)

    @property
    def bedrock(self):
        if self._bedrock is None:
            self._bedrock = boto3.client("bedrock", region_name=self.config.region)
        return self._bedrock

    @property
    def s3(self):
        if self._s3 is None:
            self._s3 = boto3.client("s3", region_name=self.config.region)
        return self._s3

    @property
    def cloudwatch(self):
        if self._cloudwatch is None:
            self._cloudwatch = boto3.client("cloudwatch", region_name=self.config.region)
        return self._cloudwatch

    @property
    def events(self):
        if self._events is None:
            self._events = boto3.client("events", region_name=self.config.region)
        return self._events

    # ------------------------------------------------------------------ start

    def _require(self, *fields: str) -> None:
        missing = [name for name in fields if not getattr(self.config, name)]
        if missing:
            raise MonitorNotConfigured(
                "Hallucination monitor is missing settings: " + ", ".join(missing)
            )

    def build_job_request(self, job_name: str) -> dict:
        """The ``CreateEvaluationJob`` request for one monitoring run."""
        cfg = self.config
        return {
            "jobName": job_name,
            "jobDescription": "Scheduled hallucination check of Factor's contract Knowledge Base",
            # The job name is unique per scheduled run, so a retried invocation
            # of the same run cannot submit (and bill for) a second job.
            "clientRequestToken": job_name,
            "roleArn": cfg.role_arn,
            "applicationType": "RagEvaluation",
            "evaluationConfig": {
                "automated": {
                    "datasetMetricConfigs": [
                        {
                            "taskType": "General",
                            "dataset": {
                                "name": "factor-golden-set",
                                "datasetLocation": {
                                    "s3Uri": f"s3://{cfg.bucket}/{cfg.dataset_key}",
                                },
                            },
                            "metricNames": list(cfg.metrics),
                        },
                    ],
                    "evaluatorModelConfig": {
                        "bedrockEvaluatorModels": [{"modelIdentifier": cfg.evaluator_model}],
                    },
                },
            },
            "inferenceConfig": {
                "ragConfigs": [
                    {
                        "knowledgeBaseConfig": {
                            "retrieveAndGenerateConfig": {
                                "type": "KNOWLEDGE_BASE",
                                "knowledgeBaseConfiguration": {
                                    "knowledgeBaseId": cfg.knowledge_base_id,
                                    "modelArn": cfg.generator_model,
                                    "retrievalConfiguration": {
                                        "vectorSearchConfiguration": {
                                            "numberOfResults": cfg.retrieval_results,
                                        },
                                    },
                                },
                            },
                        },
                    },
                ],
            },
            "outputDataConfig": {"s3Uri": f"s3://{cfg.bucket}/{cfg.results_prefix}"},
        }

    def _list_jobs(self, status: str, since: datetime | None = None) -> list[dict]:
        kwargs: dict[str, Any] = {
            "nameContains": self.config.job_prefix,
            "statusEquals": status,
            "maxResults": 100,
        }
        if since is not None:
            kwargs["creationTimeAfter"] = since
        jobs: list[dict] = []
        while True:
            response = self.bedrock.list_evaluation_jobs(**kwargs)
            jobs.extend(response.get("jobSummaries", []))
            token = response.get("nextToken")
            if not token:
                return jobs
            kwargs["nextToken"] = token

    def start_evaluation(self, now: datetime | None = None) -> dict:
        """Submit one evaluation job, unless a previous run is still going."""
        self._require("bucket", "knowledge_base_id", "role_arn", "generator_model", "evaluator_model")

        running = self._list_jobs(IN_PROGRESS)
        if running:
            name = running[0].get("jobName", "")
            logger.info("Evaluation job %s is still in progress; not starting another", name)
            return {"started": False, "reason": "job_in_progress", "job_name": name}

        now = now or datetime.now(timezone.utc)
        job_name = f"{self.config.job_prefix}-{now:%Y%m%d-%H%M%S}"[:MAX_JOB_NAME_CHARS]
        self.warm_up_knowledge_base()
        response = self.bedrock.create_evaluation_job(**self.build_job_request(job_name))
        logger.info("Started evaluation job %s (%s)", job_name, response.get("jobArn"))
        return {"started": True, "job_name": job_name, "job_arn": response.get("jobArn", "")}

    # ---------------------------------------------------------------- collect

    def _summary_key(self, job_name: str) -> str:
        return f"{self.config.summaries_prefix}{job_name}.json"

    @property
    def _latest_key(self) -> str:
        return f"{self.config.summaries_prefix}latest.json"

    def _list_keys(self, prefix: str) -> list[str]:
        keys: list[str] = []
        kwargs: dict[str, Any] = {"Bucket": self.config.bucket, "Prefix": prefix}
        while True:
            response = self.s3.list_objects_v2(**kwargs)
            keys.extend(obj["Key"] for obj in response.get("Contents", []))
            if not response.get("IsTruncated"):
                return keys
            kwargs["ContinuationToken"] = response["NextContinuationToken"]

    def _read_json(self, key: str) -> dict:
        body = self.s3.get_object(Bucket=self.config.bucket, Key=key)["Body"].read()
        return json.loads(body)

    def _put_json(self, key: str, payload: dict) -> None:
        self.s3.put_object(
            Bucket=self.config.bucket,
            Key=key,
            Body=json.dumps(payload, indent=2).encode("utf-8"),
            ContentType="application/json",
        )

    def _read_job_records(self, job_name: str) -> list[dict]:
        """Every result line Bedrock wrote for a job (``<results>/<job name>/.../*.jsonl``)."""
        records: list[dict] = []
        for key in self._list_keys(f"{self.config.results_prefix}{job_name}/"):
            if not key.endswith(".jsonl"):
                continue
            body = self.s3.get_object(Bucket=self.config.bucket, Key=key)["Body"].read()
            for line in body.decode("utf-8").splitlines():
                if line.strip():
                    records.append(json.loads(line))
        return records

    def _findings_key(self, job_name: str) -> str:
        return f"{self.config.findings_prefix}{job_name}.jsonl"

    def _baseline(self, processed_keys: list[str]) -> dict[str, float]:
        """Mean of each drift metric over the most recent prior completed runs."""
        values: dict[str, list[float]] = {}
        runs = 0
        # Job names end in a UTC timestamp, so key order is chronological.
        for key in sorted(processed_keys, reverse=True):
            if runs >= BASELINE_RUNS:
                break
            previous = self._read_json(key)
            if previous.get("status") != COMPLETED or not previous.get("metrics"):
                continue
            runs += 1
            for metric in self.config.drift_metrics:
                score = previous["metrics"].get(metric)
                if isinstance(score, (int, float)):
                    values.setdefault(metric, []).append(float(score))
        return {m: round(sum(v) / len(v), 4) for m, v in values.items()}

    def _write_findings(self, job_name: str, findings: list[dict]) -> str:
        """Store the hallucinated answers as JSON Lines; returns the S3 URI."""
        key = self._findings_key(job_name)
        body = "".join(json.dumps(finding, ensure_ascii=False) + "\n" for finding in findings)
        self.s3.put_object(
            Bucket=self.config.bucket,
            Key=key,
            Body=body.encode("utf-8"),
            ContentType="application/x-ndjson",
        )
        return f"s3://{self.config.bucket}/{key}"

    def _emit_event(self, summary: dict, findings: list[dict]) -> str:
        """Put the run's outcome on EventBridge, which logs it and alerts on detections."""
        if summary["status"] != COMPLETED:
            detail_type = EVENT_JOB_FAILED
        elif summary["verdict"] != "pass":
            detail_type = EVENT_DETECTED
        else:
            detail_type = EVENT_RUN_COMPLETED

        def clip(text: str) -> str:
            return text if len(text) <= MAX_EVENT_TEXT_CHARS else text[:MAX_EVENT_TEXT_CHARS] + "…"

        detail = {key: value for key, value in summary.items() if key != "policy"}
        detail["policy"] = summary.get("policy", {})
        detail["what_happened"] = "; ".join(
            violation["message"] for violation in summary.get("violations", [])
        ) or (
            f"{len(findings)} hallucinated answer(s) found; the run is within policy limits"
            if findings else summary["status"]
        )
        detail["sample_findings"] = [
            {
                "prompt": clip(finding["prompt"]),
                "generated_answer": clip(finding["generated_answer"]),
                "faithfulness": finding["faithfulness"],
                "judge_explanation": clip(finding["judge_explanation"]),
            }
            for finding in findings[:MAX_FINDINGS_IN_EVENT]
        ]
        response = self.events.put_events(Entries=[{
            "Source": EVENT_SOURCE,
            "DetailType": detail_type,
            "Detail": json.dumps(detail, default=str),
            "EventBusName": self.config.event_bus_name,
        }])
        if response.get("FailedEntryCount"):
            raise RuntimeError(f"EventBridge rejected the event: {response.get('Entries')}")
        return detail_type

    def _publish(self, summary: dict) -> None:
        timestamp = datetime.fromisoformat(summary["created_at"])
        data = [
            {
                "MetricName": "EvaluationJobFailures",
                "Value": 0.0 if summary["status"] == COMPLETED else 1.0,
                "Unit": "Count",
            },
        ]
        for name, value in summary.get("metrics", {}).items():
            data.append({"MetricName": _short_metric_name(name), "Value": value, "Unit": "None"})
        if summary.get("hallucination_rate") is not None:
            data.append({
                "MetricName": "HallucinationRate",
                "Value": summary["hallucination_rate"] * 100,
                "Unit": "Percent",
            })
        for name, change in summary.get("drift", {}).items():
            data.append({
                "MetricName": f"{_short_metric_name(name)}Drift",
                "Value": change,
                "Unit": "None",
            })
        if summary["status"] == COMPLETED:
            data.append({
                "MetricName": "PolicyViolations",
                "Value": float(len(summary.get("violations", []))),
                "Unit": "Count",
            })
        # Dated at the job's creation time, so a late collection still lands
        # on the run it belongs to.
        for datum in data:
            datum["Timestamp"] = timestamp
        self.cloudwatch.put_metric_data(Namespace=METRIC_NAMESPACE, MetricData=data)

    def collect_results(self, now: datetime | None = None) -> dict:
        """Summarize every finished job that has not been summarized yet."""
        self._require("bucket")
        now = now or datetime.now(timezone.utc)
        since = now - timedelta(days=self.config.lookback_days)

        latest = self._latest_key
        processed = [
            key for key in self._list_keys(self.config.summaries_prefix) if key != latest
        ]
        processed_set = set(processed)

        finished = self._list_jobs(COMPLETED, since)
        for status in FAILED_STATUSES:
            finished.extend(self._list_jobs(status, since))
        finished.sort(key=lambda job: job.get("jobName", ""))

        summaries = []
        for job in finished:
            job_name = job.get("jobName", "")
            # nameContains is a substring match; keep only this monitor's jobs.
            if not job_name.startswith(self.config.job_prefix):
                continue
            key = self._summary_key(job_name)
            if key in processed_set:
                continue

            created = job.get("creationTime") or now
            summary: dict[str, Any] = {
                "job_name": job_name,
                "job_arn": job.get("jobArn", ""),
                "status": job.get("status", ""),
                "created_at": created.isoformat(),
                "collected_at": now.isoformat(),
                "faithfulness_threshold": self.config.faithfulness_threshold,
                "evaluator_model": self.config.evaluator_model,
                "generator_model": self.config.generator_model,
            }
            findings: list[dict] = []
            if summary["status"] == COMPLETED:
                records = self._read_job_records(job_name)
                summary.update(summarize_records(records, self.config.faithfulness_threshold))
                summary.update(assess(summary, self._baseline(processed), self.config))
                findings = extract_findings(records, self.config.faithfulness_threshold)
                summary["findings_count"] = len(findings)
                summary["findings_uri"] = self._write_findings(job_name, findings)
                # "review": hallucinated answers exist but the run is within
                # limits. "breach": the drift policy was violated.
                if summary["violations"]:
                    summary["verdict"] = "breach"
                elif findings:
                    summary["verdict"] = "review"
                else:
                    summary["verdict"] = "pass"
            summary["policy"] = self.config.policy()

            self._publish(summary)
            summary["event"] = self._emit_event(summary, findings)
            # Written last: if anything above fails, the job is retried on the
            # next run rather than silently marked as handled.
            self._put_json(key, summary)
            if summary["status"] == COMPLETED:
                self._put_json(latest, summary)
            processed.append(key)
            processed_set.add(key)
            summaries.append(summary)
            # One structured line per run in the function's own log as well.
            logger.info("evaluation_run %s", json.dumps(
                {k: summary.get(k) for k in (
                    "job_name", "status", "verdict", "hallucination_rate",
                    "findings_count", "violations", "findings_uri",
                )},
                default=str,
            ))

        return {"collected": len(summaries), "summaries": summaries}

    # ------------------------------------------------------------------- read

    def latest_summary(self) -> dict | None:
        """The most recent completed run's summary, or None before the first one."""
        self._require("bucket")
        try:
            return self._read_json(self._latest_key)
        except self.s3.exceptions.NoSuchKey:
            return None


    def findings(self, job_name: str | None = None) -> list[dict]:
        """Hallucinated answers of a run (the latest completed run by default)."""
        self._require("bucket")
        if job_name is None:
            latest = self.latest_summary()
            if latest is None:
                return []
            job_name = latest["job_name"]
        if not job_name.startswith(self.config.job_prefix) or "/" in job_name:
            raise ValueError(f"Not a hallucination-monitor job name: {job_name!r}")
        try:
            body = self.s3.get_object(
                Bucket=self.config.bucket, Key=self._findings_key(job_name)
            )["Body"].read()
        except self.s3.exceptions.NoSuchKey:
            return []
        return [json.loads(line) for line in body.decode("utf-8").splitlines() if line.strip()]


def lambda_handler(event, context=None) -> dict:
    """Entry point for the EventBridge schedules: ``{"action": "start" | "collect"}``."""
    action = (event or {}).get("action")
    monitor = HallucinationMonitor(MonitorConfig.from_env())
    if action == "start":
        return monitor.start_evaluation()
    if action == "collect":
        result = monitor.collect_results()
        # Lambda serializes the return value; keep it small and JSON-safe.
        return {
            "collected": result["collected"],
            "jobs": [
                {"job_name": summary["job_name"], "verdict": summary.get("verdict", summary["status"])}
                for summary in result["summaries"]
            ],
        }
    raise ValueError(f"Unknown action {action!r}; expected 'start' or 'collect'")
