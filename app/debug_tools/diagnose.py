from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

from app.mcp_server.core import MCPToolRegistry
from app.mcp_server.server_http import MCPHTTPServer


@dataclass
class CheckResult:
    name: str
    ok: bool
    duration_sec: float
    detail: str
    error: str = ""
    skipped: bool = False


class ConsoleReporter:
    def __init__(self, no_color: bool = False) -> None:
        self.no_color = no_color
        encoding = str(getattr(sys.stdout, "encoding", "") or "").lower()
        self.use_unicode = "utf" in encoding

    def _style(self, text: str, color: str) -> str:
        if self.no_color:
            return text
        color_map = {
            "green": "\033[32m",
            "red": "\033[31m",
            "yellow": "\033[33m",
            "cyan": "\033[36m",
            "gray": "\033[90m",
        }
        return f"{color_map.get(color, '')}{text}\033[0m"

    def step_start(self, index: int, total: int, name: str) -> None:
        marker = "▶" if self.use_unicode else ">"
        print(self._style(f"[{index}/{total}] {marker} {name}", "cyan"))

    def step_end(self, result: CheckResult) -> None:
        if result.skipped:
            status = self._style("SKIP", "yellow")
        else:
            status = self._style("PASS", "green") if result.ok else self._style("FAIL", "red")
        elapsed = self._style(f"{result.duration_sec:.2f}s", "gray")
        print(f"    {status} | {result.detail} | {elapsed}")
        if result.error:
            print(f"    {self._style('ERROR', 'yellow')}: {result.error}")

    def summary(self, results: List[CheckResult], skipped_notes: List[str] | None = None) -> None:
        total = len(results)
        skipped = sum(1 for r in results if r.skipped)
        passed = sum(1 for r in results if r.ok and not r.skipped)
        failed = total - passed - skipped
        duration = sum(r.duration_sec for r in results)
        color = "green" if failed == 0 else "red"
        print("")
        print(self._style(f"Summary: {passed} passed, {skipped} skipped, {failed} failed, {duration:.2f}s", color))
        notes = skipped_notes or []
        for note in notes:
            print(self._style(f"  - skipped: {note}", "yellow"))


def extract_model_ids(payload: Dict[str, Any]) -> List[str]:
    ids: List[str] = []
    data = payload.get("data", [])
    if not isinstance(data, list):
        return ids
    for item in data:
        if isinstance(item, dict):
            model_id = str(item.get("id", "")).strip()
            if model_id:
                ids.append(model_id)
    return ids


