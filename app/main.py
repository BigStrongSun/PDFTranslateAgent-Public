from __future__ import annotations

import argparse
import os
from pathlib import Path

from app.orchestrator.pipeline import PaperPipelineOrchestrator, PipelineOptions


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Local paper translation agent pipeline (PDF -> CN LaTeX -> PDF).")
    p.add_argument("pdf", help="Input paper PDF")
    p.add_argument("--out-dir", required=True, help="Output directory")
    p.add_argument(
        "--base-url",
        default=os.getenv("OPENAI_BASE_URL", "http://127.0.0.1:5000/v1"),
        help="Local OpenAI-compatible base URL",
    )
    p.add_argument("--model", default="auto")
    p.add_argument("--api-key", default="")
    p.add_argument("--provider", default="openai")
    p.add_argument("--disable-vision-repair", action="store_true")
    p.add_argument("--skip-compile", action="store_true")
    p.add_argument("--no-intermediate-json", action="store_true")
    p.add_argument("--compile-script", default="")
    p.add_argument("--llm-attempts", type=int, default=2)
    p.add_argument("--llm-block-budget", type=int, default=40)
    p.add_argument("--llm-timeout-sec", type=int, default=30)
    return p.parse_args()


def main() -> int:
    args = parse_args()
    options = PipelineOptions(
        pdf_path=Path(args.pdf).resolve(),
        out_dir=Path(args.out_dir).resolve(),
        base_url=args.base_url,
        model=args.model,
        api_key=args.api_key,
        provider=args.provider,
        enable_vision_repair=not args.disable_vision_repair,
        skip_compile=args.skip_compile,
        emit_intermediate_json=not args.no_intermediate_json,
        compile_script=Path(args.compile_script).resolve() if args.compile_script else None,
        llm_attempts=args.llm_attempts,
        llm_block_budget=args.llm_block_budget,
        llm_timeout_sec=args.llm_timeout_sec,
    )
    result = PaperPipelineOrchestrator(options).run()
    print(f"Pipeline complete | compile_ok={result['compile_ok']} | out={result['out_dir']}")
    return 0 if result["compile_ok"] or args.skip_compile else 1


if __name__ == "__main__":
    raise SystemExit(main())
