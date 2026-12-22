"""Infrastructure tests: EventBridge-scheduled Bedrock evaluation with logging and alerts."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

cdk = pytest.importorskip("aws_cdk", reason="aws-cdk-lib not installed (pip install .[infra])")

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra"))

from aws_cdk.assertions import Match, Template  # noqa: E402

from stacks.evaluation_stack import (  # noqa: E402
    AUDIT_LOG_GROUP,
    MONITOR_FUNCTION_NAME,
    EvaluationStack,
    start_schedule_for,
)
from stacks.guards import enforce_allowed_vector_stores  # noqa: E402
from stacks.aurora_stack import AuroraStack  # noqa: E402
from stacks.knowledge_base_stack import KnowledgeBaseStack  # noqa: E402
from stacks.settings import KnowledgeBaseSettings  # noqa: E402
from stacks.storage_stack import StorageStack  # noqa: E402

from factor.evaluation import hallucination_monitor as hm  # noqa: E402

ENV = cdk.Environment(account="123456789012", region="us-west-2")


def _synth(schedule_name=None):
    app = cdk.App()
    storage = StorageStack(app, "TestStorage", env=ENV)
    kb_settings = KnowledgeBaseSettings.from_context(app.node)
    aurora = AuroraStack(app, "TestAurora", env=ENV, settings=kb_settings)
    kb = KnowledgeBaseStack(
        app, "TestKnowledgeBase", env=ENV, storage_stack=storage,
        aurora_stack=aurora, settings=kb_settings,
    )
    stack = EvaluationStack(
        app, "TestEvaluation", env=ENV, storage_stack=storage, knowledge_base_stack=kb,
        alert_emails=["reviewer@example.com"],
        start_schedule=start_schedule_for(schedule_name),
    )
    enforce_allowed_vector_stores(app)
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def template():
    """The default deployment: evaluation jobs run on demand."""
    return _synth()


def _schedules(template):
    return {
        r["Targets"][0]["Input"]: r["ScheduleExpression"]
        for r in _rules(template) if "ScheduleExpression" in r
    }


def _rules(template):
    return [r["Properties"] for r in template.find_resources("AWS::Events::Rule").values()]


def test_default_is_on_demand_with_no_start_schedule(template):
    """Nothing starts a paid evaluation job unless a person does."""
    assert _schedules(template) == {'{"action":"collect"}': "rate(30 minutes)"}
    template.has_resource_properties(
        "AWS::Lambda::Function", {"FunctionName": MONITOR_FUNCTION_NAME}
    )


@pytest.mark.parametrize("name, expression", [
    ("daily", "cron(0 6 * * ? *)"),
    ("weekly", "cron(0 6 ? * MON *)"),
    ("monthly", "cron(0 6 1 * ? *)"),
])
def test_a_start_schedule_can_be_opted_into(name, expression):
    assert _schedules(_synth(name)) == {
        '{"action":"start"}': expression,
        '{"action":"collect"}': "rate(30 minutes)",
    }


def test_unknown_schedule_name_is_rejected():
    with pytest.raises(ValueError, match="evaluation_schedule"):
        start_schedule_for("hourly")


def test_every_monitoring_event_is_written_to_the_audit_log(template):
    template.has_resource_properties(
        "AWS::Logs::LogGroup", {"LogGroupName": AUDIT_LOG_GROUP, "RetentionInDays": 365}
    )
    (rule,) = [r for r in _rules(template) if r.get("EventPattern") == {"source": [hm.EVENT_SOURCE]}]
    assert "logs" in json.dumps(rule["Targets"][0]["Arn"])


def test_detections_and_failures_alert_reviewers(template):
    (rule,) = [r for r in _rules(template) if "detail-type" in r.get("EventPattern", {})]
    assert rule["EventPattern"] == {
        "source": [hm.EVENT_SOURCE],
        "detail-type": [hm.EVENT_DETECTED, hm.EVENT_JOB_FAILED],
    }
    target = rule["Targets"][0]
    assert "Ref" in target["Arn"]  # the SNS alert topic
    paths = target["InputTransformer"]["InputPathsMap"].values()
    assert "$.detail.findings_uri" in paths and "$.detail.what_happened" in paths
    template.has_resource_properties(
        "AWS::SNS::Subscription", {"Protocol": "email", "Endpoint": "reviewer@example.com"}
    )


def test_clean_runs_do_not_alert(template):
    (rule,) = [r for r in _rules(template) if "detail-type" in r.get("EventPattern", {})]
    assert hm.EVENT_RUN_COMPLETED not in rule["EventPattern"]["detail-type"]


def test_drift_policy_is_passed_to_the_monitor(template):
    template.has_resource_properties("AWS::Lambda::Function", {
        "Handler": "hallucination_monitor.lambda_handler",
        "Environment": {"Variables": Match.object_like({
            "EVAL_FAITHFULNESS_THRESHOLD": "0.75",
            "EVAL_MAX_HALLUCINATION_RATE": "0.05",
            "EVAL_MIN_FAITHFULNESS": "0.85",
            "EVAL_MAX_METRIC_DROP": "0.05",
            "EVAL_FINDINGS_PREFIX": "evaluation/findings/",
        })},
    })


def test_stack_defaults_match_the_monitor_defaults():
    """One definition of drift: the stack's defaults must equal the module's."""
    import inspect

    defaults = {
        name: p.default for name, p in inspect.signature(EvaluationStack.__init__).parameters.items()
    }
    config = hm.MonitorConfig(bucket="b")
    for field in ("faithfulness_threshold", "max_hallucination_rate", "min_faithfulness", "max_metric_drop"):
        assert defaults[field] == getattr(config, field), field


def test_evaluation_role_is_assumable_only_by_bedrock_evaluation_jobs(template):
    roles = template.find_resources("AWS::IAM::Role", {
        "Properties": {"AssumeRolePolicyDocument": {"Statement": Match.array_with([
            Match.object_like({"Principal": {"Service": "bedrock.amazonaws.com"}}),
        ])}},
    })
    (role,) = roles.values()
    statement = role["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]
    assert statement["Condition"]["StringEquals"] == {"aws:SourceAccount": "123456789012"}
    assert ":evaluation-job/*" in json.dumps(statement["Condition"]["ArnLike"]["aws:SourceArn"])
    actions = {
        a for s in role["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
    }
    assert {"bedrock:Retrieve", "bedrock:RetrieveAndGenerate", "bedrock:InvokeModel"} <= actions


def test_monitor_permissions_are_scoped(template):
    policies = template.find_resources("AWS::IAM::Policy")
    statements = {
        s["Sid"]: s
        for policy in policies.values()
        for s in policy["Properties"]["PolicyDocument"]["Statement"]
        if "Sid" in s
    }
    assert statements["PassEvaluationRoleToBedrock"]["Condition"] == {
        "StringEquals": {"iam:PassedToService": "bedrock.amazonaws.com"}
    }
    assert statements["PublishMonitoringEvents"]["Condition"] == {
        "StringEquals": {"events:source": hm.EVENT_SOURCE}
    }
    assert statements["PublishEvaluationMetrics"]["Condition"] == {
        "StringEquals": {"cloudwatch:namespace": hm.METRIC_NAMESPACE}
    }
    assert "s3:DeleteObject" not in json.dumps(policies)


def test_monitor_failure_has_its_own_alarm(template):
    template.resource_count_is("AWS::CloudWatch::Alarm", 1)
    template.has_resource_properties("AWS::CloudWatch::Alarm", {"MetricName": "Errors"})
