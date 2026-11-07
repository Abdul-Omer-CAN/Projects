"""Scanner simulator: make realistic "scanned" copies of the clean invoices.

Clean, computer-generated PDFs are the easiest possible case. Real invoices arrive
as scans and phone photos: tilted, blurry, noisy, low-resolution, over-compressed,
unevenly lit. This module degrades each clean invoice to simulate that, at three
severity levels, so the benchmark shows WHERE extraction accuracy starts to drop.

The answer keys don't change: a blurry photo of an invoice still says the same thing.

Usage:
    python -m invoice_pipeline.degrade --source data/generated --out data/scanned
"""

import argparse
import io
import json
import random
import shutil
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image, ImageEnhance, ImageFilter

# Each severity is a range for every effect; a random value is picked per invoice.
SEVERITIES = {
    #          tilt (deg)   blur radius    noise   resolution kept   JPEG quality   contrast     uneven light
    "light":  {"tilt": 1.0, "blur": (0.3, 0.6), "noise": 4,  "scale": (0.85, 0.95), "jpeg": (70, 85), "contrast": (0.92, 1.0), "shadow": 0.05},
    "medium": {"tilt": 2.5, "blur": (0.7, 1.0), "noise": 10, "scale": (0.60, 0.75), "jpeg": (45, 60), "contrast": (0.80, 0.90), "shadow": 0.15},
    "heavy":  {"tilt": 4.0, "blur": (1.0, 1.4), "noise": 18, "scale": (0.45, 0.55), "jpeg": (25, 40), "contrast": (0.65, 0.78), "shadow": 0.30},
}
RENDER_DPI = 200


def render_page(pdf_path: Path) -> Image.Image:
    with pymupdf.open(pdf_path) as doc:
        pix = doc[0].get_pixmap(dpi=RENDER_DPI)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def degrade(image: Image.Image, severity: str, rng: random.Random) -> tuple[Image.Image, dict]:
    """Apply scan/photo damage. Returns the damaged image and the exact settings used."""
    s = SEVERITIES[severity]
    width, height = image.size
    params = {
        "tilt_deg": round(rng.uniform(-s["tilt"], s["tilt"]), 2),
        "blur": round(rng.uniform(*s["blur"]), 2),
        "noise": s["noise"],
        "scale": round(rng.uniform(*s["scale"]), 2),
        "jpeg_quality": rng.randint(*s["jpeg"]),
        "contrast": round(rng.uniform(*s["contrast"]), 2),
        "shadow": s["shadow"],
    }

    # 1. Slightly off-white paper
    paper = (rng.randint(235, 250), rng.randint(232, 246), rng.randint(220, 238))
    img = Image.composite(image, Image.new("RGB", image.size, paper), image.convert("L").point(lambda p: 255 - p))

    # 2. Tilted on the scanner bed / held at an angle
    img = img.rotate(params["tilt_deg"], resample=Image.BICUBIC, expand=True, fillcolor=paper)

    # 3. Low resolution: shrink, then blow back up (detail is lost for good)
    small = img.resize((int(img.width * params["scale"]), int(img.height * params["scale"])), Image.BILINEAR)
    img = small.resize(img.size, Image.BILINEAR)

    # 4. Out of focus
    img = img.filter(ImageFilter.GaussianBlur(params["blur"]))

    # 5. Faded / washed out
    img = ImageEnhance.Contrast(img).enhance(params["contrast"])

    # 6. Uneven lighting (darker towards one side, like a phone photo near a window)
    pixels = np.asarray(img).astype(np.float32)
    gradient = np.linspace(1.0, 1.0 - params["shadow"], pixels.shape[1], dtype=np.float32)
    if rng.random() < 0.5:
        gradient = gradient[::-1]
    pixels *= gradient[None, :, None]

    # 7. Sensor / scanner noise
    np_rng = np.random.default_rng(rng.randint(0, 2**32 - 1))
    pixels += np_rng.normal(0, params["noise"], pixels.shape).astype(np.float32)
    img = Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8))

    # 8. Heavy JPEG compression (blocky artifacts around text)
    buffer = io.BytesIO()
    img.save(buffer, format="JPEG", quality=params["jpeg_quality"])
    img = Image.open(io.BytesIO(buffer.getvalue())).convert("RGB")

    return img, params


def degrade_dataset(source: Path, out: Path, seed: int = 7) -> list[dict]:
    """Make a scanned copy of every invoice in source. Severities cycle light/medium/heavy."""
    rng = random.Random(seed)
    (out / "pdfs").mkdir(parents=True, exist_ok=True)
    (out / "labels").mkdir(parents=True, exist_ok=True)

    labels = []
    order = list(SEVERITIES)
    for i, label_file in enumerate(sorted((source / "labels").glob("*.json"))):
        label = json.loads(label_file.read_text())
        severity = order[i % len(order)]

        image, params = degrade(render_page(source / label["file"]), severity, rng)
        # Save as a single-page PDF containing the image, exactly like a real scan
        image.save(out / label["file"], format="PDF", resolution=RENDER_DPI)

        label = {**label, "severity": severity, "degradation": params}
        (out / "labels" / label_file.name).write_text(json.dumps(label, indent=2))
        labels.append(label)
    return labels


def main() -> None:
    parser = argparse.ArgumentParser(description="Create degraded 'scanned' copies of the invoices.")
    parser.add_argument("--source", type=Path, default=Path("data/generated"))
    parser.add_argument("--out", type=Path, default=Path("data/scanned"))
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()

    if args.out.exists():
        shutil.rmtree(args.out / "pdfs", ignore_errors=True)
    labels = degrade_dataset(args.source, args.out, args.seed)
    counts = {s: sum(1 for l in labels if l["severity"] == s) for s in SEVERITIES}
    print(f"Created {len(labels)} scanned invoices in {args.out}: {counts}")


if __name__ == "__main__":
    main()
