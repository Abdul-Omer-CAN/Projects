"""Helper for testing the deployed pipeline, so you never type long AWS names.

It looks up the bucket and table names from the deployed CloudFormation stack.

Usage (from the project folder):
    python scripts/pipeline.py upload data/generated/pdfs/invoice_002.pdf [more files...]
    python scripts/pipeline.py status          # every invoice and its status
    python scripts/pipeline.py issues          # why flagged invoices were flagged
    python scripts/pipeline.py protect         # point the $1 emergency stop at the Extract Lambda's role
    python scripts/pipeline.py failed          # show invoices waiting in the dead-letter queue
"""

import json

import sys
from pathlib import Path

import boto3

REGION = "us-east-2"
STACK = "InvoicePipelineStack"


def stack_outputs() -> dict:
    stack = boto3.client("cloudformation", region_name=REGION).describe_stacks(StackName=STACK)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}


def upload(files: list[str]) -> None:
    bucket = stack_outputs()["InboxBucketName"]
    s3 = boto3.client("s3", region_name=REGION)
    for f in files:
        path = Path(f)
        s3.upload_file(str(path), bucket, path.name)
        print(f"Uploaded {path.name} -> s3://{bucket}/{path.name}")
    print("Processing takes ~10-15 seconds. Then run: python scripts/pipeline.py status")


def all_items() -> list[dict]:
    table = boto3.resource("dynamodb", region_name=REGION).Table(stack_outputs()["InvoicesTableName"])
    items, kwargs = [], {}
    while True:
        page = table.scan(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def status() -> None:
    items = sorted(all_items(), key=lambda i: i.get("processed_at", ""))
    if not items:
        print("No invoices processed yet.")
        return
    print(f"{'FILE':<24}{'STATUS':<15}{'VENDOR':<30}{'TOTAL':>12}")
    for i in items:
        f = i.get("fields", {})
        print(f"{i['source_key']:<24}{i['status']:<15}{(f.get('vendor_name') or '-'):<30}{(f.get('total') or '-'):>12}")
    print(f"\n{len(items)} invoice(s)")


def issues() -> None:
    flagged = [i for i in all_items() if i["status"] == "needs_review"]
    if not flagged:
        print("No flagged invoices.")
    for i in flagged:
        print(f"{i['source_key']}:")
        for issue in i.get("issues", []):
            print(f"  [{issue['code']}] {issue['message']}")


BUDGET_NAME = "InvoiceProject-1-Dollar-Stop"


def protect() -> None:
    """Make the $1 budget action also block the Lambda that calls Bedrock (not just your IAM user)."""
    role = stack_outputs()["ExtractFunctionRoleName"]
    account = boto3.client("sts").get_caller_identity()["Account"]
    budgets = boto3.client("budgets", region_name="us-east-1")   # Budgets is a global service

    actions = budgets.describe_budget_actions_for_budget(AccountId=account, BudgetName=BUDGET_NAME)["Actions"]
    iam_actions = [a for a in actions if "IamActionDefinition" in a["Definition"]]
    if not iam_actions:
        print(f"No IAM-policy action found on budget '{BUDGET_NAME}'.")
        return

    for action in iam_actions:
        definition = action["Definition"]["IamActionDefinition"]
        # Drop roles from earlier deploys of this stack (they no longer exist), keep anything else
        roles = [r for r in definition.get("Roles", []) if not r.startswith(STACK + "-") or r == role]
        if role in roles and roles == definition.get("Roles", []):
            print(f"Already protected: {role} is a target of action {action['ActionId']}.")
            continue
        definition["Roles"] = roles if role in roles else roles + [role]
        budgets.update_budget_action(
            AccountId=account, BudgetName=BUDGET_NAME, ActionId=action["ActionId"],
            Definition={"IamActionDefinition": definition},
        )
        print(f"Added {role} to action {action['ActionId']}.")
        print(f"Targets now: users={definition.get('Users', [])} roles={definition['Roles']}")


def failed() -> None:
    """Peek at the dead-letter queue (messages stay in the queue)."""
    sqs = boto3.client("sqs", region_name=REGION)
    url = stack_outputs()["DeadLetterQueueUrl"]
    # Hide each message briefly while reading so the same one isn't returned twice; it reappears after
    messages = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, VisibilityTimeout=5,
                                   WaitTimeSeconds=1).get("Messages", [])
    if not messages:
        print("Dead-letter queue is empty.")
        return
    seen = set()
    for m in messages:
        if m["MessageId"] in seen:
            continue
        seen.add(m["MessageId"])
        body = json.loads(m["Body"])
        error = body.get("error", {})
        try:
            detail = json.loads(error.get("Cause", "{}")).get("errorMessage", "")
        except json.JSONDecodeError:
            detail = error.get("Cause", "")
        print(f"{body.get('key')}: {error.get('Error')} - {detail}")
    print(f"\n{len(seen)} failed invoice(s) shown")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "status"
    if command == "upload":
        upload(sys.argv[2:])
    elif command == "status":
        status()
    elif command == "issues":
        issues()
    elif command == "protect":
        protect()
    elif command == "failed":
        failed()
    else:
        print(__doc__)
