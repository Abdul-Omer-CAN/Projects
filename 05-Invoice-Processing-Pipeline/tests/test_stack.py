"""Infrastructure tests: build the CDK stack in memory and check its key rules.

No AWS calls, nothing deployed. Skipped if aws-cdk-lib isn't installed.
"""

import json
import sys
from pathlib import Path

import pytest

cdk = pytest.importorskip("aws_cdk")
from aws_cdk.assertions import Match, Template  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra"))
from invoice_stack import InvoicePipelineStack  # noqa: E402


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    code_dir = tmp_path_factory.mktemp("lambda")
    (code_dir / "placeholder.py").write_text("")   # real code isn't needed to check the infrastructure
    app = cdk.App(context={"alertEmail": "reviewer@example.com"})
    stack = InvoicePipelineStack(app, "TestStack", lambda_code_dir=str(code_dir),
                                 env=cdk.Environment(account="123456789012", region="us-east-2"))
    return Template.from_stack(stack)


def workflow_definition(template) -> dict:
    machine = next(iter(template.find_resources("AWS::StepFunctions::StateMachine").values()))
    parts = machine["Properties"]["DefinitionString"]["Fn::Join"][1]
    text = "".join(p if isinstance(p, str) else "X" for p in parts)
    return json.loads(text)


def test_four_step_lambdas_exist(template):
    handlers = {fn["Properties"]["Handler"] for fn in template.find_resources("AWS::Lambda::Function").values()
                if "Handler" in fn["Properties"] and fn["Properties"]["Handler"].startswith("invoice_pipeline")}
    assert handlers == {f"invoice_pipeline.steps.{h}" for h in ("check_duplicate", "extract", "validate", "store")}


def test_only_transient_errors_are_retried(template):
    states = workflow_definition(template)["States"]
    retries = [r for r in states["Extract"]["Retry"] if "TransientAIError" in r["ErrorEquals"]]
    assert retries and retries[0]["MaxAttempts"] == 3 and retries[0]["BackoffRate"] == 2
    for name in ("Check duplicate", "Extract", "Validate", "Store"):
        catch = states[name]["Catch"][0]
        assert catch["ErrorEquals"] == ["States.ALL"] and catch["Next"] == "Send to dead-letter queue"


def test_routing_choices(template):
    states = workflow_definition(template)["States"]
    assert states["Already processed?"]["Type"] == "Choice"
    assert states["Needs review?"]["Choices"][0]["Next"] == "Email reviewer"


def test_only_extract_can_call_bedrock(template):
    policies = template.find_resources("AWS::IAM::Policy")
    with_bedrock = [name for name, p in policies.items()
                    if "bedrock:InvokeModel" in json.dumps(p["Properties"]["PolicyDocument"])]
    assert len(with_bedrock) == 1 and with_bedrock[0].startswith("Extract")


def test_upload_rule_starts_workflow_for_pdfs_only(template):
    template.has_resource_properties("AWS::Events::Rule", {
        "EventPattern": Match.object_like({
            "source": ["aws.s3"],
            "detail-type": ["Object Created"],
            "detail": Match.object_like({"object": {"key": [{"suffix": ".pdf"}]}}),
        }),
    })


def test_review_email_subscription_and_dlq_alarm(template):
    template.has_resource_properties("AWS::SNS::Subscription", {"Protocol": "email",
                                                                "Endpoint": "reviewer@example.com"})
    template.resource_count_is("AWS::SQS::Queue", 1)
    template.has_resource_properties("AWS::CloudWatch::Alarm", {"Threshold": 1})
