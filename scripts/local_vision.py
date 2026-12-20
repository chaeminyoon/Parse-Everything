"""Run a real vision request without relying on the OCR confidence router."""

import argparse
import re
import tempfile
from pathlib import Path

import fitz

from parsing_agent.config import WorkflowConfig
from parsing_agent.ocr import run_vlm_ocr


def sample(path):
    with fitz.open() as doc:
        page = doc.new_page(width=420, height=160)
        page.insert_text((24, 55), "Shipment report", fontsize=25)
        page.insert_text((24, 106), "Approved volume 128 units", fontsize=20)
        page.get_pixmap(matrix=fitz.Matrix(2, 2)).save(path)


def run(model, image=None):
    config = WorkflowConfig(
        ocr_provider="vlm",
        ocr_enabled=True,
        ocr_fail_open=False,
        judge_api_key=None,
        ocr_vlm_base_url="http://127.0.0.1:11434/v1",
        ocr_vlm_model=model,
        ocr_vlm_timeout_seconds=240,
        langsmith_tracing=False,
    )
    if image is not None and (
        not image.is_file() or image.suffix.lower() not in {".png", ".jpg", ".jpeg"}
    ):
        raise SystemExit("Provide one local PNG or JPEG.")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "shipment.png"
        sample(path)
        for source in [path, image] if image else [path]:
            result = run_vlm_ocr(
                input_path=source, output_dir=Path(tmp), config=config, page_count=1
            )
            text = (result.text or "").strip()
            if not result.applied or not text:
                raise SystemExit("Empty model response.")
            if source == path:
                clean = " ".join(re.findall(r"\w+", text.casefold()))
                if "approved volume 128 units" not in clean or re.findall(
                    r"\d+", text
                ) != ["128"]:
                    raise SystemExit(f"Sample mismatch. Model returned {text!r}")
                print(
                    f"PASS | {model} | Approved volume 128 units | {result.metadata['elapsed_ms']} ms"
                )
            else:
                print(text)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("model")
    cli.add_argument("image", nargs="?", type=Path)
    args = cli.parse_args()
    run(args.model, args.image)
