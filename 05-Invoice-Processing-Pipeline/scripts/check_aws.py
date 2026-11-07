"""Quick AWS connectivity check: can this machine call Bedrock?

Sends a one-word prompt to Claude Haiku on Bedrock. Cost: a tiny fraction of a cent.
Run:  python scripts/check_aws.py
"""

import boto3
from botocore.exceptions import ClientError

REGION = "us-east-2"
MODEL_ID = "us.anthropic.claude-haiku-4-5-20251001-v1:0"  # US cross-region inference profile


def main() -> None:
    identity = boto3.client("sts", region_name=REGION).get_caller_identity()
    print(f"Signed in as: {identity['Arn']}")

    bedrock = boto3.client("bedrock-runtime", region_name=REGION)
    try:
        response = bedrock.converse(
            modelId=MODEL_ID,
            messages=[{"role": "user", "content": [{"text": "Reply with exactly one word: ready"}]}],
            inferenceConfig={"maxTokens": 10},
        )
    except ClientError as err:
        code = err.response["Error"]["Code"]
        print(f"Bedrock call FAILED: {code}: {err.response['Error']['Message']}")
        return

    reply = response["output"]["message"]["content"][0]["text"]
    usage = response["usage"]
    print(f"Bedrock replied: {reply!r}  (tokens in/out: {usage['inputTokens']}/{usage['outputTokens']})")
    print("Bedrock access works.")


if __name__ == "__main__":
    main()
