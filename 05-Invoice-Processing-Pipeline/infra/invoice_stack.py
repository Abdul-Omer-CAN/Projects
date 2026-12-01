"""CDK stack for milestone 2: S3 inbox -> Lambda -> DynamoDB.

Everything here is created by `cdk deploy` and removed by `cdk destroy`.
"""

from aws_cdk import (
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_dynamodb as dynamodb,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_logs as logs,
    aws_s3 as s3,
    aws_s3_notifications as s3n,
)
from constructs import Construct

MODEL_ID = "us.anthropic.claude-haiku-4-5-20251001-v1:0"     # US cross-region inference profile
FOUNDATION_MODEL = "anthropic.claude-haiku-4-5-20251001-v1:0"


class InvoicePipelineStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, *, lambda_code_dir: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # --- S3 inbox: where invoices are uploaded -------------------------------------
        inbox = s3.Bucket(
            self, "InvoiceInbox",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,   # never public
            encryption=s3.BucketEncryption.S3_MANAGED,            # encrypted at rest, free
            enforce_ssl=True,                                     # HTTPS only
            removal_policy=RemovalPolicy.DESTROY,                 # demo project: `cdk destroy` cleans up
            auto_delete_objects=True,
        )

        # --- DynamoDB: one record per invoice, keyed by the file's SHA-256 hash ---------
        table = dynamodb.Table(
            self, "Invoices",
            partition_key=dynamodb.Attribute(name="invoice_id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,    # pay per request: $0 when idle
            removal_policy=RemovalPolicy.DESTROY,
        )

        # --- Lambda: extract -> validate -> store ----------------------------------------
        log_group = logs.LogGroup(
            self, "ProcessInvoiceLogs",
            retention=logs.RetentionDays.TWO_WEEKS,               # don't keep (and pay for) logs forever
            removal_policy=RemovalPolicy.DESTROY,
        )
        process_fn = lambda_.Function(
            self, "ProcessInvoice",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="invoice_pipeline.handler.handler",
            code=lambda_.Code.from_asset(lambda_code_dir),
            memory_size=1024,                                     # PDF rendering needs some memory
            timeout=Duration.seconds(60),
            log_group=log_group,
            environment={
                "TABLE_NAME": table.table_name,
                "MODEL_ID": MODEL_ID,
                "BEDROCK_REGION": self.region,
            },
        )

        # --- Least-privilege permissions ----------------------------------------------
        inbox.grant_read(process_fn)                                          # read invoices only
        table.grant(process_fn, "dynamodb:GetItem", "dynamodb:PutItem")      # no delete, no scan
        process_fn.add_to_role_policy(iam.PolicyStatement(                   # this one model only
            actions=["bedrock:InvokeModel"],
            resources=[
                f"arn:aws:bedrock:{self.region}:{self.account}:inference-profile/{MODEL_ID}",
                f"arn:aws:bedrock:*::foundation-model/{FOUNDATION_MODEL}",
            ],
        ))

        # --- Trigger: every new .pdf in the inbox runs the Lambda -----------------------
        inbox.add_event_notification(
            s3.EventType.OBJECT_CREATED,
            s3n.LambdaDestination(process_fn),
            s3.NotificationKeyFilter(suffix=".pdf"),
        )

        # --- Names printed after deploy, for testing from the CLI ----------------------
        CfnOutput(self, "InboxBucketName", value=inbox.bucket_name)
        CfnOutput(self, "InvoicesTableName", value=table.table_name)
        CfnOutput(self, "ProcessFunctionName", value=process_fn.function_name)
        CfnOutput(self, "ProcessFunctionRoleName", value=process_fn.role.role_name)
