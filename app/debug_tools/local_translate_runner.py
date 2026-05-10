from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Dict

from app.orchestrator.pipeline import PaperPipelineOrchestrator, PipelineOptions


def _human_stage(stage: str) -> str:
    mapping = {
        "pipeline_start": "Pipeline started",
        "llm_connectivity_start": "Checking LLM connectivity",
        "llm_connectivity_done": "LLM connectivity checked",
        "pdf_native_extract_done": "PDF extracted",
        "confidence_score_done": "Confidence scored",
        "vision_repair_done": "Vision repair completed",
        "layout_reconstruct_done": "Layout reconstructed",
        "terminology_manage_done": "Terminology built",
        "paper_translate_done": "Translation completed",
        "translation_review_done": "Translation reviewed",
        "latex_render_done": "LaTeX rendered",
        "latex_compile_done": "LaTeX compile finished",
        "pipeline_done": "Pipeline finished",
    }
    return mapping.get(stage, stage)


def _print_status(stage: str, payload: Dict[str, object]) -> None:
    label = _human_stage(stage)
    print(f"[stage] {label}")
    if payload:
        try:
            text = json.dumps(payload, ensure_ascii=False)
        except Exception:
            text = str(payload)
        print(f"        {text}")
    sys.stdout.flush()


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run local PDF translation pipeline with console status output.")
    p.add_argument("pdf", help="Input PDF path")
    p.add_argument("--out-dir", required=True, help="Output directory")
    p.add_argument("--base-url", default=os.getenv("OPENAI_BASE_URL", "http://127.0.0.1:5000/v1"))
    p.add_argument("--model", default=os.getenv("OPENAI_MODEL", "auto"))
    p.add_argument("--api-key", default=os.getenv("OPENAI_API_KEY", ""))
    p.add_argument("--provider", default="openai")
    p.add_argument("--disable-vision-repair", action="store_true")
    p.add_argument("--skip-compile", action="store_true")
    p.add_argument("--no-intermediate-json", action="store_true")
    p.add_argument("--compile-script", default="")
    p.add_argument("--llm-attempts", type=int, default=1)
    p.add_argument("--llm-block-budget", type=int, default=12)
    p.add_argument("--llm-timeout-sec", type=int, default=30)
    p.add_argument("--json-report", default="")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    started = time.time()
    options = PipelineOptions(
        pdf_path=Path(args.pdf).resolve(),
        out_dir=Path(args.out_dir).resolve(),
        base_url=str(args.base_url),
        model=str(args.model),
        api_key=str(args.api_key),
        provider=str(args.provider),
        enable_vision_repair=not bool(args.disable_vision_repair),
        skip_compile=bool(args.skip_compile),
        emit_intermediate_json=not bool(args.no_intermediate_json),
        compile_script=Path(str(args.compile_script)).resolve() if str(args.compile_script).strip() else None,
        llm_attempts=int(args.llm_attempts),
        llm_block_budget=int(args.llm_block_budget),
        llm_timeout_sec=int(args.llm_timeout_sec),
        status_callback=_print_status,
    )
    result = PaperPipelineOrchestrator(options).run()
    elapsed = round(time.time() - started, 2)
    print(f"[done] compile_ok={result.get('compile_ok')} elapsed_sec={elapsed} out={result.get('out_dir')}")

    if str(args.json_report).strip():
        report_path = Path(str(args.json_report)).resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report = {
            "elapsed_sec": elapsed,
            "compile_ok": result.get("compile_ok"),
            "out_dir": result.get("out_dir"),
            "outputs": result.get("outputs", {}),
            "stats": result.get("stats", {}),
            "llm_connectivity": result.get("llm_connectivity", {}),
        }
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[report] {report_path}")

    if bool(result.get("compile_ok")) or bool(args.skip_compile):
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
