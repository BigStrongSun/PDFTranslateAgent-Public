from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List

from app.schemas import (
    RawBlock,
    RawDocument,
    StructuredDocument,
    StructuredEquation,
    StructuredFigure,
    StructuredSection,
)


@dataclass
class LayoutReconstructSkill:
    """Recover high-level structure from native blocks and reading order."""

    def run(self, raw_doc: RawDocument) -> StructuredDocument:
        blocks = sorted(raw_doc.blocks, key=lambda b: (b.page, b.reading_order))
        block_map: Dict[str, RawBlock] = {b.block_id: b for b in blocks}

        title = self._pick_title(blocks)
        abstract = self._pick_abstract(blocks)

        sections: List[StructuredSection] = []
        figures: List[StructuredFigure] = []
        tables: List[StructuredFigure] = []
        equations: List[StructuredEquation] = []
        references: List[str] = []

        current = StructuredSection(title="Introduction", level=1, block_ids=[])
        sections.append(current)

        for b in blocks:
            txt = b.text.strip()
            if not txt:
                continue

            if self._is_heading(txt):
                level = 1 if re.match(r"^\d+(?:\.\d+)?\s+", txt) else 2
                current = StructuredSection(title=txt[:180], level=level, block_ids=[])
                sections.append(current)
                continue

            if re.search(r"\b(fig(?:ure)?\.?\s*\d+)\b", txt, flags=re.I):
                figures.append(
                    StructuredFigure(
                        figure_id=f"fig_{len(figures)+1}",
                        caption=txt[:400],
                        page=b.page,
                        block_id=b.block_id,
                    )
                )
            if re.search(r"\b(table\s*\d+)\b", txt, flags=re.I):
                tables.append(
                    StructuredFigure(
                        figure_id=f"tab_{len(tables)+1}",
                        caption=txt[:400],
                        page=b.page,
                        block_id=b.block_id,
                    )
                )
            if self._looks_like_equation(txt):
                equations.append(
                    StructuredEquation(
                        equation_id=f"eq_{len(equations)+1}",
                        text=txt[:500],
                        page=b.page,
                        block_id=b.block_id,
                    )
                )
            if self._looks_like_reference_item(txt):
                references.append(txt)

            current.block_ids.append(b.block_id)

        if not sections:
            sections = [StructuredSection(title="Body", level=1, block_ids=[b.block_id for b in blocks])]

        return StructuredDocument(
            source_pdf=raw_doc.source_pdf,
            title=title,
            authors="",
            abstract=abstract,
            sections=sections,
            figures=figures,
            tables=tables,
            equations=equations,
            references=references,
            appendices=[],
            block_map=block_map,
        )

    def _pick_title(self, blocks: List[RawBlock]) -> str:
        first_page = [b for b in blocks if b.page == 1 and len(b.text.split()) > 3]
        if first_page:
            # Keep the first likely long line as title.
            return first_page[0].text[:260]
        return "Translated Paper"

    def _pick_abstract(self, blocks: List[RawBlock]) -> str:
        joined = "\n".join(b.text for b in blocks[:20])
        m = re.search(r"abstract[:\s]+(.{80,1500})", joined, flags=re.I | re.S)
        if m:
            return re.sub(r"\s+", " ", m.group(1)).strip()[:2000]
        return ""

    def _is_heading(self, text: str) -> bool:
        t = text.strip()
        if len(t) > 130:
            return False
        if re.match(r"^(\d+(?:\.\d+)*)\s+[A-Z][A-Za-z0-9 ,\-:]{2,}$", t):
            return True
        if re.match(r"^(Introduction|Method|Methods|Experiments|Conclusion|Related Work)\b", t, flags=re.I):
            return True
        return False

    def _looks_like_equation(self, text: str) -> bool:
        if len(text) > 220:
            return False
        return bool(re.search(r"[=<>]|\\frac|\\sum|\\int|\([^)]*\)", text))

    def _looks_like_reference_item(self, text: str) -> bool:
        return bool(re.match(r"^\[?\d+\]?\s+", text) or re.search(r"\b(arXiv|Proceedings|CVPR|ICLR|NeurIPS|ACL)\b", text))
