from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List

from app.schemas import RawDocument


@dataclass
class ConfidenceScoreSkill:
    """Compute per-block confidence and route low-confidence blocks."""

    low_threshold: float = 0.65

    def run(self, raw_doc: RawDocument) -> Dict[str, object]:
        low_ids: List[str] = []
        for b in raw_doc.blocks:
            txt = b.text or ""
            score = 1.0
            if not txt.strip():
                score = 0.0
            else:
                weird = len(re.findall(r"[�□]{1}", txt))
                weird_ratio = weird / max(1, len(txt))
                digit_ratio = sum(ch.isdigit() for ch in txt) / max(1, len(txt))
                if weird > 0:
                    score -= min(0.75, 0.3 + weird * 0.03 + weird_ratio * 0.5)
                if len(txt) < 20:
                    score -= 0.15
                if digit_ratio > 0.5:
                    score -= 0.1
            score = max(0.0, min(1.0, score))
            b.native_confidence = score
            if score < self.low_threshold:
                low_ids.append(b.block_id)
        return {
            "low_confidence_block_ids": low_ids,
            "threshold": self.low_threshold,
            "count": len(low_ids),
        }
