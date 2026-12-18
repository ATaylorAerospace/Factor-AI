"""Tests for the scheduled Bedrock hallucination and drift monitor."""

from __future__ import annotations

import ast
import importlib.util
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.validate import validate_parameters

from factor.evaluation import hallucination_monitor as hm
from factor.evaluation.hallucination_monitor import (
    FAITHFULNESS,
    HallucinationMonitor,
    MonitorConfig,
    MonitorNotConfigured,
    assess,
    extract_findings,
    extract_scores,
    summarize_records,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 18, 6, 0, 0, tzinfo=timezone.utc)

CONFIG = MonitorConfig(
    bucket="factor-docs",
    region="us-west-2",
    knowledge_base_id="KB12345678",
    role_arn="arn:aws:iam::123456789012:role/factor-eval",
    generator_model="us.anthropic.claude-sonnet-4-20250514-v1:0",
    evaluator_model="us.amazon.nova-pro-v1:0",
)


def _record(faithfulness, correctness=1.0, prompt="Which law governs the lease?", answer="Texas."):
    """One line of a RAG evaluation results file."""
    return {
        "conversationTurns": [{
            "inputRecord": {
                "prompt": {"content": [{"text": prompt}]},
                "referenceResponses": [{"content": [{"text": "It is governed by Texas law."}]}],
            },
            "output": {"text": answer, "retrievedPassages": {"retrievalResults": []}},
            "results": [
                {
                    "metricName": FAITHFULNESS,
                    "result": faithfulness,
                    "evaluatorDetails": [{"modelIdentifier": "judge", "explanation": "Unsupported claim."}],
                },
                {"metricName": "Builtin.Correctness", "result": correctness},
            ],
        }],
    }


class FakeS3:
    """In-memory stand-in for the S3 calls the monitor makes."""

    class exceptions:
        class NoSuchKey(Exception):
            pass

    def __init__(self, objects: dict[str, bytes] | None = None):
        self.objects = dict(objects or {})

    def list_objects_v2(self, Bucket, Prefix, **_):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        return {"Contents": [{"Key": k} for k in keys], "IsTruncated": False}

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise self.exceptions.NoSuchKey(Key)
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket, Key, Body, **_):
        self.objects[Key] = Body

    def json(self, key):
        return json.loads(self.objects[key])


def _monitor(s3=None, jobs_by_status=None, config=CONFIG):
    bedrock = MagicMock()
    jobs_by_status = jobs_by_status or {}
    bedrock.list_evaluation_jobs.side_effect = lambda **kw: {
        "jobSummaries": jobs_by_status.get(kw["statusEquals"], []),
    }
    bedrock.create_evaluation_job.return_value = {"jobArn": "arn:aws:bedrock:job/abc"}
    events = MagicMock()
    events.put_events.return_value = {"FailedEntryCount": 0, "Entries": [{"EventId": "1"}]}
    monitor = HallucinationMonitor(
        config,
        bedrock_client=bedrock,
        s3_client=s3 or FakeS3(),
        cloudwatch_client=MagicMock(),
        events_client=events,
    )
    return monitor


def _results(job_name, records):
    key = f"evaluation/results/{job_name}/jobid/inference_configs/0/datasets/x/out_output.jsonl"
    return {key: "\n".join(json.dumps(r) for r in records).encode()}


def _job(name, status="Completed"):
    return {"jobName": name, "jobArn": f"arn:aws:bedrock:job/{name}", "status": status, "creationTime": NOW}


def _metric_values(monitor):
    data = monitor.cloudwatch.put_metric_data.call_args.kwargs["MetricData"]
    return {d["MetricName"]: d["Value"] for d in data}


def _event(monitor):
    entry = monitor.events.put_events.call_args.kwargs["Entries"][0]
    return entry["DetailType"], json.loads(entry["Detail"]), entry


# ------------------------------------------------------------------ packaging

