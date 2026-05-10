# Local Paper Translation Pipeline

This package provides a structured local agent pipeline:

1. `pdf_native_extract`
2. `layout_reconstruct`
3. `confidence_score`
4. `vision_repair`
5. `terminology_manage`
6. `paper_translate`
7. `translation_review`
8. `latex_render`
9. `latex_compile`

All skills pass structured data (`app.schemas`) and write intermediate JSON artifacts.

## MCP Tool Contract Additions

`app.mcp_server.core.MCPToolRegistry` now provides:

- capability metadata per tool (`description`, `parameter_contract`, `examples`, `missing_info_protocol`)
- unified argument preprocessing for all tools
  - defaults merge from `config/agent.defaults.yaml`
  - env override pattern: `PDF_AGENT__<TOOL>__<PARAM>(__<SUB_PARAM>...)`
  - runtime argument override
- missing info handshake modes:
  - `soft`: `ok=true` + `status=need_more_info`
  - `hard`: `ok=false` + `error_code=MISSING_INPUT`
- `preflight_validate` tool for single/batch validation before execution
- `build_pipeline_invocation` tool for deterministic agent-call bundle output

## Debug Tool

Run local diagnostics with status output:

```powershell
python -m app.debug_tools.diagnose --profile quick
```

For machine-readable report:

```powershell
python -m app.debug_tools.diagnose --profile full --json-out ".\artifacts\debug_report.json"
```
