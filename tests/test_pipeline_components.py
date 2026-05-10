import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.schemas import RawBlock, RawDocument, StructuredDocument, StructuredSection, TranslatedBlock, TranslatedDocument
from app.skills.confidence_score import ConfidenceScoreSkill
from app.skills.latex_compile import LatexCompileSkill
from app.skills.latex_render import LatexRenderSkill
from app.skills.translation_review import TranslationReviewSkill
from app.utils.llm_client import sanitize_response_text


class PipelineComponentTests(unittest.TestCase):
    def test_confidence_routes_low_quality_blocks(self):
        raw = RawDocument(
            source_pdf="x.pdf",
            total_pages=1,
            pages=[1],
            blocks=[
                RawBlock("b1", 1, (0, 0, 1, 1), "clean paragraph with content"),
                RawBlock("b2", 1, (0, 0, 1, 1), "� � �"),
            ],
        )
        result = ConfidenceScoreSkill(low_threshold=0.7).run(raw)
        self.assertIn("b2", result["low_confidence_block_ids"])

    def test_render_emits_basic_latex(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "main.tex"
            struct = StructuredDocument(
                source_pdf="x.pdf",
                title="Demo",
                sections=[StructuredSection(title="Intro", level=1, block_ids=["b1"])],
                block_map={"b1": RawBlock("b1", 1, (0, 0, 1, 1), "source")},
            )
            trans = TranslatedDocument(source_pdf="x.pdf", blocks=[TranslatedBlock("b1", "source", "这是正文。")])
            LatexRenderSkill().run(struct, trans, out)
            text = out.read_text(encoding="utf-8")
            self.assertIn(r"\begin{document}", text)
            self.assertIn("这是正文。", text)

    def test_review_detects_numeric_diff(self):
        struct = StructuredDocument(
            source_pdf="x.pdf",
            sections=[StructuredSection(title="Intro", level=1, block_ids=["b1"])],
            block_map={"b1": RawBlock("b1", 1, (0, 0, 1, 1), "accuracy 95.2 in [12]")},
        )
        trans = TranslatedDocument(
            source_pdf="x.pdf",
            blocks=[TranslatedBlock("b1", "accuracy 95.2 in [12]", "准确率 96.2 在 [13]")],
        )
        rpt = TranslationReviewSkill().run(struct, trans, terminology={})
        self.assertTrue(rpt.numeric_diffs)
        self.assertTrue(rpt.citation_issues)

    def test_compile_invokes_subprocess(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            tex = wd / "main.tex"
            log = wd / "compile.log"
            tex.write_text("\\documentclass{article}\\begin{document}ok\\end{document}", encoding="utf-8")
            skill = LatexCompileSkill(compile_script=None)
            proc = mock.Mock()
            proc.returncode = 0
            proc.stdout = "ok"
            proc.stderr = ""
            with mock.patch("subprocess.run", return_value=proc) as m:
                ok, _ = skill.run(wd, tex, log)
                self.assertTrue(ok)
                self.assertGreaterEqual(m.call_count, 2)

    def test_sanitize_response_text(self):
        raw = "Thinking Process:\nI should reason\n```latex\n\\section{A}\n```"
        cleaned = sanitize_response_text(raw)
        self.assertNotIn("Thinking Process", cleaned)
        self.assertTrue(cleaned.strip())
        self.assertIn("section{A}", cleaned)


if __name__ == "__main__":
    unittest.main()
