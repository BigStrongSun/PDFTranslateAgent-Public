from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict

from app.schemas import RawDocument, StructuredDocument, TranslatedDocument
from app.skills.confidence_score import ConfidenceScoreSkill
from app.skills.latex_compile import LatexCompileSkill
from app.skills.latex_render import LatexRenderSkill
from app.skills.layout_reconstruct import LayoutReconstructSkill
from app.skills.paper_translate import PaperTranslateSkill
from app.skills.pdf_native_extract import PDFNativeExtractSkill
from app.skills.terminology_manage import TerminologyManageSkill
from app.skills.translation_review import TranslationReviewSkill
from app.skills.vision_repair import VisionRepairSkill
from app.utils.llm_client import LLMConfig, LocalLLMClient


@dataclass
class PipelineOptions:
    pdf_path: Path
    out_dir: Path
    base_url: str
    model: str
    api_key: str = ""
    provider: str = "openai"
    enable_vision_repair: bool = True
    skip_compile: bool = False
    emit_intermediate_json: bool = True
    compile_script: Path | None = None
    llm_attempts: int = 2
    llm_block_budget: int = 40
    llm_timeout_sec: int = 30
    status_callback: Callable[[str, Dict[str, object]], None] | None = None


class PaperPipelineOrchestrator:
    def __init__(self, options: PipelineOptions) -> None:
        self.options = options
        self.options.out_dir.mkdir(parents=True, exist_ok=True)
        llm_cfg = LLMConfig(
            provider=options.provider,
            base_url=options.base_url,
            model=options.model,
            api_key=options.api_key,
            timeout_sec=options.llm_timeout_sec,
        )
        self.llm = LocalLLMClient(llm_cfg)

    def run(self) -> Dict[str, object]:
        self._emit("pipeline_start", {"pdf": str(self.options.pdf_path), "out_dir": str(self.options.out_dir)})
        llm_connectivity: Dict[str, object] = {"ok": False, "model": "", "error": ""}
        self._emit("llm_connectivity_start", {})
        try:
            llm_connectivity["model"] = self.llm.ensure_model()
            llm_connectivity["ok"] = True
        except Exception as exc:
            llm_connectivity["error"] = str(exc)
        self._emit("llm_connectivity_done", llm_connectivity)

        raw = PDFNativeExtractSkill().run(self.options.pdf_path)
        self._dump_json("document_raw.json", raw.to_dict())
        self._emit("pdf_native_extract_done", {"raw_blocks": len(raw.blocks), "pages": raw.total_pages})

        conf = ConfidenceScoreSkill().run(raw)
        self._dump_json("confidence_report.json", conf)
        self._emit(
            "confidence_score_done",
            {
                "low_confidence_blocks": int(conf.get("count", 0)),
                "threshold": float(conf.get("threshold", 0.0) or 0.0),
            },
        )

        repair = VisionRepairSkill(enabled=self.options.enable_vision_repair).run(
            raw_doc=raw,
            low_confidence_block_ids=list(conf.get("low_confidence_block_ids", [])),
            llm=self.llm,
            out_dir=self.options.out_dir,
        )
        self._dump_json("document_repaired.json", raw.to_dict())
        self._dump_json("vision_repair_report.json", repair)
        self._emit("vision_repair_done", {"repaired_blocks": int(repair.get("repaired", 0))})

        structured = LayoutReconstructSkill().run(raw)
        self._dump_json("document_structured.json", structured.to_dict())
        self._emit(
            "layout_reconstruct_done",
            {
                "sections": len(structured.sections),
                "figures": len(structured.figures),
                "tables": len(structured.tables),
                "equations": len(structured.equations),
            },
        )

        terms = TerminologyManageSkill().run(structured, self.options.out_dir / "terminology_memory.json")
        self._emit("terminology_manage_done", {"terms": len(terms)})

        translated = PaperTranslateSkill().run(
            structured,
            llm=self.llm,
            terminology_hint=TerminologyManageSkill.to_hint(terms),
            attempts=self.options.llm_attempts,
            llm_block_budget=self.options.llm_block_budget,
        )
        self._dump_json("document_translated.json", translated.to_dict())
        self._emit("paper_translate_done", {"translated_blocks": len(translated.blocks)})

        review = TranslationReviewSkill().run(
            structured, translated, terms, llm=self.llm, attempts=self.options.llm_attempts
        )
        self._dump_json("review_report.json", review.to_dict())
        self._emit(
            "translation_review_done",
            {
                "missing_translation": len(review.missing_translation),
                "numeric_diffs": len(review.numeric_diffs),
                "overall_score": float(review.overall_score),
            },
        )

        tex_path = self.options.out_dir / "main.tex"
        render_doc = LatexRenderSkill().run(structured, translated, tex_path)
        self._dump_json("render_document.json", render_doc.to_dict())
        self._emit("latex_render_done", {"nodes": len(render_doc.nodes), "tex_path": str(tex_path)})

        compile_ok = True
        compile_summary = "skipped"
        pdf_path = self.options.out_dir / "translated_cn.pdf"
        compile_log = self.options.out_dir / "compile.log"
        if not self.options.skip_compile:
            compiler = LatexCompileSkill(compile_script=self.options.compile_script)
            compile_ok, compile_summary = compiler.run(
                workdir=self.options.out_dir,
                tex_file=tex_path,
                log_file=compile_log,
            )
            built = self.options.out_dir / "main.pdf"
            if compile_ok and built.exists():
                pdf_path.write_bytes(built.read_bytes())
        self._emit(
            "latex_compile_done",
            {"compile_ok": compile_ok, "compile_log": str(compile_log), "translated_pdf": str(pdf_path)},
        )

        result = {
            "pdf": str(self.options.pdf_path),
            "out_dir": str(self.options.out_dir),
            "compile_ok": compile_ok,
            "compile_summary": compile_summary[:1200],
            "llm_connectivity": llm_connectivity,
            "stats": {
                "raw_blocks": len(raw.blocks),
                "low_confidence_blocks": int(conf.get("count", 0)),
                "repaired_blocks": int(repair.get("repaired", 0)),
                "translated_blocks": len(translated.blocks),
                "missing_translation": len(review.missing_translation),
                "numeric_diffs": len(review.numeric_diffs),
            },
            "outputs": {
                "raw": "document_raw.json",
                "structured": "document_structured.json",
                "repaired": "document_repaired.json",
                "translated": "document_translated.json",
                "review": "review_report.json",
                "tex": "main.tex",
                "compile_log": "compile.log",
                "pdf": "translated_cn.pdf",
            },
        }
        self._dump_json("pipeline_result.json", result)
        self._emit("pipeline_done", {"compile_ok": compile_ok, "out_dir": str(self.options.out_dir)})
        return result

    def _dump_json(self, name: str, data: Dict[str, object]) -> None:
        if not self.options.emit_intermediate_json and name not in {"pipeline_result.json"}:
            return
        path = self.options.out_dir / name
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def _emit(self, stage: str, payload: Dict[str, object]) -> None:
        callback = self.options.status_callback
        if callback is None:
            return
        try:
            callback(stage, payload)
        except Exception:
            return
