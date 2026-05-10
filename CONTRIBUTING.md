# Contributing Guide

Thanks for contributing to `PDFTranslateAgent` 🎉

## 1) Setup

- Fork and clone the repository.
- Create a feature branch from `main`.
- Install dependencies:
  - Windows: `.\scripts\bootstrap.ps1`
  - Linux/WSL: `bash ./scripts/bootstrap.sh`

## 2) Branch / Commit / PR Conventions

- Branch naming:
  - `feat/<short-topic>`
  - `fix/<short-topic>`
  - `docs/<short-topic>`
  - `test/<short-topic>`
- Commit message format (recommended): `type(scope): summary`
  - Example: `fix(diagnose): support skip llm check in ci`
- Open PR against `main`.

## 3) Required Checks Before PR

Run these locally before opening/updating a PR:

```powershell
python -m unittest discover -s tests -v
python -m app.debug_tools.diagnose --profile quick --skip-llm-check
```

Notes:
- `--skip-llm-check` is for CI-compatible validation without local vLLM.
- If you have local vLLM, also run:
  - `python -m app.debug_tools.diagnose --profile quick --base-url http://127.0.0.1:5000/v1`

## 4) Local vs CI Boundaries

- **CI must not depend on a local/private LLM endpoint**.
- CI only runs reproducible checks:
  - Unit tests
  - Diagnose quick profile with `--skip-llm-check`
- Local integration checks (real translation with local vLLM) are encouraged but optional for CI.

## 5) MCP / Local LLM Guardrails

- Keep `run_local_translate_agent` local-first (`local_only=true` by default).
- Do not switch defaults to public endpoints.
- If you change MCP tool contracts, update:
  - `README.md`
  - `docs/USAGE_AND_ACCESS.md`
  - tests in `tests/test_mcp_server.py`

## 6) PR Checklist

Please include in PR description:

- What changed
- Why it changed
- How it was tested (commands + key output)
- Whether API/tool contract changed
- Docs updated (yes/no)
