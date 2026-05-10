from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

from app.schemas import RawDocument
from app.utils.llm_client import LocalLLMClient


@dataclass
class VisionRepairSkill:
    """Repair low-confidence blocks via local multimodal LLM using cropped regions only."""

    enabled: bool = True

    def run(
        self,
        raw_doc: RawDocument,
        low_confidence_block_ids: List[str],
        llm: LocalLLMClient,
        out_dir: Path,
    ) -> Dict[str, object]:
        if not self.enabled or not low_confidence_block_ids:
            return {"repaired": 0, "skipped": len(low_confidence_block_ids), "items": []}

        try:
            import fitz  # PyMuPDF
        except Exception:
            return {"repaired": 0, "skipped": len(low_confidence_block_ids), "items": []}

        out_crop = out_dir / "vision_crops"
        out_crop.mkdir(parents=True, exist_ok=True)

        block_map = {b.block_id: b for b in raw_doc.blocks}
        changed = 0
        items: List[Dict[str, object]] = []

        doc = fitz.open(raw_doc.source_pdf)
        try:
            for bid in low_confidence_block_ids:
                b = block_map.get(bid)
                if not b:
                    continue
                if b.page < 1 or b.page > doc.page_count:
                    continue
                page = doc.load_page(b.page - 1)
                rect = fitz.Rect(*b.bbox)
                if rect.width < 5 or rect.height < 5:
                    continue
                clip = fitz.Rect(
                    max(page.rect.x0, rect.x0 - 6),
                    max(page.rect.y0, rect.y0 - 6),
                    min(page.rect.x1, rect.x1 + 6),
                    min(page.rect.y1, rect.y1 + 6),
                )
                crop_path = out_crop / f"{bid}.png"
                pix = page.get_pixmap(clip=clip, dpi=200, alpha=False)
                pix.save(str(crop_path))

                repaired = llm.repair_block_from_crop(crop_path, context_text=b.text)
                if repaired and len(repaired.strip()) >= 3 and repaired.strip() != b.text.strip():
                    old = b.text
                    b.text = repaired.strip()
                    b.native_confidence = min(1.0, b.native_confidence + 0.2)
                    changed += 1
                    items.append({
                        "block_id": bid,
                        "old_text": old[:220],
                        "new_text": b.text[:220],
                        "crop": str(crop_path),
                    })
        finally:
            doc.close()

        return {"repaired": changed, "skipped": max(0, len(low_confidence_block_ids) - changed), "items": items}
