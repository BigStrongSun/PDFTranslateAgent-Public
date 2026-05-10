from __future__ import annotations

import json
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict
from urllib.parse import urlparse

from app.mcp_server.core import MCPToolRegistry, parse_json_safely


class _Handler(BaseHTTPRequestHandler):
    registry: MCPToolRegistry

    def _send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/health":
            self._send_json({"ok": True, "service": "mcp-http", "tools": len(self.registry.list_tools())})
            return
        if path == "/sse":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            for i in range(3):
                msg = f"event: ping\\ndata: {json.dumps({'seq': i, 'ts': time.time()})}\\n\\n"
                self.wfile.write(msg.encode("utf-8"))
                self.wfile.flush()
                time.sleep(0.25)
            return
        self._send_json({"ok": False, "error_code": "NOT_FOUND", "message": f"Unknown path: {path}", "details": None}, status=404)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length).decode("utf-8", errors="ignore") if length > 0 else "{}"
        req = parse_json_safely(raw)

        if path == "/tools/list":
            self._send_json({"ok": True, "result": {"tools": self.registry.list_tools()}})
            return

        if path == "/tools/call":
            name = str(req.get("name", "") or "")
            arguments = req.get("arguments", {})
            if not isinstance(arguments, dict):
                arguments = {}
            self._send_json(self.registry.call(name, arguments))
            return

        if path == "/mcp":
            method = str(req.get("method", "") or "")
            req_id = req.get("id", None)
            params = req.get("params", {})
            if not isinstance(params, dict):
                params = {}
            if method in {"tools/list", "mcp.tools.list"}:
                self._send_json({"id": req_id, "ok": True, "result": {"tools": self.registry.list_tools()}})
                return
            if method in {"tools/call", "mcp.tools.call"}:
                name = str(params.get("name", "") or "")
                arguments = params.get("arguments", {})
                if not isinstance(arguments, dict):
                    arguments = {}
                out = self.registry.call(name, arguments)
                out["id"] = req_id
                self._send_json(out)
                return
            self._send_json({"id": req_id, "ok": False, "error_code": "METHOD_NOT_FOUND", "message": method, "details": None}, status=404)
            return

        self._send_json({"ok": False, "error_code": "NOT_FOUND", "message": f"Unknown path: {path}", "details": None}, status=404)


class MCPHTTPServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 8787) -> None:
        self.host = host
        self.port = port
        self.registry = MCPToolRegistry()
        handler = type("MCPHandler", (_Handler,), {})
        handler.registry = self.registry
        self._server = ThreadingHTTPServer((self.host, self.port), handler)

    def serve_forever(self) -> None:
        self._server.serve_forever()

    def shutdown(self) -> None:
        self._server.shutdown()
        self._server.server_close()


if __name__ == "__main__":
    MCPHTTPServer().serve_forever()
