import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from app.mcp_server import core as mcp_core
from app.mcp_server.core import MCPToolRegistry
from app.mcp_server.server_http import MCPHTTPServer


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class MCPServerTests(unittest.TestCase):
    def test_registry_has_expected_tools(self):
        reg = MCPToolRegistry()
        tools = reg.list_tools()
        names = {t["name"] for t in tools}
        expected = {
            "pdf_native_extract",
            "layout_reconstruct",
            "confidence_score",
            "vision_repair",
            "terminology_manage",
            "paper_translate",
            "translation_review",
            "latex_render",
            "latex_compile",
            "run_pipeline",
            "get_artifacts",
            "preflight_validate",
            "build_pipeline_invocation",
            "run_local_translate_agent",
        }
        self.assertTrue(expected.issubset(names))
        one = tools[0]
        self.assertIn("description", one)
        self.assertIn("parameter_contract", one)
        self.assertIn("examples", one)
        self.assertIn("missing_info_protocol", one)

    def test_preflight_single_missing_fields(self):
        reg = MCPToolRegistry()
        out = reg.call(
            "preflight_validate",
            {"call": {"name": "run_pipeline", "arguments": {"pdf_path": "papers_repo/demo.pdf"}}},
        )
        self.assertTrue(out.get("ok"))
        result = out.get("result", {})
        self.assertFalse(result.get("ready"))
        self.assertIn("out_dir", result.get("missing_fields", []))
        self.assertNotIn("base_url", result.get("missing_fields", []))
        self.assertNotIn("model", result.get("missing_fields", []))
        self.assertTrue(
            any(
                isinstance(q, dict) and "question_zh" in q and "question_en" in q
                for q in result.get("questions", [])
            )
        )

    def test_preflight_batch_mixed(self):
        reg = MCPToolRegistry()
        out = reg.call(
            "preflight_validate",
            {
                "calls": [
                    {"name": "get_artifacts", "arguments": {}},
                    {
                        "name": "confidence_score",
                        "arguments": {
                            "raw_document": {"source_pdf": "x.pdf", "total_pages": 1, "pages": [1], "blocks": []}
                        },
                    },
                ]
            },
        )
        self.assertTrue(out.get("ok"))
        result = out.get("result", {})
        self.assertFalse(result.get("ready"))
        checks = result.get("checks", [])
        self.assertEqual(len(checks), 2)
        self.assertFalse(checks[0].get("ready"))
        self.assertTrue(checks[1].get("ready"))

    def test_missing_info_soft_and_hard(self):
        reg = MCPToolRegistry()
        soft = reg.call("run_pipeline", {"pdf_path": "papers_repo/demo.pdf"})
        self.assertTrue(soft.get("ok"))
        self.assertEqual(soft.get("status"), "need_more_info")
        self.assertIn("missing_fields", soft.get("need_more_info", {}))

        hard = reg.call("run_pipeline", {"pdf_path": "papers_repo/demo.pdf", "missing_info_mode": "hard"})
        self.assertFalse(hard.get("ok"))
        self.assertEqual(hard.get("error_code"), "MISSING_INPUT")
        self.assertIn("need_more_info", hard)

    def test_build_pipeline_invocation_bundle(self):
        reg = MCPToolRegistry()
        out = reg.call(
            "build_pipeline_invocation",
            {"pdf_path": "papers_repo/demo.pdf", "endpoint_profile": "tailscale"},
        )
        self.assertTrue(out.get("ok"))
        result = out.get("result", {})
        self.assertTrue(result.get("ready"))
        self.assertEqual(result.get("endpoint_profile"), "tailscale")
        args = result.get("resolved_run_pipeline_arguments", {})
        self.assertEqual(args.get("base_url"), "http://100.64.0.1:5000/v1")
        self.assertTrue(str(args.get("out_dir", "")).startswith("artifacts"))
        workflow = result.get("workflow", [])
        self.assertEqual(len(workflow), 3)

    def test_run_local_translate_agent_local_only_guard(self):
        reg = MCPToolRegistry()
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "sample.pdf"
            pdf.write_bytes(b"%PDF-1.4\n%test\n")
            out = reg.call(
                "run_local_translate_agent",
                {
                    "pdf_path": str(pdf),
                    "base_url": "https://api.example.com/v1",
                },
            )
        self.assertFalse(out.get("ok"))
        self.assertEqual(out.get("error_code"), "LOCAL_BASE_URL_REQUIRED")

    @mock.patch("app.mcp_server.core.subprocess.run")
    def test_run_local_translate_agent_invokes_runner(self, mocked_run):
        mocked_run.return_value = mock.Mock(returncode=0, stdout="[done]", stderr="")
        reg = MCPToolRegistry()
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "sample.pdf"
            pdf.write_bytes(b"%PDF-1.4\n%test\n")
            out_dir = Path(td) / "out"
            out = reg.call(
                "run_local_translate_agent",
                {
                    "pdf_path": str(pdf),
                    "out_dir": str(out_dir),
                    "base_url": "http://127.0.0.1:5000/v1",
                    "model": "auto",
                    "skip_compile": True,
                    "llm_block_budget": 2,
                },
            )
        self.assertTrue(out.get("ok"))
        result = out.get("result", {})
        self.assertEqual(result.get("status"), "completed")
        command = result.get("command", [])
        self.assertIn("-m", command)
        self.assertIn("app.debug_tools.local_translate_runner", command)
        self.assertEqual(result.get("llm", {}).get("base_url"), "http://127.0.0.1:5000/v1")
        mocked_run.assert_called_once()

    def test_argument_precedence_yaml_env_call(self):
        if mcp_core.yaml is None:
            self.skipTest("PyYAML unavailable in runtime")

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "agent.defaults.yaml"
            cfg_path.write_text(
                "\n".join(
                    [
                        "global:",
                        "  missing_info_mode: soft",
                        "tools:",
                        "  run_pipeline:",
                        "    provider: config-provider",
                        "    llm_timeout_sec: 17",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            env_patch = {
                "PDF_AGENT__RUN_PIPELINE__PROVIDER": "env-provider",
                "PDF_AGENT__RUN_PIPELINE__SKIP_COMPILE": "true",
            }
            with mock.patch.dict(os.environ, env_patch, clear=False):
                reg = MCPToolRegistry(config_path=cfg_path)
                out = reg.call(
                    "preflight_validate",
                    {
                        "call": {
                            "name": "run_pipeline",
                            "arguments": {
                                "pdf_path": "papers_repo/demo.pdf",
                                "provider": "arg-provider",
                            },
                        }
                    },
                )
                self.assertTrue(out.get("ok"))
                norm = out.get("result", {}).get("normalized_arguments", {})
                self.assertEqual(norm.get("provider"), "arg-provider")
                self.assertTrue(norm.get("skip_compile"))
                self.assertEqual(norm.get("llm_timeout_sec"), 17)

    def test_stdio_tools_list_smoke(self):
        proc = subprocess.Popen(
            ["python", "-m", "app.mcp_server.server_stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            req = {"id": "1", "method": "tools/list", "params": {}}
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            assert proc.stdout is not None
            line = proc.stdout.readline().strip()
            self.assertTrue(line)
            data = json.loads(line)
            self.assertTrue(data.get("ok"))
            tools = data.get("result", {}).get("tools", [])
            self.assertTrue(isinstance(tools, list) and len(tools) >= 10)
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            if proc.stdin:
                proc.stdin.close()
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()

    def test_http_tools_list_and_concurrency(self):
        port = _free_port()
        srv = MCPHTTPServer(host="127.0.0.1", port=port)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        time.sleep(0.2)

        try:
            url = f"http://127.0.0.1:{port}/tools/list"

            def call_once() -> dict:
                req = urllib.request.Request(
                    url=url,
                    method="POST",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return json.loads(resp.read().decode("utf-8", errors="ignore"))

            results = []
            threads = []

            def worker() -> None:
                results.append(call_once())

            for _ in range(3):
                th = threading.Thread(target=worker)
                threads.append(th)
                th.start()
            for th in threads:
                th.join(timeout=10)

            self.assertEqual(len(results), 3)
            for r in results:
                self.assertTrue(r.get("ok"))
                self.assertTrue(len(r.get("result", {}).get("tools", [])) >= 10)
        finally:
            srv.shutdown()

    def test_http_tools_call_get_artifacts(self):
        port = _free_port()
        srv = MCPHTTPServer(host="127.0.0.1", port=port)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        time.sleep(0.2)

        try:
            with tempfile.TemporaryDirectory() as td:
                req_body = {
                    "name": "get_artifacts",
                    "arguments": {"out_dir": td},
                }
                req = urllib.request.Request(
                    url=f"http://127.0.0.1:{port}/tools/call",
                    method="POST",
                    data=json.dumps(req_body, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                self.assertTrue(data.get("ok"))
                self.assertEqual(data.get("result", {}).get("out_dir"), str(Path(td).resolve()))
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
