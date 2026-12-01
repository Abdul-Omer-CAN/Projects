"""Package the Lambda function: our code + Linux builds of its libraries.

Lambda runs on Linux, but you develop on Windows. Libraries with compiled parts
(pydantic-core, pymupdf) must be the Linux versions, so we ask pip for Linux
"wheels" explicitly. No Docker needed.

Output: build/lambda/   (CDK zips and uploads this folder)

Libraries are only re-downloaded when the list below changes; our own code is
re-copied on every build, so code edits are always picked up.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "lambda"
PYTHON_VERSION = "3.13"                 # must match the Lambda runtime in the CDK stack
DEPENDENCIES = ["pydantic>=2.7,<3", "pymupdf>=1.24,<2"]   # boto3 is already in the Lambda runtime
PLATFORMS = ["manylinux2014_x86_64", "manylinux_2_28_x86_64"]


def build(force: bool = False) -> Path:
    marker = OUT / ".dependencies.json"
    wanted = json.dumps({"deps": DEPENDENCIES, "python": PYTHON_VERSION, "platforms": PLATFORMS})

    if force or not marker.exists() or marker.read_text() != wanted:
        print("Installing Linux libraries for Lambda (first build takes a minute)...")
        shutil.rmtree(OUT, ignore_errors=True)
        OUT.mkdir(parents=True)
        platform_args = [arg for p in PLATFORMS for arg in ("--platform", p)]
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "--target", str(OUT),
             *platform_args, "--implementation", "cp", "--python-version", PYTHON_VERSION,
             "--only-binary=:all:", *DEPENDENCIES],
            check=True,
        )
        marker.write_text(wanted)

    package = OUT / "invoice_pipeline"
    shutil.rmtree(package, ignore_errors=True)
    shutil.copytree(ROOT / "src" / "invoice_pipeline", package,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return OUT


if __name__ == "__main__":
    print(f"Built {build(force='--force' in sys.argv)}")
