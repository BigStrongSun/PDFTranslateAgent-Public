from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict

from app.schemas import StructuredDocument


@dataclass
class TerminologyManageSkill:
    """Build/update terminology memory for consistent translation."""

    def run(self, doc: StructuredDocument, out_path: Path) -> Dict[str, str]:
        terms: Dict[str, str] = {}

        for block in doc.block_map.values():
            text = block.text
            for m in re.finditer(r"\b([A-Z][A-Za-z0-9\-]{2,})\b", text):
                term = m.group(1)
                if len(term) >= 3 and term not in terms:
                    terms[term] = term
            for m in re.finditer(r"([A-Za-z][A-Za-z\- ]{2,40})\s*\(([^)]+)\)", text):
                src = re.sub(r"\s+", " ", m.group(1)).strip()
                if src and src not in terms:
                    terms[src] = src

        merged: Dict[str, str] = {}
        if out_path.exists():
            try:
                old = json.loads(out_path.read_text(encoding="utf-8"))
                if isinstance(old, dict):
                    for k, v in old.items():
                        merged[str(k)] = str(v)
            except Exception:
                pass

        merged.update(terms)
        out_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return merged

    @staticmethod
    def to_hint(terms: Dict[str, str], max_items: int = 80) -> str:
        if not terms:
            return ""
        lines = []
        for i, (k, v) in enumerate(terms.items()):
            if i >= max_items:
                break
            lines.append(f"- {k} => {v}")
        return "\n".join(lines)
