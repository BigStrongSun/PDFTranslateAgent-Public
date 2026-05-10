from __future__ import annotations

import json
import sys
from typing import Any, Dict

from app.mcp_server.core import MCPToolRegistry, parse_json_safely


class MCPStdioServer:
    """Minimal MCP-like stdio server for tool listing/calling."""

    def __init__(self) -> None:
        self.registry = MCPToolRegistry()

    def run(self) -> int:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            req = parse_json_safely(line)
            resp = self._handle(req)
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        return 0

    def _handle(self, req: Dict[str, Any]) -> Dict[str, Any]:
        req_id = req.get("id", None)
        method = str(req.get("method", "") or "")
        params = req.get("params", {})
        if not isinstance(params, dict):
            params = {}

        if method in {"tools/list", "mcp.tools.list"}:
            return {"id": req_id, "ok": True, "result": {"tools": self.registry.list_tools()}}

        if method in {"tools/call", "mcp.tools.call"}:
            name = str(params.get("name", "") or "")
            arguments = params.get("arguments", {})
            if not isinstance(arguments, dict):
                arguments = {}
            out = self.registry.call(name, arguments)
            return {"id": req_id, **out}

        return {
            "id": req_id,
            "ok": False,
            "error_code": "METHOD_NOT_FOUND",
            "message": f"Unknown method: {method}",
            "details": None,
        }


def main() -> int:
    return MCPStdioServer().run()


if __name__ == "__main__":
    raise SystemExit(main())
