from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

from app.schemas import RenderDocument, RenderNode, StructuredDocument, TranslatedDocument


@dataclass
class LatexRenderSkill:
    """Render deterministic LaTeX from structured + translated documents."""

    def run(self, structured: StructuredDocument, translated: TranslatedDocument, out_tex: Path) -> RenderDocument:
        by_id = {b.block_id: b for b in translated.blocks}

        nodes: List[RenderNode] = []
        for section in structured.sections:
            nodes.append(RenderNode(node_type="section", title=section.title, content="", block_id=""))
            for bid in section.block_ids:
                tb = by_id.get(bid)
                if not tb:
                    continue
                text = self._sanitize(tb.translated_text)
                if not text:
                    continue
                nodes.append(RenderNode(node_type="paragraph", content=text, block_id=bid))

        render_doc = RenderDocument(title=structured.title or "论文中文译文", nodes=nodes)
        tex = self._to_tex(render_doc)
        out_tex.write_text(tex, encoding="utf-8")
        return render_doc

    def _to_tex(self, doc: RenderDocument) -> str:
        out: List[str] = []
        out.append(r"\documentclass[11pt]{ctexart}")
        out.append(r"\usepackage[a4paper,margin=2.0cm]{geometry}")
        out.append(r"\usepackage{amsmath,amssymb,amsthm}")
        out.append(r"\usepackage{graphicx}")
        out.append(r"\usepackage{booktabs,longtable,multirow}")
        out.append(r"\usepackage{hyperref}")
        out.append(r"\title{" + self._sanitize_title(doc.title) + "}")
        out.append(r"\author{}")
        out.append(r"\date{\today}")
        out.append(r"\begin{document}")
        out.append(r"\maketitle")
        out.append(r"\tableofcontents")
        out.append("")

        for n in doc.nodes:
            if n.node_type == "section":
                out.append(r"\section{" + self._sanitize_title(n.title) + "}")
            elif n.node_type == "subsection":
                out.append(r"\subsection{" + self._sanitize_title(n.title) + "}")
            else:
                out.append(n.content)
                out.append("")

        out.append(r"\end{document}")
        return "\n".join(out).strip() + "\n"

    def _sanitize_title(self, t: str) -> str:
        t = (t or "").strip()
        t = t.replace("{", r"\{").replace("}", r"\}")
        return re.sub(r"\s+", " ", t)

    def _sanitize(self, text: str) -> str:
        t = (text or "").replace("\r\n", "\n").strip()
        if not t:
            return ""
        # Strip obvious chain-of-thought leaks.
        if t.lower().startswith("thinking process"):
            return ""
        t = re.sub(r"(^|\n)\s*Thinking Process:.*", "", t, flags=re.I)
        # Wrap URLs to avoid LaTeX special-char breaks in plain text.
        urls: List[str] = []

        def _url_repl(m: re.Match[str]) -> str:
            urls.append(m.group(0))
            return f"@@URL{len(urls)-1}@@"

        t = re.sub(r"https?://[^\s)]+", _url_repl, t)
        # Escape common LaTeX-sensitive chars in non-command plain text.
        t = re.sub(r"(?<!\\)%", r"\\%", t)
        t = re.sub(r"(?<!\\)&", r"\\&", t)
        t = re.sub(r"(?<!\\)#", r"\\#", t)
        t = re.sub(r"(?<!\\)_", r"\\_", t)
        # Strip control characters that break xelatex parsing.
        t = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]", "", t)
        for i, u in enumerate(urls):
            t = t.replace(f"@@URL{i}@@", rf"\url{{{u}}}")
        return t.strip()
