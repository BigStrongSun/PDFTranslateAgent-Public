import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pypdf import PdfWriter

from app.orchestrator.pipeline import PaperPipelineOrchestrator, PipelineOptions


class OrchestratorSmokeTests(unittest.TestCase):
    def test_pipeline_smoke_skip_compile(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            pdf = td_path / "sample.pdf"
            out = td_path / "out"

            w = PdfWriter()
            w.add_blank_page(width=300, height=300)
            with pdf.open("wb") as f:
                w.write(f)

            options = PipelineOptions(
                pdf_path=pdf,
                out_dir=out,
                base_url="http://127.0.0.1:9999/v1",
                model="auto",
                skip_compile=True,
                enable_vision_repair=False,
            )

            with mock.patch("app.utils.llm_client.LocalLLMClient.ensure_model", return_value="mock-model"):
                with mock.patch("app.utils.llm_client.LocalLLMClient.translate_block", return_value=""):
                    result = PaperPipelineOrchestrator(options).run()

            self.assertTrue((out / "document_raw.json").exists())
            self.assertTrue((out / "document_structured.json").exists())
            self.assertTrue((out / "main.tex").exists())
            self.assertEqual(result["compile_summary"], "skipped")

    def test_pipeline_emits_status_events(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            pdf = td_path / "sample.pdf"
            out = td_path / "out"

            w = PdfWriter()
            w.add_blank_page(width=300, height=300)
            with pdf.open("wb") as f:
                w.write(f)

            events = []

            def on_status(stage: str, payload: dict) -> None:
                events.append((stage, payload))

            options = PipelineOptions(
                pdf_path=pdf,
                out_dir=out,
                base_url="http://127.0.0.1:9999/v1",
                model="auto",
                skip_compile=True,
                enable_vision_repair=False,
                status_callback=on_status,
            )

            with mock.patch("app.utils.llm_client.LocalLLMClient.ensure_model", return_value="mock-model"):
                with mock.patch("app.utils.llm_client.LocalLLMClient.translate_block", return_value=""):
                    PaperPipelineOrchestrator(options).run()

            names = [name for name, _payload in events]
            self.assertIn("pipeline_start", names)
            self.assertIn("paper_translate_done", names)
            self.assertIn("pipeline_done", names)
            self.assertGreaterEqual(len(names), 8)


if __name__ == "__main__":
    unittest.main()
