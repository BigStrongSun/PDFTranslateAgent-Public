from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

from pypdf import PdfReader

from app.schemas import RawBlock, RawDocument


@dataclass
class PDFNativeExtractSkill:
    """Extract PDF blocks from native text layer first (no full-document OCR)."""

    def run(self, pdf_path: Path) -> RawDocument:
        try:
            import fitz  # PyMuPDF
        except Exception:
            return self._fallback_pypdf(pdf_path)

        doc = fitz.open(str(pdf_path))
        blocks: List[RawBlock] = []
        try:
            for pno in range(1, doc.page_count + 1):
                page = doc.load_page(pno - 1)
                data = page.get_text("dict")
                order = 0
                for b in data.get("blocks", []):
                    if b.get("type", 0) != 0:
                        continue
                    spans = []
                    text_parts: List[str] = []
                    for line in b.get("lines", []):
                        for span in line.get("spans", []):
                            txt = str(span.get("text", "") or "")
                            if txt:
                                text_parts.append(txt)
                                spans.append(span)
                    text = " ".join(t.strip() for t in text_parts if t.strip()).strip()
                    if not text:
                        continue
                    bbox = b.get("bbox", [0.0, 0.0, 0.0, 0.0])
                    font = spans[0].get("font", "") if spans else ""
                    size = str(spans[0].get("size", "")) if spans else ""
                    block = RawBlock(
                        block_id=f"p{pno:03d}_b{order:04d}",
                        page=pno,
                        bbox=(float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])),
                        text=text,
                        font_info={"font": str(font), "size": str(size)},
                        block_type_candidate="paragraph",
                        reading_order=order,
                        native_confidence=1.0,
                    )
                    blocks.append(block)
                    order += 1
        finally:
            doc.close()

        return RawDocument(
            source_pdf=str(pdf_path),
            total_pages=max(1, len({b.page for b in blocks}) or 0),
            pages=sorted({b.page for b in blocks}) or [1],
            blocks=blocks,
        )

    def _fallback_pypdf(self, pdf_path: Path) -> RawDocument:
        reader = PdfReader(str(pdf_path))
        blocks: List[RawBlock] = []
        for pno, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if not text:
                continue
            blocks.append(
                RawBlock(
                    block_id=f"p{pno:03d}_b0000",
                    page=pno,
                    bbox=(0.0, 0.0, 0.0, 0.0),
                    text=text,
                    font_info={},
                    block_type_candidate="paragraph",
                    reading_order=0,
                    native_confidence=0.65,
                )
            )
        return RawDocument(
            source_pdf=str(pdf_path),
            total_pages=len(reader.pages),
            pages=list(range(1, len(reader.pages) + 1)),
            blocks=blocks,
        )
