from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Tuple


BBox = Tuple[float, float, float, float]


@dataclass
class RawBlock:
    block_id: str
    page: int
    bbox: BBox
    text: str
    font_info: Dict[str, str] = field(default_factory=dict)
    block_type_candidate: str = "paragraph"
    reading_order: int = 0
    native_confidence: float = 1.0


@dataclass
class RawDocument:
    source_pdf: str
    total_pages: int
    pages: List[int]
    blocks: List[RawBlock] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


@dataclass
class StructuredSection:
    title: str
    level: int
    block_ids: List[str] = field(default_factory=list)


@dataclass
class StructuredFigure:
    figure_id: str
    caption: str
    page: int
    block_id: str


@dataclass
class StructuredEquation:
    equation_id: str
    text: str
    page: int
    block_id: str


@dataclass
class StructuredDocument:
    source_pdf: str
    title: str = ""
    authors: str = ""
    abstract: str = ""
    sections: List[StructuredSection] = field(default_factory=list)
    figures: List[StructuredFigure] = field(default_factory=list)
    tables: List[StructuredFigure] = field(default_factory=list)
    equations: List[StructuredEquation] = field(default_factory=list)
    references: List[str] = field(default_factory=list)
    appendices: List[str] = field(default_factory=list)
    block_map: Dict[str, RawBlock] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, object]:
        data = asdict(self)
        # Convert nested RawBlock map deterministically.
        data["block_map"] = {k: asdict(v) for k, v in self.block_map.items()}
        return data


@dataclass
class TranslatedBlock:
    block_id: str
    source_text: str
    translated_text: str
    terms_used: List[str] = field(default_factory=list)
    uncertainty: str = ""
    flags: List[str] = field(default_factory=list)


@dataclass
class TranslatedDocument:
    source_pdf: str
    blocks: List[TranslatedBlock] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


@dataclass
class ReviewReport:
    missing_translation: List[str] = field(default_factory=list)
    terminology_conflicts: List[str] = field(default_factory=list)
    numeric_diffs: List[str] = field(default_factory=list)
    citation_issues: List[str] = field(default_factory=list)
    equation_risk: List[str] = field(default_factory=list)
    latex_risk: List[str] = field(default_factory=list)
    overall_score: float = 1.0

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


@dataclass
class RenderNode:
    node_type: str
    title: str = ""
    content: str = ""
    block_id: str = ""


@dataclass
class RenderDocument:
    title: str
    nodes: List[RenderNode] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


def raw_document_from_dict(data: Dict[str, object]) -> RawDocument:
    blocks_in = data.get("blocks", []) if isinstance(data, dict) else []
    blocks: List[RawBlock] = []
    if isinstance(blocks_in, list):
        for b in blocks_in:
            if not isinstance(b, dict):
                continue
            bbox = b.get("bbox", (0.0, 0.0, 0.0, 0.0))
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                bbox = (0.0, 0.0, 0.0, 0.0)
            blocks.append(
                RawBlock(
                    block_id=str(b.get("block_id", "")),
                    page=int(b.get("page", 0) or 0),
                    bbox=(float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])),
                    text=str(b.get("text", "")),
                    font_info=dict(b.get("font_info", {}) or {}),
                    block_type_candidate=str(b.get("block_type_candidate", "paragraph") or "paragraph"),
                    reading_order=int(b.get("reading_order", 0) or 0),
                    native_confidence=float(b.get("native_confidence", 1.0) or 1.0),
                )
            )
    return RawDocument(
        source_pdf=str(data.get("source_pdf", "")),
        total_pages=int(data.get("total_pages", 0) or 0),
        pages=[int(x) for x in (data.get("pages", []) or []) if isinstance(x, (int, float, str))],
        blocks=blocks,
    )


def structured_document_from_dict(data: Dict[str, object]) -> StructuredDocument:
    sections = []
    for x in (data.get("sections", []) or []):
        if isinstance(x, dict):
            sections.append(
                StructuredSection(
                    title=str(x.get("title", "")),
                    level=int(x.get("level", 1) or 1),
                    block_ids=[str(i) for i in (x.get("block_ids", []) or [])],
                )
            )
    figures = []
    for x in (data.get("figures", []) or []):
        if isinstance(x, dict):
            figures.append(
                StructuredFigure(
                    figure_id=str(x.get("figure_id", "")),
                    caption=str(x.get("caption", "")),
                    page=int(x.get("page", 0) or 0),
                    block_id=str(x.get("block_id", "")),
                )
            )
    tables = []
    for x in (data.get("tables", []) or []):
        if isinstance(x, dict):
            tables.append(
                StructuredFigure(
                    figure_id=str(x.get("figure_id", "")),
                    caption=str(x.get("caption", "")),
                    page=int(x.get("page", 0) or 0),
                    block_id=str(x.get("block_id", "")),
                )
            )
    equations = []
    for x in (data.get("equations", []) or []):
        if isinstance(x, dict):
            equations.append(
                StructuredEquation(
                    equation_id=str(x.get("equation_id", "")),
                    text=str(x.get("text", "")),
                    page=int(x.get("page", 0) or 0),
                    block_id=str(x.get("block_id", "")),
                )
            )
    block_map_in = data.get("block_map", {}) if isinstance(data, dict) else {}
    block_map: Dict[str, RawBlock] = {}
    if isinstance(block_map_in, dict):
        for k, v in block_map_in.items():
            if isinstance(v, dict):
                block_map[str(k)] = raw_document_from_dict(
                    {"source_pdf": "", "total_pages": 0, "pages": [], "blocks": [v]}
                ).blocks[0]
    return StructuredDocument(
        source_pdf=str(data.get("source_pdf", "")),
        title=str(data.get("title", "")),
        authors=str(data.get("authors", "")),
        abstract=str(data.get("abstract", "")),
        sections=sections,
        figures=figures,
        tables=tables,
        equations=equations,
        references=[str(x) for x in (data.get("references", []) or [])],
        appendices=[str(x) for x in (data.get("appendices", []) or [])],
        block_map=block_map,
    )


def translated_document_from_dict(data: Dict[str, object]) -> TranslatedDocument:
    blocks: List[TranslatedBlock] = []
    for b in (data.get("blocks", []) or []):
        if isinstance(b, dict):
            blocks.append(
                TranslatedBlock(
                    block_id=str(b.get("block_id", "")),
                    source_text=str(b.get("source_text", "")),
                    translated_text=str(b.get("translated_text", "")),
                    terms_used=[str(x) for x in (b.get("terms_used", []) or [])],
                    uncertainty=str(b.get("uncertainty", "")),
                    flags=[str(x) for x in (b.get("flags", []) or [])],
                )
            )
    return TranslatedDocument(source_pdf=str(data.get("source_pdf", "")), blocks=blocks)
