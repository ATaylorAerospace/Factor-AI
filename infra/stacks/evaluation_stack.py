"""Evaluation stack — scheduled hallucination and drift monitoring for Factor.

Pipeline:

    On demand (scripts/run_evaluation.py), or an optional EventBridge
    schedule                      -> Lambda {"action": "start"}
        -> Bedrock RAG evaluation job: RetrieveAndGenerate on the contract
           Knowledge Base for every golden-set prompt, scored by a judge model
           (Builtin.Faithfulness and related metrics), results written to S3
    EventBridge schedule (30 min) -> Lambda {"action": "collect"}
        -> applies the drift policy to finished jobs, writes the hallucinated
           answers to S3, publishes CloudWatch metrics, and puts an event on
           the EventBridge bus
    EventBridge rule (every event)           -> CloudWatch Logs audit log
    EventBridge rule (detections, failures)  -> SNS topic -> reviewer

Bedrock publishes no EventBridge event when an evaluation job finishes (only
model-customization and batch-inference jobs do), so the second schedule polls
for completed jobs instead of reacting to a state change.

The drift policy (what counts as a hallucination, and how much hallucination
or drift is tolerated) is set by this stack's parameters and handed to the
Lambda function, which is the only place it is evaluated.
"""

from pathlib import Path

from constructs import Construct
import aws_cdk as cdk
from aws_cdk import (
    aws_cloudwatch as cloudwatch,
    aws_cloudwatch_actions as cloudwatch_actions,
    aws_events as events,
    aws_events_targets as targets,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_logs as logs,
    aws_sns as sns,
    aws_sns_subscriptions as subscriptions,
)

from stacks.settings import KnowledgeBaseSettings

EVALUATION_PREFIX = "evaluation/"
DATASET_KEY = f"{EVALUATION_PREFIX}datasets/golden_set.jsonl"
RESULTS_PREFIX = f"{EVALUATION_PREFIX}results/"
SUMMARIES_PREFIX = f"{EVALUATION_PREFIX}summaries/"
FINDINGS_PREFIX = f"{EVALUATION_PREFIX}findings/"
EVENT_SOURCE = "factor.evaluation"
EVENT_DETECTED = "Hallucination Or Drift Detected"
EVENT_JOB_FAILED = "Evaluation Job Failed"
AUDIT_LOG_GROUP = "/aws/events/factor/hallucination-monitoring"
JOB_PREFIX = "factor-hallucination"
MONITOR_FUNCTION_NAME = "factor-hallucination-monitor"

# Named start schedules. None (the default) creates no schedule: evaluation
# jobs are the only part of this stack with a real cost, so they run only
# when someone starts one.
START_SCHEDULES = {
    "on-demand": None,
    "daily": events.Schedule.cron(minute="0", hour="6"),
    "weekly": events.Schedule.cron(minute="0", hour="6", week_day="MON"),
    "monthly": events.Schedule.cron(minute="0", hour="6", day="1"),
}


def start_schedule_for(name: str | None) -> events.Schedule | None:
    """Resolve a schedule name from ``cdk deploy -c evaluation_schedule=…``."""
    key = (name or "on-demand").strip().lower()
    if key not in START_SCHEDULES:
        raise ValueError(
            f"Unknown evaluation_schedule {name!r}; choose one of {sorted(START_SCHEDULES)}"
        )
    return START_SCHEDULES[key]
METRIC_NAMESPACE = "Factor/Evaluation"

# Model that answers the golden-set questions (the model under test) and the
# judge that scores the answers. The judge must be one Bedrock supports as an
# evaluator model; both must be enabled for the account in this region.
DEFAULT_GENERATOR_MODEL = "us.anthropic.claude-sonnet-5-5"
DEFAULT_EVALUATOR_MODEL = "us.amazon.nova-pro-v1:0"

# The monitor module is deployed on its own: it imports only boto3, which the
# Lambda Python runtime provides, so there is nothing to bundle.
MONITOR_CODE_DIR = Path(__file__).resolve().parents[2] / "src" / "factor" / "evaluation"


