import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.debug_tools import diagnose


class DiagnoseToolTests(unittest.TestCase):
    def test_extract_model_ids(self):
        payload = {
            "object": "list",
            "data": [
                {"id": "qwen3.5"},
                {"id": "model-b"},
                {"name": "no-id"},
            ],
        }
        self.assertEqual(diagnose.extract_model_ids(payload), ["qwen3.5", "model-b"])

    @mock.patch("app.debug_tools.diagnose.http_get_json")
    def test_check_llm_models(self, mocked_get):
        mocked_get.return_value = {"data": [{"id": "qwen3.5"}]}
        detail = diagnose.check_llm_models("http://127.0.0.1:5000/v1")
        self.assertIn("qwen3.5", detail)

    def test_check_registry_contract(self):
        detail = diagnose.check_registry_contract()
        self.assertIn("tool_count=", detail)
        self.assertIn("out_dir", detail)

    def test_run_checks_writes_json_report(self):
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "diag_report.json"
            with mock.patch("app.debug_tools.diagnose.check_llm_models", return_value="ok"), mock.patch(
                "app.debug_tools.diagnose.check_registry_contract", return_value="ok"
            ), mock.patch(
                "app.debug_tools.diagnose.check_invocation_bundle", return_value="ok"
            ), mock.patch("app.debug_tools.diagnose.check_stdio_contract", return_value="ok"), mock.patch(
                "app.debug_tools.diagnose.check_http_contract", return_value="ok"
            ), mock.patch(
                "app.debug_tools.diagnose.check_registry_hard_mode", return_value="ok"
            ):
                code = diagnose.run_checks(
                    profile="full",
                    base_url="http://127.0.0.1:5000/v1",
                    json_out=str(out_file),
                    no_color=True,
                    skip_llm_check=False,
                )
            self.assertEqual(code, 0)
            self.assertTrue(out_file.exists())
            payload = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertTrue(payload.get("all_passed"))
            self.assertEqual(payload.get("profile"), "full")
            self.assertFalse(payload.get("options", {}).get("skip_llm_check"))
            self.assertEqual(payload.get("skipped_checks", []), [])

    def test_run_checks_skip_llm_does_not_call_llm_check(self):
        with mock.patch("app.debug_tools.diagnose.check_llm_models") as mocked_llm, mock.patch(
            "app.debug_tools.diagnose.check_registry_contract", return_value="ok"
        ), mock.patch(
            "app.debug_tools.diagnose.check_invocation_bundle", return_value="ok"
        ), mock.patch("app.debug_tools.diagnose.check_stdio_contract", return_value="ok"), mock.patch(
            "app.debug_tools.diagnose.check_http_contract", return_value="ok"
        ):
            code = diagnose.run_checks(
                profile="quick",
                base_url="http://127.0.0.1:5000/v1",
                json_out="",
                no_color=True,
                skip_llm_check=True,
            )
        self.assertEqual(code, 0)
        mocked_llm.assert_not_called()

    def test_run_checks_default_calls_llm_check(self):
        with mock.patch("app.debug_tools.diagnose.check_llm_models", return_value="ok") as mocked_llm, mock.patch(
            "app.debug_tools.diagnose.check_registry_contract", return_value="ok"
        ), mock.patch(
            "app.debug_tools.diagnose.check_invocation_bundle", return_value="ok"
        ), mock.patch("app.debug_tools.diagnose.check_stdio_contract", return_value="ok"), mock.patch(
            "app.debug_tools.diagnose.check_http_contract", return_value="ok"
        ):
            code = diagnose.run_checks(
                profile="quick",
                base_url="http://127.0.0.1:5000/v1",
                json_out="",
                no_color=True,
                skip_llm_check=False,
            )
        self.assertEqual(code, 0)
        mocked_llm.assert_called_once()


if __name__ == "__main__":
    unittest.main()
