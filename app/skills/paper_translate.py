from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List

from app.schemas import StructuredDocument, TranslatedBlock, TranslatedDocument
from app.utils.llm_client import LocalLLMClient


@dataclass
class PaperTranslateSkill:
    """Translate structured blocks to Chinese with bounded retries."""

    def run(
        self,
        doc: StructuredDocument,
        llm: LocalLLMClient,
        terminology_hint: str = "",
        attempts: int = 2,
        llm_block_budget: int = 40,
    ) -> TranslatedDocument:
        out: List[TranslatedBlock] = []
        llm_used = 0

        for block_id, block in doc.block_map.items():
            src = (block.text or "").strip()
            if not src:
                out.append(
                    TranslatedBlock(
                        block_id=block_id,
                        source_text=src,
                        translated_text="",
                        uncertainty="empty_source",
                        flags=["skip_empty"],
                    )
                )
                continue

            translated = ""
            flags: List[str] = []
            uncertainty = ""
            if llm_used < max(0, llm_block_budget):
                try:
                    translated = llm.translate_block(src, terminology_hint=terminology_hint).strip()
                    llm_used += 1
                except Exception as exc:
                    flags.append("translate_error")
                    uncertainty = str(exc)
            else:
                flags.append("llm_budget_exceeded")
                uncertainty = "llm_block_budget_exceeded"

            if not translated and llm_used < max(0, llm_block_budget):
                # Retry with a smaller chunk to avoid long-context failure.
                mini = src[: max(200, len(src) // 2)]
                try:
                    translated = llm.chat_with_retry(
                        user_prompt=(
                            "Translate the following academic block to Simplified Chinese. "
                            "Keep equations, citations, variable names, units, numbers unchanged. "
                            "Do not add new facts. Return only translated text.\n"
                            f"Terminology hints:\n{terminology_hint}\n\n"
                            f"Source:\n{mini}"
                        ),
                        system_prompt="You are an academic translation assistant.",
                        temperature=0.1,
                        max_tokens=1200,
                        attempts=max(1, attempts),
                    ).strip()
                    flags.append("retried_with_smaller_chunk")
                    llm_used += 1
                except Exception as exc:
                    if not uncertainty:
                        uncertainty = str(exc)

            if not translated:
                translated = src
                flags.append("fallback_source_text")
                uncertainty = uncertainty or "translation_failed"

            out.append(
                TranslatedBlock(
                    block_id=block_id,
                    source_text=src,
                    translated_text=translated,
                    terms_used=[],
                    uncertainty=uncertainty,
                    flags=flags,
                )
            )

        return TranslatedDocument(source_pdf=doc.source_pdf, blocks=out)