class EvaluationStack(cdk.Stack):
    """EventBridge-scheduled Bedrock evaluation jobs with CloudWatch alarms."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        storage_stack,
        knowledge_base_stack,
        generator_model: str = DEFAULT_GENERATOR_MODEL,
        evaluator_model: str = DEFAULT_EVALUATOR_MODEL,
        start_schedule: events.Schedule | None = None,
        # Drift policy — see MonitorConfig in hallucination_monitor.py.
        faithfulness_threshold: float = 0.75,
        max_hallucination_rate: float = 0.05,
        min_faithfulness: float = 0.85,
        max_metric_drop: float = 0.05,
        alert_emails: list[str] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        bucket = storage_stack.documents_bucket
        # The active knowledge base (see active_knowledge_base in cdk.json).
        knowledge_base = knowledge_base_stack.knowledge_base
        kb_settings = KnowledgeBaseSettings.from_context(self.node)
        evaluation_job_arn = (
            f"arn:{self.partition}:bedrock:{self.region}:{self.account}:evaluation-job/*"
        )
        # Cross-region inference profiles ("us.…") route to foundation models
        # in other regions, so the model ARN's region is a wildcard.
        model_arns = [
            f"arn:{self.partition}:bedrock:*::foundation-model/*",
            f"arn:{self.partition}:bedrock:{self.region}:{self.account}:inference-profile/*",
        ]

        # --- Role Bedrock assumes to run each evaluation job ---
        self.evaluation_role = iam.Role(
            self, "EvaluationJobRole",
            assumed_by=iam.ServicePrincipal(
                "bedrock.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {"aws:SourceArn": evaluation_job_arn},
                },
            ),
            inline_policies={
                "EvaluationJobAccess": iam.PolicyDocument(
                    statements=[
                        iam.PolicyStatement(
                            sid="ListEvaluationBucket",
                            actions=["s3:ListBucket", "s3:GetBucketLocation"],
                            resources=[bucket.bucket_arn],
                        ),
                        iam.PolicyStatement(
                            sid="ReadGoldenSet",
                            actions=["s3:GetObject"],
                            resources=[bucket.arn_for_objects(f"{EVALUATION_PREFIX}datasets/*")],
                        ),
                        iam.PolicyStatement(
                            sid="WriteResults",
                            actions=[
                                "s3:GetObject",
                                "s3:PutObject",
                                "s3:AbortMultipartUpload",
                                "s3:ListBucketMultipartUploads",
                            ],
                            resources=[bucket.arn_for_objects(f"{RESULTS_PREFIX}*")],
                        ),
                        iam.PolicyStatement(
                            sid="InvokeGeneratorAndJudge",
                            actions=[
                                "bedrock:InvokeModel",
                                "bedrock:InvokeModelWithResponseStream",
                                "bedrock:GetInferenceProfile",
                            ],
                            resources=model_arns,
                        ),
                        iam.PolicyStatement(
                            sid="QueryKnowledgeBase",
                            actions=["bedrock:Retrieve", "bedrock:RetrieveAndGenerate"],
                            resources=[knowledge_base.attr_knowledge_base_arn],
                        ),
                    ],
                ),
            },
        )

        # --- Notifications: who is told to review a detection ---
        self.alert_topic = sns.Topic(
            self, "HallucinationAlerts",
            display_name="Factor hallucination monitoring",
            enforce_ssl=True,
        )
        for email in alert_emails or []:
            self.alert_topic.add_subscription(subscriptions.EmailSubscription(email))

        # --- Lambda: starts jobs and collects their results ---
        log_group = logs.LogGroup(
            self, "MonitorLogGroup",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        self.monitor_function = lambda_.Function(
            self, "HallucinationMonitor",
            # A fixed name, so the on-demand script can invoke it without a lookup.
            function_name=MONITOR_FUNCTION_NAME,
            description="Starts Bedrock evaluation jobs and publishes hallucination metrics",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="hallucination_monitor.lambda_handler",
            code=lambda_.Code.from_asset(
                str(MONITOR_CODE_DIR),
                exclude=["__pycache__", "*.pyc", "__init__.py"],
            ),
            timeout=cdk.Duration.minutes(5),
            memory_size=512,
            log_group=log_group,
            environment={
                "EVAL_BUCKET": bucket.bucket_name,
                "EVAL_KNOWLEDGE_BASE_ID": knowledge_base.attr_knowledge_base_id,
                "EVAL_RETRIEVAL_RESULTS": str(kb_settings.number_of_results),
                "EVAL_WARMUP_BUDGET_SECONDS": str(kb_settings.retry_budget_seconds),
                "EVAL_ROLE_ARN": self.evaluation_role.role_arn,
                "EVAL_GENERATOR_MODEL": generator_model,
                "EVAL_EVALUATOR_MODEL": evaluator_model,
                "EVAL_DATASET_KEY": DATASET_KEY,
                "EVAL_RESULTS_PREFIX": RESULTS_PREFIX,
                "EVAL_SUMMARIES_PREFIX": SUMMARIES_PREFIX,
                "EVAL_JOB_PREFIX": JOB_PREFIX,
                "EVAL_FINDINGS_PREFIX": FINDINGS_PREFIX,
                "EVAL_FAITHFULNESS_THRESHOLD": str(faithfulness_threshold),
                "EVAL_MAX_HALLUCINATION_RATE": str(max_hallucination_rate),
                "EVAL_MIN_FAITHFULNESS": str(min_faithfulness),
                "EVAL_MAX_METRIC_DROP": str(max_metric_drop),
            },
        )

        self.monitor_function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ManageEvaluationJobs",
                actions=[
                    "bedrock:CreateEvaluationJob",
                    "bedrock:GetEvaluationJob",
                    "bedrock:StopEvaluationJob",
                ],
                resources=[
                    evaluation_job_arn,
                    knowledge_base.attr_knowledge_base_arn,
                    *model_arns,
                ],
            )
        )
        self.monitor_function.add_to_role_policy(
            iam.PolicyStatement(
                sid="WarmUpKnowledgeBase",
                actions=["bedrock:Retrieve"],
                resources=[knowledge_base.attr_knowledge_base_arn],
            )
        )
        self.monitor_function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ListEvaluationJobs",
                actions=["bedrock:ListEvaluationJobs"],
                resources=["*"],  # list actions do not support resource-level scoping
            )
        )
        self.monitor_function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PassEvaluationRoleToBedrock",
                actions=["iam:PassRole"],
                resources=[self.evaluation_role.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "bedrock.amazonaws.com"}},
            )
        )
        self.monitor_function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ListEvaluationObjects",
                actions=["s3:ListBucket"],
                resources=[bucket.bucket_arn],
                conditions={"StringLike": {"s3:prefix": [f"{EVALUATION_PREFIX}*"]}},
            )
        )
        self.monitor_function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadResults",
                actions=["s3:GetObject"],
                resources=[bucket.arn_for_objects(f"{EVALUATION_PREFIX}*")],
            )
        )
        self.monitor_function.add_to_role_policy(
            iam.PolicyStatement(
                sid="WriteSummariesAndFindings",
                actions=["s3:PutObject"],
                resources=[
                    bucket.arn_for_objects(f"{SUMMARIES_PREFIX}*"),
                    bucket.arn_for_objects(f"{FINDINGS_PREFIX}*"),
                ],
            )
        )
        self.monitor_function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PublishMonitoringEvents",
                actions=["events:PutEvents"],
                resources=[
                    f"arn:{self.partition}:events:{self.region}:{self.account}:event-bus/default",
                ],
                conditions={"StringEquals": {"events:source": EVENT_SOURCE}},
            )
        )
        self.monitor_function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PublishEvaluationMetrics",
                actions=["cloudwatch:PutMetricData"],
                resources=["*"],  # PutMetricData is scoped by namespace, not ARN
                conditions={"StringEquals": {"cloudwatch:namespace": METRIC_NAMESPACE}},
            )
        )

        # --- EventBridge schedules ---
        # Starting a job is on demand unless a schedule was asked for.
        self.start_rule = None
        if start_schedule is not None:
            self.start_rule = events.Rule(
                self, "StartEvaluationSchedule",
                description="Start a Bedrock hallucination evaluation job on a schedule",
                schedule=start_schedule,
                targets=[
                    targets.LambdaFunction(
                        self.monitor_function,
                        event=events.RuleTargetInput.from_object({"action": "start"}),
                        retry_attempts=2,
                    ),
                ],
            )
        # Collection always runs: it is what logs findings and alerts
        # reviewers, and when no job has finished it makes one list call.
        self.collect_rule = events.Rule(
            self, "CollectResultsSchedule",
            description="Collect finished evaluation jobs and publish hallucination metrics",
            schedule=events.Schedule.rate(cdk.Duration.minutes(30)),
            targets=[
                targets.LambdaFunction(
                    self.monitor_function,
                    event=events.RuleTargetInput.from_object({"action": "collect"}),
                    retry_attempts=2,
                ),
            ],
        )

        # --- EventBridge routing of the monitor's own events ---
        # Every run, clean or not, is appended to an audit log.
        self.audit_log_group = logs.LogGroup(
            self, "MonitoringAuditLog",
            log_group_name=AUDIT_LOG_GROUP,
            retention=logs.RetentionDays.ONE_YEAR,
            removal_policy=cdk.RemovalPolicy.RETAIN,
        )
        self.audit_rule = events.Rule(
            self, "LogMonitoringEvents",
            description="Write every hallucination-monitoring event to the audit log",
            event_pattern=events.EventPattern(source=[EVENT_SOURCE]),
            targets=[targets.CloudWatchLogGroup(self.audit_log_group)],
        )

        # Detections and failed jobs also notify a reviewer.
        field = events.EventField.from_path
        self.alert_rule = events.Rule(
            self, "AlertOnDetection",
            description="Notify reviewers of hallucinations, drift, or a failed evaluation job",
            event_pattern=events.EventPattern(
                source=[EVENT_SOURCE],
                detail_type=[EVENT_DETECTED, EVENT_JOB_FAILED],
            ),
            targets=[
                targets.SnsTopic(
                    self.alert_topic,
                    message=events.RuleTargetInput.from_multiline_text(
                        "\n".join([
                            f"Factor hallucination monitoring: {field('$.detail-type')}",
                            "",
                            f"Verdict:            {field('$.detail.verdict')}",
                            f"What happened:      {field('$.detail.what_happened')}",
                            f"Hallucination rate: {field('$.detail.hallucination_rate')}",
                            f"Answers to review:  {field('$.detail.findings_count')}",
                            f"Findings file:      {field('$.detail.findings_uri')}",
                            f"Evaluation job:     {field('$.detail.job_name')}",
                            f"Job status:         {field('$.detail.status')}",
                            "",
                            "Review the findings file (each line is one hallucinated answer "
                            "with the judge's explanation), or call "
                            "GET /api/v1/evaluation/hallucination/findings.",
                            f"The full event is in the log group {AUDIT_LOG_GROUP}.",
                            "Remediation steps: README, section "
                            "'Hallucination & Drift Monitoring'.",
                        ])
                    ),
                ),
            ],
        )

        # The one failure the events above cannot report: the monitor itself
        # not running, in which case no event is ever published.
        self.monitor_error_alarm = cloudwatch.Alarm(
            self, "MonitorErrorAlarm",
            alarm_description="The hallucination monitor Lambda function is failing",
            metric=self.monitor_function.metric_errors(period=cdk.Duration.hours(1)),
            threshold=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            evaluation_periods=1,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self.monitor_error_alarm.add_alarm_action(cloudwatch_actions.SnsAction(self.alert_topic))

        cdk.CfnOutput(self, "AlertTopicArn", value=self.alert_topic.topic_arn)
        cdk.CfnOutput(self, "MonitorFunctionName", value=self.monitor_function.function_name)
        cdk.CfnOutput(self, "EvaluationRoleArn", value=self.evaluation_role.role_arn)
        cdk.CfnOutput(self, "GoldenSetLocation", value=f"s3://{bucket.bucket_name}/{DATASET_KEY}")
        cdk.CfnOutput(self, "MetricNamespace", value=METRIC_NAMESPACE)
        cdk.CfnOutput(self, "AuditLogGroup", value=self.audit_log_group.log_group_name)
        cdk.CfnOutput(
            self, "FindingsLocation",
            value=f"s3://{bucket.bucket_name}/{FINDINGS_PREFIX}",
        )