def _normalize_base_url(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if base.endswith("/models"):
        base = base[: -len("/models")]
    if not base.endswith("/v1"):
        base = base + "/v1"
    return base


def http_get_json(url: str, timeout: int = 8) -> Dict[str, Any]:
    req = urllib.request.Request(url=url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def http_post_json(url: str, payload: Dict[str, Any], timeout: int = 8) -> Dict[str, Any]:
    req = urllib.request.Request(
        url=url,
        method="POST",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def _call_mcp_stdio(requests: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.mcp_server.server_stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    responses: List[Dict[str, Any]] = []
    try:
        if proc.stdin is None or proc.stdout is None:
            raise RuntimeError("stdio server pipes are unavailable")
        for req in requests:
            wire = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
            proc.stdin.write(wire)
            proc.stdin.flush()
            line = proc.stdout.readline()
            if not line:
                raise RuntimeError("stdio server returned empty response")
            text = line.decode("utf-8", errors="replace").strip()
            responses.append(json.loads(text))
    finally:
        proc.terminate()
        proc.wait(timeout=5)
    return responses


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def check_llm_models(base_url: str) -> str:
    normalized = _normalize_base_url(base_url)
    payload = http_get_json(f"{normalized}/models", timeout=8)
    models = extract_model_ids(payload)
    if not models:
        raise RuntimeError("No models returned from /models")
    return f"reachable={normalized} models={models[:3]}"


def check_registry_contract() -> str:
    reg = MCPToolRegistry()
    tools = reg.list_tools()
    if len(tools) < 10:
        raise RuntimeError("Tool count is unexpectedly low")
    first = tools[0]
    for field in ["description", "parameter_contract", "examples", "missing_info_protocol"]:
        if field not in first:
            raise RuntimeError(f"Missing capability field in tools/list: {field}")
    out = reg.call(
        "preflight_validate",
        {"call": {"name": "run_pipeline", "arguments": {"pdf_path": "papers_repo/demo.pdf"}}},
    )
    result = out.get("result", {}) if isinstance(out, dict) else {}
    missing = result.get("missing_fields", [])
    if "out_dir" not in missing:
        raise RuntimeError(f"Expected missing out_dir, got {missing}")
    return f"tool_count={len(tools)} missing_fields={missing}"


def check_registry_hard_mode() -> str:
    reg = MCPToolRegistry()
    out = reg.call("run_pipeline", {"pdf_path": "papers_repo/demo.pdf", "missing_info_mode": "hard"})
    if out.get("ok") is not False:
        raise RuntimeError("hard mode should return ok=false")
    if out.get("error_code") != "MISSING_INPUT":
        raise RuntimeError(f"unexpected error_code={out.get('error_code')}")
    missing = out.get("need_more_info", {}).get("missing_fields", [])
    return f"error_code=MISSING_INPUT missing_fields={missing}"


def check_invocation_bundle() -> str:
    reg = MCPToolRegistry()
    out = reg.call(
        "build_pipeline_invocation",
        {"pdf_path": "papers_repo/demo.pdf", "endpoint_profile": "local"},
    )
    if not out.get("ok"):
        raise RuntimeError("build_pipeline_invocation returned not ok")
    result = out.get("result", {})
    if not isinstance(result, dict):
        raise RuntimeError("build_pipeline_invocation result is not an object")
    workflow = result.get("workflow", [])
    if not isinstance(workflow, list) or len(workflow) != 3:
        raise RuntimeError(f"Unexpected workflow shape: {workflow}")
    args = result.get("resolved_run_pipeline_arguments", {})
    if str(args.get("base_url", "")).strip() != "http://127.0.0.1:5000/v1":
        raise RuntimeError(f"Unexpected resolved base_url: {args.get('base_url')}")
    return f"ready={result.get('ready')} workflow_steps={len(workflow)}"


def check_stdio_contract() -> str:
    requests = [
        {"id": "1", "method": "tools/list", "params": {}},
        {
            "id": "2",
            "method": "tools/call",
            "params": {
                "name": "preflight_validate",
                "arguments": {"call": {"name": "run_pipeline", "arguments": {"pdf_path": "papers_repo/demo.pdf"}}},
            },
        },
    ]
    responses = _call_mcp_stdio(requests)
    if len(responses) != 2:
        raise RuntimeError("Unexpected stdio response count")
    tools = responses[0].get("result", {}).get("tools", [])
    if not isinstance(tools, list) or len(tools) < 10:
        raise RuntimeError("tools/list returned too few tools")
    missing = responses[1].get("result", {}).get("missing_fields", [])
    if "out_dir" not in missing:
        raise RuntimeError(f"Expected missing out_dir via stdio, got {missing}")
    return f"tools={len(tools)} missing_fields={missing}"


def check_http_contract() -> str:
    port = _free_port()
    server = MCPHTTPServer(host="127.0.0.1", port=port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.2)
    try:
        health = http_get_json(f"http://127.0.0.1:{port}/health")
        if not health.get("ok"):
            raise RuntimeError("HTTP /health returned not ok")
        tools = http_post_json(f"http://127.0.0.1:{port}/tools/list", {})
        tool_list = tools.get("result", {}).get("tools", [])
        if not isinstance(tool_list, list) or len(tool_list) < 10:
            raise RuntimeError("HTTP tools/list returned too few tools")
        preflight = http_post_json(
            f"http://127.0.0.1:{port}/tools/call",
            {
                "name": "preflight_validate",
                "arguments": {"call": {"name": "run_pipeline", "arguments": {"pdf_path": "papers_repo/demo.pdf"}}},
            },
        )
        missing = preflight.get("result", {}).get("missing_fields", [])
        if "out_dir" not in missing:
            raise RuntimeError(f"Expected missing out_dir via HTTP, got {missing}")
        return f"health_ok=true tools={len(tool_list)} missing_fields={missing}"
    finally:
        server.shutdown()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Debug diagnostics for PDFTranslateAgent.")
    parser.add_argument(
        "--base-url",
        default=os.getenv("OPENAI_BASE_URL", "http://127.0.0.1:5000/v1"),
        help="OpenAI-compatible base URL for LLM connectivity check.",
    )
    parser.add_argument("--profile", choices=["quick", "full"], default="quick")
    parser.add_argument("--json-out", default="", help="Optional file path for JSON report.")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI colors in console output.")
    parser.add_argument(
        "--skip-llm-check",
        action="store_true",
        help="Skip the /v1/models LLM connectivity check (useful in CI without local vLLM).",
    )
    return parser.parse_args()


def run_checks(profile: str, base_url: str, json_out: str, no_color: bool, skip_llm_check: bool = False) -> int:
    checks: List[Tuple[str, Callable[[], str]]] = []
    skipped_checks: List[Dict[str, str]] = []
    if skip_llm_check:
        skipped_checks.append({"name": "LLM /v1/models connectivity", "reason": "--skip-llm-check enabled"})
    else:
        checks.append(("LLM /v1/models connectivity", lambda: check_llm_models(base_url)))
    checks.extend(
        [
            ("Registry capability contract", check_registry_contract),
            ("Invocation bundle output", check_invocation_bundle),
            ("MCP stdio tool flow", check_stdio_contract),
            ("MCP HTTP tool flow", check_http_contract),
        ]
    )
    if profile == "full":
        checks.append(("Registry hard missing-info mode", check_registry_hard_mode))

    reporter = ConsoleReporter(no_color=no_color)
    results: List[CheckResult] = []
    total = len(checks)
    for idx, (name, fn) in enumerate(checks, start=1):
        reporter.step_start(idx, total, name)
        start = time.perf_counter()
        try:
            detail = fn()
            result = CheckResult(name=name, ok=True, duration_sec=time.perf_counter() - start, detail=detail)
        except Exception as exc:
            result = CheckResult(
                name=name,
                ok=False,
                duration_sec=time.perf_counter() - start,
                detail="step failed",
                error=str(exc),
            )
        reporter.step_end(result)
        results.append(result)

    skipped_notes = [f"{item['name']} ({item['reason']})" for item in skipped_checks]
    reporter.summary(results, skipped_notes=skipped_notes)
    all_passed = all(r.ok for r in results)
    if json_out.strip():
        out_path = Path(json_out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "profile": profile,
            "base_url": _normalize_base_url(base_url),
            "all_passed": all_passed,
            "options": {"skip_llm_check": skip_llm_check},
            "skipped_checks": skipped_checks,
            "results": [asdict(r) for r in results],
        }
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"JSON report written: {out_path}")

    return 0 if all_passed else 1


def main() -> int:
    args = parse_args()
    return run_checks(
        profile=str(args.profile),
        base_url=str(args.base_url),
        json_out=str(args.json_out),
        no_color=bool(args.no_color),
        skip_llm_check=bool(args.skip_llm_check),
    )


if __name__ == "__main__":
    raise SystemExit(main())