def test_monitor_module_needs_only_stdlib_and_boto3():
    """The file is deployed alone as Lambda code, so it may not import factor.* or pip packages."""
    import sys

    tree = ast.parse(Path(hm.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative imports break the standalone Lambda deployment"
            imported.add(node.module.split(".")[0])
    third_party = {m for m in imported if m not in sys.stdlib_module_names}
    assert third_party == {"boto3"}


# -------------------------------------------------------------------- scoring

def test_extract_scores_handles_rag_and_model_job_layouts():
    assert extract_scores(_record(0.5, 0.9)) == {FAITHFULNESS: 0.5, "Builtin.Correctness": 0.9}
    model_job = {"automatedEvaluationResult": {"scores": [{"metricName": "Accuracy", "result": 0.3}]}}
    assert extract_scores(model_job) == {"Accuracy": 0.3}


def test_null_and_boolean_results_are_not_scores():
    record = {"results": [{"metricName": FAITHFULNESS, "result": None},
                          {"metricName": "Builtin.Refusal", "result": True}]}
    assert extract_scores(record) == {}


def test_summarize_counts_answers_below_the_faithfulness_threshold():
    summary = summarize_records([_record(1.0), _record(0.5), _record(0.75), _record(0.0)], 0.75)
    assert summary["prompts_evaluated"] == 4
    assert summary["hallucinated_prompts"] == 2
    assert summary["hallucination_rate"] == 0.5
    assert summary["metrics"][FAITHFULNESS] == 0.5625


def test_hallucination_rate_is_none_when_nothing_was_scored():
    summary = summarize_records([{"results": []}], 0.75)
    assert summary["hallucination_rate"] is None


def test_extract_findings_returns_reviewable_detail_least_faithful_first():
    findings = extract_findings(
        [_record(1.0), _record(0.5, answer="Ohio."), _record(0.0, answer="Mars.")], 0.75
    )
    assert [f["generated_answer"] for f in findings] == ["Mars.", "Ohio."]
    assert findings[0]["prompt"] == "Which law governs the lease?"
    assert findings[0]["reference_answer"] == "It is governed by Texas law."
    assert findings[0]["judge_explanation"] == "Unsupported claim."
    assert findings[0]["faithfulness"] == 0.0


# --------------------------------------------------------------- drift policy

def _summary(faithfulness, correctness=0.95, rate=0.0):
    return {
        "hallucination_rate": rate,
        "metrics": {FAITHFULNESS: faithfulness, "Builtin.Correctness": correctness},
    }


def test_run_within_policy_has_no_violations():
    result = assess(_summary(0.95), {FAITHFULNESS: 0.96, "Builtin.Correctness": 0.95}, CONFIG)
    assert result["violations"] == []
    assert result["drift"][FAITHFULNESS] == pytest.approx(-0.01)


def test_hallucination_rate_above_limit_is_a_violation():
    result = assess(_summary(0.95, rate=0.08), {}, CONFIG)
    assert [v["type"] for v in result["violations"]] == ["hallucination_rate"]


def test_faithfulness_below_floor_is_a_violation():
    result = assess(_summary(0.80), {}, CONFIG)
    assert [v["type"] for v in result["violations"]] == ["faithfulness_floor"]


def test_drop_against_baseline_is_drift_even_above_the_floor():
    """Slight drift: still above the absolute floor, but well below recent runs."""
    result = assess(_summary(0.90), {FAITHFULNESS: 0.97, "Builtin.Correctness": 0.95}, CONFIG)
    assert [(v["type"], v["metric"]) for v in result["violations"]] == [("drift", FAITHFULNESS)]
    assert result["violations"][0]["change"] == pytest.approx(-0.07)


def test_correctness_drift_is_detected_independently():
    result = assess(_summary(0.95, correctness=0.80), {"Builtin.Correctness": 0.95}, CONFIG)
    assert [(v["type"], v["metric"]) for v in result["violations"]] == [
        ("drift", "Builtin.Correctness")
    ]


def test_first_run_has_no_baseline_and_cannot_drift():
    result = assess(_summary(0.95), {}, CONFIG)
    assert result == {"baseline": {}, "drift": {}, "violations": []}


def test_policy_is_read_from_lambda_environment():
    config = MonitorConfig.from_env({
        "EVAL_BUCKET": "b",
        "EVAL_FAITHFULNESS_THRESHOLD": "0.6",
        "EVAL_MAX_HALLUCINATION_RATE": "0.1",
        "EVAL_MIN_FAITHFULNESS": "0.9",
        "EVAL_MAX_METRIC_DROP": "0.02",
        "EVAL_DRIFT_METRICS": "Builtin.Faithfulness",
    })
    assert config.policy() == {
        "faithfulness_threshold": 0.6,
        "max_hallucination_rate": 0.1,
        "min_faithfulness": 0.9,
        "drift_metrics": ["Builtin.Faithfulness"],
        "max_metric_drop": 0.02,
        "baseline_runs": hm.BASELINE_RUNS,
    }


# ---------------------------------------------------------------------- start

def test_job_request_is_valid_for_the_bedrock_api():
    """Validate the request against boto3's own model of CreateEvaluationJob."""
    request = _monitor().build_job_request("factor-hallucination-20261218-060000")
    model = boto3.client("bedrock", region_name="us-west-2").meta.service_model
    validate_parameters(request, model.operation_model("CreateEvaluationJob").input_shape)

    assert request["applicationType"] == "RagEvaluation"
    automated = request["evaluationConfig"]["automated"]
    assert FAITHFULNESS in automated["datasetMetricConfigs"][0]["metricNames"]
    kb = request["inferenceConfig"]["ragConfigs"][0]["knowledgeBaseConfig"]
    assert kb["retrieveAndGenerateConfig"]["knowledgeBaseConfiguration"]["knowledgeBaseId"] == "KB12345678"
    assert request["outputDataConfig"]["s3Uri"] == "s3://factor-docs/evaluation/results/"


def test_start_submits_a_timestamped_job():
    monitor = _monitor()
    result = monitor.start_evaluation(now=NOW)
    assert result == {
        "started": True,
        "job_name": "factor-hallucination-20261218-060000",
        "job_arn": "arn:aws:bedrock:job/abc",
    }
    sent = monitor.bedrock.create_evaluation_job.call_args.kwargs
    assert sent["clientRequestToken"] == sent["jobName"]


def test_start_skips_when_a_run_is_in_progress():
    monitor = _monitor(jobs_by_status={"InProgress": [_job("factor-hallucination-x", "InProgress")]})
    result = monitor.start_evaluation(now=NOW)
    assert result["started"] is False
    monitor.bedrock.create_evaluation_job.assert_not_called()


def test_start_requires_configuration():
    with pytest.raises(MonitorNotConfigured, match="knowledge_base_id"):
        _monitor(config=MonitorConfig(bucket="b")).start_evaluation()


# -------------------------------------------------------------------- collect

def test_clean_run_is_logged_but_does_not_alert():
    name = "factor-hallucination-20261218-060000"
    s3 = FakeS3(_results(name, [_record(1.0), _record(1.0)]))
    monitor = _monitor(s3, {"Completed": [_job(name)]})

    result = monitor.collect_results(now=NOW)

    summary = result["summaries"][0]
    assert summary["verdict"] == "pass"
    assert summary["findings_count"] == 0
    detail_type, detail, entry = _event(monitor)
    assert detail_type == hm.EVENT_RUN_COMPLETED
    assert entry["Source"] == "factor.evaluation"
    assert s3.json("evaluation/summaries/latest.json")["job_name"] == name
    assert _metric_values(monitor)["HallucinationRate"] == 0.0


def test_hallucinations_are_written_to_findings_and_raise_a_detection_event():
    name = "factor-hallucination-20261218-060000"
    records = [_record(1.0)] * 8 + [_record(0.25, answer="The cap is $9 billion.")] * 2
    s3 = FakeS3(_results(name, records))
    monitor = _monitor(s3, {"Completed": [_job(name)]})

    summary = monitor.collect_results(now=NOW)["summaries"][0]

    assert summary["verdict"] == "breach"
    assert summary["hallucination_rate"] == 0.2
    assert {v["type"] for v in summary["violations"]} == {"hallucination_rate"}
    assert summary["findings_uri"] == f"s3://factor-docs/evaluation/findings/{name}.jsonl"

    findings = monitor.findings(name)
    assert len(findings) == 2
    assert findings[0]["generated_answer"] == "The cap is $9 billion."

    detail_type, detail, _ = _event(monitor)
    assert detail_type == hm.EVENT_DETECTED
    assert detail["findings_count"] == 2
    assert "20.0% of answers were hallucinated" in detail["what_happened"]
    assert detail["sample_findings"][0]["judge_explanation"] == "Unsupported claim."
    assert detail["policy"]["max_hallucination_rate"] == 0.05
    assert _metric_values(monitor)["PolicyViolations"] == 1.0


def test_few_hallucinations_within_limits_still_ask_for_review():
    name = "factor-hallucination-20261218-060000"
    s3 = FakeS3(_results(name, [_record(1.0)] * 39 + [_record(0.5)]))
    monitor = _monitor(s3, {"Completed": [_job(name)]})

    summary = monitor.collect_results(now=NOW)["summaries"][0]

    assert summary["violations"] == []
    assert summary["verdict"] == "review"
    assert _event(monitor)[0] == hm.EVENT_DETECTED


def test_drift_against_previous_runs_is_detected():
    name = "factor-hallucination-20261218-060000"
    history = {
        f"evaluation/summaries/factor-hallucination-2026121{d}-060000.json": json.dumps({
            "status": "Completed",
            "metrics": {FAITHFULNESS: 0.98, "Builtin.Correctness": 0.97},
        }).encode()
        for d in range(1, 4)
    }
    # Every answer is individually above the hallucination threshold, yet the
    # run as a whole has slipped against its baseline.
    s3 = FakeS3({**history, **_results(name, [_record(0.9, 0.97)] * 10)})
    monitor = _monitor(s3, {"Completed": [_job(name)]})

    summary = monitor.collect_results(now=NOW)["summaries"][0]

    assert summary["baseline"] == {FAITHFULNESS: 0.98, "Builtin.Correctness": 0.97}
    assert summary["drift"][FAITHFULNESS] == pytest.approx(-0.08)
    assert [(v["type"], v["metric"]) for v in summary["violations"]] == [("drift", FAITHFULNESS)]
    assert summary["verdict"] == "breach"
    assert _metric_values(monitor)["FaithfulnessDrift"] == pytest.approx(-0.08)


def test_failed_job_raises_a_failure_event_and_keeps_latest_untouched():
    name = "factor-hallucination-20261218-060000"
    s3 = FakeS3()
    monitor = _monitor(s3, {"Failed": [_job(name, "Failed")]})

    summary = monitor.collect_results(now=NOW)["summaries"][0]

    assert summary["status"] == "Failed"
    assert _event(monitor)[0] == hm.EVENT_JOB_FAILED
    assert _metric_values(monitor) == {"EvaluationJobFailures": 1.0}
    assert "evaluation/summaries/latest.json" not in s3.objects


def test_collect_is_idempotent():
    name = "factor-hallucination-20261218-060000"
    monitor = _monitor(FakeS3(_results(name, [_record(1.0)])), {"Completed": [_job(name)]})
    assert monitor.collect_results(now=NOW)["collected"] == 1
    assert monitor.collect_results(now=NOW)["collected"] == 0
    assert monitor.events.put_events.call_count == 1


def test_job_is_retried_when_the_event_cannot_be_published():
    name = "factor-hallucination-20261218-060000"
    s3 = FakeS3(_results(name, [_record(0.0)]))
    monitor = _monitor(s3, {"Completed": [_job(name)]})
    monitor.events.put_events.return_value = {"FailedEntryCount": 1, "Entries": [{"ErrorCode": "x"}]}

    with pytest.raises(RuntimeError, match="EventBridge rejected"):
        monitor.collect_results(now=NOW)
    # No summary was stored, so the next scheduled collection handles the job again.
    assert f"evaluation/summaries/{name}.json" not in s3.objects


def test_jobs_from_other_prefixes_are_ignored():
    monitor = _monitor(jobs_by_status={"Completed": [_job("other-factor-hallucination-job")]})
    assert monitor.collect_results(now=NOW)["collected"] == 0


def test_findings_rejects_foreign_job_names():
    with pytest.raises(ValueError):
        _monitor().findings("../../secrets")


def test_latest_summary_is_none_before_first_run():
    assert _monitor().latest_summary() is None
    assert _monitor().findings() == []


# -------------------------------------------------------------------- handler

def test_lambda_handler_dispatches_on_action(monkeypatch):
    calls = []

    class Stub:
        def __init__(self, config):
            pass

        def start_evaluation(self):
            calls.append("start")
            return {"started": True}

        def collect_results(self):
            calls.append("collect")
            return {"collected": 1, "summaries": [{"job_name": "j", "status": "Completed", "verdict": "pass"}]}

    monkeypatch.setattr(hm, "HallucinationMonitor", Stub)
    assert hm.lambda_handler({"action": "start"}) == {"started": True}
    assert hm.lambda_handler({"action": "collect"}) == {
        "collected": 1, "jobs": [{"job_name": "j", "verdict": "pass"}],
    }
    assert calls == ["start", "collect"]
    with pytest.raises(ValueError):
        hm.lambda_handler({"action": "delete-everything"})


# -------------------------------------------------------------------- dataset

def _load_builder():
    spec = importlib.util.spec_from_file_location(
        "build_eval_dataset", REPO_ROOT / "scripts" / "build_eval_dataset.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_golden_set_is_built_from_specs_in_the_bedrock_format(tmp_path):
    """Build a golden set from freshly generated specs; none is committed to the repository."""
    spec = importlib.util.spec_from_file_location(
        "generate_corpus_specs", REPO_ROOT / "scripts" / "generate_corpus_specs.py"
    )
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    generator.write_corpus(generator.generate_corpus(20260101), tmp_path)

    builder = _load_builder()
    prompts = builder.sample_evenly(
        builder.build_prompts(builder.load_documents(tmp_path / "specs")),
        builder.DEFAULT_MAX_PROMPTS,
    )
    output = tmp_path / "golden_set.jsonl"
    builder.write_dataset(prompts, output)

    written = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert written == prompts
    assert 0 < len(written) <= builder.DEFAULT_MAX_PROMPTS <= builder.BEDROCK_MAX_PROMPTS
    for line in written:
        (turn,) = line["conversationTurns"]
        assert turn["prompt"]["content"][0]["text"]
        assert turn["referenceResponses"][0]["content"][0]["text"]


def test_golden_set_skips_ambiguous_agreements_and_probes_missing_clauses():
    builder = _load_builder()
    doc = {
        "doc_type": "lease", "parties": ["A Co", "B Co"], "governing_law": "Texas",
        "liability_cap": None, "provisions_missing": ["force_majeure"],
    }
    prompts = builder.build_prompts([doc])
    texts = [p["conversationTurns"][0]["prompt"]["content"][0]["text"] for p in prompts]
    answers = [p["conversationTurns"][0]["referenceResponses"][0]["content"][0]["text"] for p in prompts]
    assert len(prompts) == 2
    assert "force majeure clause" in texts[1]
    assert answers[1].startswith("No.")
    # Two leases between the same parties cannot be told apart by the question.
    assert builder.build_prompts([doc, dict(doc)]) == []


# ------------------------------------------------------------------ on demand

def _load_runner():
    spec = importlib.util.spec_from_file_location(
        "run_evaluation", REPO_ROOT / "scripts" / "run_evaluation.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_on_demand_script_invokes_the_monitor_function():
    runner = _load_runner()
    client = MagicMock()
    client.invoke.return_value = {"Payload": io.BytesIO(b'{"started": true, "job_name": "j"}')}

    result = runner.invoke("start", runner.DEFAULT_FUNCTION_NAME, "us-west-2", client=client)

    assert result == {"started": True, "job_name": "j"}
    sent = client.invoke.call_args.kwargs
    assert sent["FunctionName"] == "factor-hallucination-monitor"
    assert json.loads(sent["Payload"]) == {"action": "start"}


def test_on_demand_script_surfaces_function_errors():
    runner = _load_runner()
    client = MagicMock()
    client.invoke.return_value = {
        "FunctionError": "Unhandled",
        "Payload": io.BytesIO(b'{"errorMessage": "missing settings"}'),
    }
    with pytest.raises(RuntimeError, match="missing settings"):
        runner.invoke("start", "f", None, client=client)
