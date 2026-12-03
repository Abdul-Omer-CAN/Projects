"""CDK stack for milestone 3: S3 -> EventBridge -> Step Functions workflow.

    S3 upload (.pdf) ──▶ EventBridge rule ──▶ Step Functions:

      [Check duplicate] ── duplicate ──▶ Already processed (end)
            │
      [Extract] ── TransientAIError ──▶ retry 5s, 10s, 20s
            │    ── anything else / retries used up ──▶ [Send to dead-letter queue] ──▶ Failed
      [Validate]
            │
      [Store]   (both outcomes are saved, with their status)
            │
        ◇ status?
        ├─ valid ─────────▶ Done
        └─ needs_review ──▶ [Email reviewer (SNS)] ──▶ Done

Everything here is created by `cdk deploy` and removed by `cdk destroy`.
Review emails go to the address passed at deploy time:  cdk deploy -c alertEmail=you@example.com
"""

from aws_cdk import (
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_cloudwatch as cloudwatch,
    aws_cloudwatch_actions as cw_actions,
    aws_dynamodb as dynamodb,
    aws_events as events,
    aws_events_targets as targets,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_logs as logs,
    aws_s3 as s3,
    aws_sns as sns,
    aws_sns_subscriptions as subs,
    aws_sqs as sqs,
    aws_stepfunctions as sfn,
    aws_stepfunctions_tasks as tasks,
)
from constructs import Construct

MODEL_ID = "us.anthropic.claude-haiku-4-5-20251001-v1:0"     # US cross-region inference profile
FOUNDATION_MODEL = "anthropic.claude-haiku-4-5-20251001-v1:0"


class InvoicePipelineStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, *, lambda_code_dir: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # ================= Storage =================
        inbox = s3.Bucket(
            self, "InvoiceInbox",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            event_bridge_enabled=True,               # M3: uploads go to EventBridge, not straight to a Lambda
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )
        table = dynamodb.Table(
            self, "Invoices",
            partition_key=dynamodb.Attribute(name="invoice_id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=RemovalPolicy.DESTROY,
        )

        # ================= Failure handling and alerts =================
        dead_letter_queue = sqs.Queue(
            self, "FailedInvoices",
            retention_period=Duration.days(14),      # failed invoices wait up to 14 days for a replay
            encryption=sqs.QueueEncryption.SQS_MANAGED,
            enforce_ssl=True,
        )
        alerts = sns.Topic(self, "InvoiceAlerts", display_name="Invoice pipeline alerts")
        alert_email = self.node.try_get_context("alertEmail")
        if alert_email:
            alerts.add_subscription(subs.EmailSubscription(alert_email))

        # Fires ONCE when the dead-letter queue goes from empty to not empty
        dlq_alarm = cloudwatch.Alarm(
            self, "FailedInvoicesAlarm",
            metric=dead_letter_queue.metric_approximate_number_of_messages_visible(period=Duration.minutes(1)),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            alarm_description="An invoice failed processing and is waiting in the dead-letter queue.",
        )
        dlq_alarm.add_alarm_action(cw_actions.SnsAction(alerts))

        # ================= One Lambda per step =================
        code = lambda_.Code.from_asset(lambda_code_dir)

        def step_function(name: str, handler: str, memory: int, timeout_s: int, env: dict) -> lambda_.Function:
            log_group = logs.LogGroup(self, f"{name}Logs", retention=logs.RetentionDays.TWO_WEEKS,
                                      removal_policy=RemovalPolicy.DESTROY)
            return lambda_.Function(
                self, name,
                runtime=lambda_.Runtime.PYTHON_3_13,
                handler=f"invoice_pipeline.steps.{handler}",
                code=code,
                memory_size=memory,
                timeout=Duration.seconds(timeout_s),
                log_group=log_group,
                environment=env,
            )

        check_fn = step_function("CheckDuplicateFn", "check_duplicate", 256, 15, {"TABLE_NAME": table.table_name})
        extract_fn = step_function("ExtractFn", "extract", 1024, 60,
                                   {"MODEL_ID": MODEL_ID, "BEDROCK_REGION": self.region})
        validate_fn = step_function("ValidateFn", "validate", 256, 15, {})
        store_fn = step_function("StoreFn", "store", 256, 15, {"TABLE_NAME": table.table_name})

        # Least privilege, per step
        inbox.grant_read(check_fn)
        table.grant(check_fn, "dynamodb:GetItem")                     # check: read only
        inbox.grant_read(extract_fn)
        extract_fn.add_to_role_policy(iam.PolicyStatement(           # extract: the only step that can call Claude
            actions=["bedrock:InvokeModel"],
            resources=[
                f"arn:aws:bedrock:{self.region}:{self.account}:inference-profile/{MODEL_ID}",
                f"arn:aws:bedrock:*::foundation-model/{FOUNDATION_MODEL}",
            ],
        ))
        table.grant(store_fn, "dynamodb:PutItem")                     # store: write only
        # validate gets no AWS permissions at all: it only does math on the data it's given

        # ================= The workflow =================
        def task(name: str, fn: lambda_.Function) -> tasks.LambdaInvoke:
            return tasks.LambdaInvoke(self, name, lambda_function=fn, payload_response_only=True)

        check = task("Check duplicate", check_fn)
        extract = task("Extract", extract_fn)
        validate = task("Validate", validate_fn)
        store = task("Store", store_fn)

        # Temporary errors only: retry with exponential backoff (5s, 10s, 20s)
        extract.add_retry(errors=["TransientAIError"], interval=Duration.seconds(5),
                          max_attempts=3, backoff_rate=2)

        # Anything that still fails -> dead-letter queue, keeping the original input plus the error
        send_to_dlq = tasks.SqsSendMessage(
            self, "Send to dead-letter queue",
            queue=dead_letter_queue,
            message_body=sfn.TaskInput.from_object({
                "bucket": sfn.JsonPath.string_at("$.bucket"),
                "key": sfn.JsonPath.string_at("$.key"),
                "error": sfn.JsonPath.object_at("$.error"),
            }),
        ).next(sfn.Fail(self, "Failed", cause="Invoice processing failed; see the dead-letter queue."))
        for step in (check, extract, validate, store):
            step.add_catch(send_to_dlq, errors=["States.ALL"], result_path="$.error")

        notify_reviewer = tasks.SnsPublish(
            self, "Email reviewer",
            topic=alerts,
            subject="Invoice needs review",
            message=sfn.TaskInput.from_text(sfn.JsonPath.format(
                "Invoice {} needs review. Issues: {}",
                sfn.JsonPath.string_at("$.key"),
                sfn.JsonPath.json_to_string(sfn.JsonPath.object_at("$.issues")),
            )),
        )
        done = sfn.Succeed(self, "Done")

        definition = (
            check.next(
                sfn.Choice(self, "Already processed?")
                .when(sfn.Condition.boolean_equals("$.duplicate", True), sfn.Succeed(self, "Skipped duplicate"))
                .otherwise(
                    extract.next(validate).next(store).next(
                        sfn.Choice(self, "Needs review?")
                        .when(sfn.Condition.string_equals("$.status", "needs_review"), notify_reviewer.next(done))
                        .otherwise(done)
                    )
                )
            )
        )
        workflow = sfn.StateMachine(
            self, "InvoiceWorkflow",
            definition_body=sfn.DefinitionBody.from_chainable(definition),
            timeout=Duration.minutes(5),
        )

        # ================= Trigger: .pdf uploaded to the inbox -> start the workflow =================
        events.Rule(
            self, "InvoiceUploaded",
            event_pattern=events.EventPattern(
                source=["aws.s3"],
                detail_type=["Object Created"],
                detail={
                    "bucket": {"name": [inbox.bucket_name]},
                    "object": {"key": [{"suffix": ".pdf"}]},
                },
            ),
            targets=[targets.SfnStateMachine(
                workflow,
                input=events.RuleTargetInput.from_object({
                    "bucket": events.EventField.from_path("$.detail.bucket.name"),
                    "key": events.EventField.from_path("$.detail.object.key"),
                }),
            )],
        )

        # ================= Outputs =================
        CfnOutput(self, "InboxBucketName", value=inbox.bucket_name)
        CfnOutput(self, "InvoicesTableName", value=table.table_name)
        CfnOutput(self, "WorkflowArn", value=workflow.state_machine_arn)
        CfnOutput(self, "DeadLetterQueueUrl", value=dead_letter_queue.queue_url)
        CfnOutput(self, "AlertsTopicArn", value=alerts.topic_arn)
        CfnOutput(self, "ExtractFunctionRoleName", value=extract_fn.role.role_name)
