from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List

from app.schemas import ReviewReport, StructuredDocument, TranslatedDocument
from app.utils.llm_client import LocalLLMClient, safe_json_parse


@dataclass
class TranslationReviewSkill:
    """Rule-based translation QA for missing content and consistency issues."""

    def run(
        self,
        structured: StructuredDocument,
        translated: TranslatedDocument,
        terminology: Dict[str, str],
        llm: LocalLLMClient | None = None,
        attempts: int = 2,
    ) -> ReviewReport:
        report = ReviewReport()
        by_id = {b.block_id: b for b in translated.blocks}

        for bid, src_block in structured.block_map.items():
            tb = by_id.get(bid)
            if not tb or not tb.translated_text.strip():
                report.missing_translation.append(bid)
                continue

            src = src_block.text
            tgt = tb.translated_text

            src_nums = re.findall(r"\b\d+(?:\.\d+)?\b", src)
            tgt_nums = re.findall(r"\b\d+(?:\.\d+)?\b", tgt)
            if src_nums != tgt_nums and src_nums:
                report.numeric_diffs.append(f"{bid}: numbers changed")

            src_cites = re.findall(r"\[[0-9,\- ]+\]", src)
            tgt_cites = re.findall(r"\[[0-9,\- ]+\]", tgt)
            if src_cites and src_cites != tgt_cites:
                report.citation_issues.append(f"{bid}: citation markers changed")

            if re.search(r"\\frac|\\sum|\\int|\$.*\$", src) and not re.search(r"\\frac|\\sum|\\int|\$.*\$", tgt):
                report.equation_risk.append(f"{bid}: possible formula loss")

        for term in terminology.keys():
            if len(term) < 3:
                continue
            hits = [b.block_id for b in translated.blocks if term in b.source_text and term in b.translated_text]
            if not hits:
                report.terminology_conflicts.append(f"term possibly inconsistent: {term}")

        # Optional LLM-assisted review summary (structured-first with fallback).
        if llm and translated.blocks:
            sample = translated.blocks[: min(10, len(translated.blocks))]
            src = "\n\n".join(x.source_text[:500] for x in sample)
            tgt = "\n\n".join(x.translated_text[:500] for x in sample)
            try:
                llm_raw = llm.review_translation(src, tgt)
                parsed = safe_json_parse(llm_raw)
                issues = parsed.get("issues", []) if isinstance(parsed, dict) else []
                if isinstance(issues, list):
                    for it in issues[:8]:
                        report.latex_risk.append(str(it))
                score = parsed.get("score", None) if isinstance(parsed, dict) else None
                if isinstance(score, (int, float)):
                    report.overall_score = max(0.0, min(1.0, float(score)))
            except Exception:
                # Keep deterministic rule-based report even when LLM review fails.
                pass

        issue_count = sum(
            len(x)
            for x in [
                report.missing_translation,
                report.terminology_conflicts,
                report.numeric_diffs,
                report.citation_issues,
                report.equation_risk,
                report.latex_risk,
            ]
        )
        report.overall_score = max(0.0, 1.0 - issue_count / max(1, len(structured.block_map)))
        return report
