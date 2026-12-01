#!/usr/bin/env python3
"""CDK app entry point. Run CDK commands from this folder: cdk synth / cdk deploy / cdk destroy."""

import sys
from pathlib import Path

import aws_cdk as cdk

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_lambda import build  # noqa: E402

from invoice_stack import InvoicePipelineStack  # noqa: E402

app = cdk.App()
InvoicePipelineStack(
    app, "InvoicePipelineStack",
    lambda_code_dir=str(build()),
    env=cdk.Environment(account="456966189523", region="us-east-2"),
)
cdk.Tags.of(app).add("project", "invoice-pipeline")   # tag everything, so costs are easy to find
app.synth()
