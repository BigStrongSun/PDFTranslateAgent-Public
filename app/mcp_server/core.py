from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List
from urllib.parse import urlparse

from app.orchestrator.pipeline import PaperPipelineOrchestrator, PipelineOptions
from app.schemas import (
    raw_document_from_dict,
    structured_document_from_dict,
    translated_document_from_dict,
)
from app.skills.confidence_score import ConfidenceScoreSkill
from app.skills.latex_compile import LatexCompileSkill
from app.skills.latex_render import LatexRenderSkill
from app.skills.layout_reconstruct import LayoutReconstructSkill
from app.skills.paper_translate import PaperTranslateSkill
from app.skills.pdf_native_extract import PDFNativeExtractSkill
from app.skills.terminology_manage import TerminologyManageSkill
from app.skills.translation_review import TranslationReviewSkill
from app.skills.vision_repair import VisionRepairSkill
from app.utils.llm_client import LLMConfig, LocalLLMClient

try:
    import yaml
except Exception:  # pragma: no cover - optional at runtime
    yaml = None

ToolFn = Callable[[Dict[str, Any]], Dict[str, Any]]


@dataclass
class ToolSpec:
    fn: ToolFn
    input_schema: Dict[str, Any]
    description: str
    parameter_contract: Dict[str, Any]
    examples: List[Dict[str, Any]]
    missing_info_protocol: Dict[str, Any]


class MCPToolRegistry:
    ENV_PREFIX = "PDF_AGENT__"
    MISSING_INFO_MODES = {"soft", "hard"}
    DEFAULT_MISSING_INFO_MODE = "soft"
    CONTROL_FIELDS = {"missing_info_mode"}
    ENDPOINT_PROFILES = {
        "local": "http://127.0.0.1:5000/v1",
        "lan": "http://192.168.1.100:5000/v1",
        "tailscale": "http://100.64.0.1:5000/v1",
    }

    def __init__(self, config_path: Path | None = None) -> None:
        self.tools: Dict[str, ToolSpec] = {}
        self._config_path = config_path or (Path(__file__).resolve().parents[2] / "config" / "agent.defaults.yaml")
        self._config_data = self._load_yaml_defaults(self._config_path)
        self._register_defaults()

    def _register(
        self,
        name: str,
        fn: ToolFn,
        schema: Dict[str, Any],
        description: str,
        examples: List[Dict[str, Any]] | None = None,
    ) -> None:
        self.tools[name] = ToolSpec(
            fn=fn,
            input_schema=schema,
            description=description,
            parameter_contract=self._build_parameter_contract(name, schema),
            examples=examples or [],
            missing_info_protocol=self._missing_info_protocol_template(),
        )

    def list_tools(self) -> List[Dict[str, Any]]:
        out = []
        for name, spec in sorted(self.tools.items(), key=lambda x: x[0]):
            out.append(
                {
                    "name": name,
                    "input_schema": spec.input_schema,
                    "description": spec.description,
                    "parameter_contract": spec.parameter_contract,
                    "examples": spec.examples,
                    "missing_info_protocol": spec.missing_info_protocol,
                }
            )
        return out

    def call(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if name not in self.tools:
            return self._err("TOOL_NOT_FOUND", f"Unknown tool: {name}")
        spec = self.tools[name]
        prep = self._prepare_arguments(name=name, schema=spec.input_schema, raw_args=arguments or {})
        if not prep["ready"]:
            return self._format_missing_info_response(
                mode=prep["missing_info_mode"],
                tool_name=name,
                need_more_info=prep["need_more_info"],
                warnings=prep["warnings"],
            )
        normalized_arguments = prep["normalized_arguments"]
        warnings = prep["warnings"]
        try:
            result = spec.fn(normalized_arguments)
            if isinstance(result, dict) and "ok" in result:
                if warnings:
                    existing = result.get("warnings", [])
                    if not isinstance(existing, list):
                        existing = [str(existing)]
                    result["warnings"] = existing + warnings
                return result
            payload = {"ok": True, "result": result}
            if warnings:
                payload["warnings"] = warnings
            return payload
        except Exception as exc:
            details: Dict[str, Any] = {"normalized_arguments": normalized_arguments}
            if warnings:
                details["warnings"] = warnings
            return self._err("TOOL_EXECUTION_FAILED", str(exc), details=details)

    def _register_defaults(self) -> None:
        self._register(
            "pdf_native_extract",
            self._tool_pdf_native_extract,
            {"type": "object", "required": ["pdf_path"], "properties": {"pdf_path": {"type": "string"}}},
            description="Extract native text blocks and geometry from PDF.",
            examples=[{"pdf_path": "papers_repo/sample.pdf"}],
        )
        self._register(
            "layout_reconstruct",
            self._tool_layout_reconstruct,
            {"type": "object", "required": ["raw_document"], "properties": {"raw_document": {"type": "object"}}},
            description="Reconstruct section/figure/table/equation structure from raw blocks.",
            examples=[{"raw_document": {"source_pdf": "x.pdf", "total_pages": 1, "pages": [1], "blocks": []}}],
        )
        self._register(
            "confidence_score",
            self._tool_confidence_score,
            {
                "type": "object",
                "required": ["raw_document"],
                "properties": {"raw_document": {"type": "object"}, "low_threshold": {"type": "number"}},
            },
            description="Score extraction confidence and return low-confidence block ids.",
            examples=[{"raw_document": {"source_pdf": "x.pdf", "total_pages": 1, "pages": [1], "blocks": []}}],
        )
        self._register(
            "vision_repair",
            self._tool_vision_repair,
            {
                "type": "object",
                "required": ["raw_document", "low_confidence_block_ids", "llm", "out_dir"],
                "properties": {
                    "raw_document": {"type": "object"},
                    "low_confidence_block_ids": {"type": "array"},
                    "llm": {"type": "object"},
                    "out_dir": {"type": "string"},
                },
            },
            description="Repair low-confidence OCR blocks via local multimodal LLM.",
            examples=[
                {
                    "raw_document": {"source_pdf": "x.pdf", "total_pages": 1, "pages": [1], "blocks": []},
                    "low_confidence_block_ids": ["b1"],
                    "llm": {"provider": "openai", "base_url": "http://127.0.0.1:5000/v1", "model": "auto"},
                    "out_dir": "artifacts/demo",
                }
            ],
        )
        self._register(
            "terminology_manage",
            self._tool_terminology_manage,
            {
                "type": "object",
                "required": ["structured_document", "out_path"],
                "properties": {"structured_document": {"type": "object"}, "out_path": {"type": "string"}},
            },
            description="Generate terminology memory from structured paper document.",
            examples=[
                {
                    "structured_document": {"source_pdf": "x.pdf", "sections": [], "figures": [], "block_map": {}},
                    "out_path": "artifacts/demo/terminology_memory.json",
                }
            ],
        )
        self._register(
            "paper_translate",
            self._tool_paper_translate,
            {
                "type": "object",
                "required": ["structured_document", "llm"],
                "properties": {
                    "structured_document": {"type": "object"},
                    "llm": {"type": "object"},
                    "terminology_hint": {"type": "string"},
                    "attempts": {"type": "integer"},
                    "llm_block_budget": {"type": "integer"},
                },
            },
            description="Translate structured document blocks to Chinese.",
            examples=[
                {
                    "structured_document": {"source_pdf": "x.pdf", "sections": [], "figures": [], "block_map": {}},
                    "llm": {"provider": "openai", "base_url": "http://127.0.0.1:5000/v1", "model": "auto"},
                    "attempts": 2,
                }
            ],
        )
        self._register(
            "translation_review",
            self._tool_translation_review,
            {
                "type": "object",
                "required": ["structured_document", "translated_document", "terminology"],
                "properties": {
                    "structured_document": {"type": "object"},
                    "translated_document": {"type": "object"},
                    "terminology": {"type": "object"},
                    "llm": {"type": "object"},
                },
            },
            description="Review translated output for omissions and consistency risks.",
            examples=[
                {
                    "structured_document": {"source_pdf": "x.pdf", "sections": [], "figures": [], "block_map": {}},
                    "translated_document": {"source_pdf": "x.pdf", "blocks": []},
                    "terminology": {},
                }
            ],
        )
        self._register(
            "latex_render",
            self._tool_latex_render,
            {
                "type": "object",
                "required": ["structured_document", "translated_document", "out_tex"],
                "properties": {
                    "structured_document": {"type": "object"},
                    "translated_document": {"type": "object"},
                    "out_tex": {"type": "string"},
                },
            },
            description="Render translated structured document into a LaTeX file.",
            examples=[
                {
                    "structured_document": {"source_pdf": "x.pdf", "sections": [], "figures": [], "block_map": {}},
                    "translated_document": {"source_pdf": "x.pdf", "blocks": []},
                    "out_tex": "artifacts/demo/main.tex",
                }
            ],
        )
        self._register(
            "latex_compile",
            self._tool_latex_compile,
            {
                "type": "object",
                "required": ["workdir", "tex_file", "log_file"],
                "properties": {
                    "workdir": {"type": "string"},
                    "tex_file": {"type": "string"},
                    "log_file": {"type": "string"},
                    "compile_script": {"type": "string"},
                },
            },
            description="Compile generated LaTeX and return compile status and summary.",
            examples=[{"workdir": "artifacts/demo", "tex_file": "artifacts/demo/main.tex", "log_file": "artifacts/demo/compile.log"}],
        )
        self._register(
            "run_pipeline",
            self._tool_run_pipeline,
            {
                "type": "object",
                "required": ["pdf_path", "out_dir", "base_url", "model"],
                "properties": {
                    "pdf_path": {"type": "string"},
                    "out_dir": {"type": "string"},
                    "base_url": {"type": "string"},
                    "model": {"type": "string"},
                    "api_key": {"type": "string"},
                    "provider": {"type": "string"},
                    "enable_vision_repair": {"type": "boolean"},
                    "skip_compile": {"type": "boolean"},
                    "emit_intermediate_json": {"type": "boolean"},
                    "compile_script": {"type": "string"},
                    "llm_attempts": {"type": "integer"},
                    "llm_block_budget": {"type": "integer"},
                    "llm_timeout_sec": {"type": "integer"},
                },
            },
            description="Run the full PDF translation pipeline and generate all artifacts.",
            examples=[
                {
                    "pdf_path": "papers_repo/sample.pdf",
                    "out_dir": "artifacts/pipeline_sample",
                    "base_url": "http://127.0.0.1:5000/v1",
                    "model": "auto",
                }
            ],
        )
        self._register(
            "get_artifacts",
            self._tool_get_artifacts,
            {"type": "object", "required": ["out_dir"], "properties": {"out_dir": {"type": "string"}}},
            description="List expected pipeline artifacts under an output directory.",
            examples=[{"out_dir": "artifacts/pipeline_sample"}],
        )
        self._register(
            "preflight_validate",
            self._tool_preflight_validate,
            {
                "type": "object",
                "properties": {
                    "call": {"type": "object"},
                    "calls": {"type": "array"},
                    "missing_info_mode": {"type": "string"},
                },
            },
            description="Validate tool arguments before execution (single call or batch calls).",
            examples=[{"call": {"name": "run_pipeline", "arguments": {"pdf_path": "papers_repo/sample.pdf"}}}],
        )
        self._register(
            "build_pipeline_invocation",
            self._tool_build_pipeline_invocation,
            {
                "type": "object",
                "required": ["pdf_path"],
                "properties": {
                    "pdf_path": {"type": "string"},
                    "endpoint_profile": {"type": "string"},
                    "base_url": {"type": "string"},
                    "out_dir": {"type": "string"},
                    "model": {"type": "string"},
                    "api_key": {"type": "string"},
                    "provider": {"type": "string"},
                    "enable_vision_repair": {"type": "boolean"},
                    "skip_compile": {"type": "boolean"},
                    "emit_intermediate_json": {"type": "boolean"},
                    "compile_script": {"type": "string"},
                    "llm_attempts": {"type": "integer"},
                    "llm_block_budget": {"type": "integer"},
                    "llm_timeout_sec": {"type": "integer"},
                    "missing_info_mode": {"type": "string"},
                },
            },
            description="Build a deterministic run_pipeline call bundle for other agents.",
            examples=[
                {
                    "pdf_path": "papers_repo/sample.pdf",
                    "endpoint_profile": "local",
                    "out_dir": "artifacts/pipeline_sample",
                }
            ],
        )
        self._register(
            "run_local_translate_agent",
            self._tool_run_local_translate_agent,
            {
                "type": "object",
                "required": ["pdf_path"],
                "properties": {
                    "pdf_path": {"type": "string"},
                    "out_dir": {"type": "string"},
                    "base_url": {"type": "string"},
                    "model": {"type": "string"},
                    "api_key": {"type": "string"},
                    "provider": {"type": "string"},
                    "skip_compile": {"type": "boolean"},
                    "disable_vision_repair": {"type": "boolean"},
                    "no_intermediate_json": {"type": "boolean"},
                    "compile_script": {"type": "string"},
                    "llm_attempts": {"type": "integer"},
                    "llm_block_budget": {"type": "integer"},
                    "llm_timeout_sec": {"type": "integer"},
                    "timeout_sec": {"type": "integer"},
                    "python_executable": {"type": "string"},
                    "json_report": {"type": "string"},
                    "local_only": {"type": "boolean"},
                },
            },
            description="Run the stable local runner as a one-shot agent entrypoint (MCP callable).",
            examples=[
                {
                    "pdf_path": "papers_repo/sample.pdf",
                    "out_dir": "artifacts/agent_sample",
                    "base_url": "http://127.0.0.1:5000/v1",
                    "model": "auto",
                    "skip_compile": True,
                }
            ],
        )

    @staticmethod
    def _err(code: str, message: str, details: Any = None) -> Dict[str, Any]:
        return {"ok": False, "error_code": code, "message": message, "details": details}

    @staticmethod
    def _mk_llm(cfg: Dict[str, Any]) -> LocalLLMClient:
        return LocalLLMClient(
            LLMConfig(
                provider=str(cfg.get("provider", "openai")),
                base_url=str(cfg.get("base_url", "")),
                model=str(cfg.get("model", "auto")),
                api_key=str(cfg.get("api_key", "")),
                timeout_sec=int(cfg.get("timeout_sec", 180) or 180),
            )
        )

    def _prepare_arguments(self, name: str, schema: Dict[str, Any], raw_args: Dict[str, Any]) -> Dict[str, Any]:
        tool_defaults = self._tool_defaults(name)
        env_defaults = self._tool_env_defaults(name)
        user_args = dict(raw_args or {})
        missing_info_mode = self._resolve_missing_info_mode(name=name, args=user_args)

        merged = self._deep_merge(tool_defaults, env_defaults)
        merged = self._deep_merge(merged, user_args)
        normalized_arguments = {k: v for k, v in merged.items() if k not in self.CONTROL_FIELDS}

        warnings = self._collect_unknown_warnings(schema, normalized_arguments)
        missing_fields = self._collect_missing_fields(schema, normalized_arguments)
        invalid_fields = self._collect_invalid_fields(schema, normalized_arguments)

        need_more_info = self._build_need_more_info(
            tool_name=name,
            missing_fields=missing_fields,
            invalid_fields=invalid_fields,
            normalized_arguments=normalized_arguments,
            warnings=warnings,
        )
        return {
            "ready": not missing_fields and not invalid_fields,
            "missing_info_mode": missing_info_mode,
            "normalized_arguments": normalized_arguments,
            "warnings": warnings,
            "need_more_info": need_more_info,
        }

    def _format_missing_info_response(
        self,
        mode: str,
        tool_name: str,
        need_more_info: Dict[str, Any],
        warnings: List[str],
    ) -> Dict[str, Any]:
        selected = self._normalize_missing_info_mode(mode)
        if selected == "hard":
            return {
                "ok": False,
                "error_code": "MISSING_INPUT",
                "message": f"Missing or invalid input for tool: {tool_name}",
                "details": {
                    "status": "need_more_info",
                    "need_more_info": need_more_info,
                    "warnings": warnings,
                },
                "need_more_info": need_more_info,
                "warnings": warnings,
            }
        return {
            "ok": True,
            "status": "need_more_info",
            "need_more_info": need_more_info,
            "warnings": warnings,
        }

    def _build_need_more_info(
        self,
        tool_name: str,
        missing_fields: List[str],
        invalid_fields: List[Dict[str, str]],
        normalized_arguments: Dict[str, Any],
        warnings: List[str],
    ) -> Dict[str, Any]:
        questions: List[Dict[str, str]] = []
        for field in missing_fields:
            questions.append(
                {
                    "field": field,
                    "question_zh": f"请提供 `{field}`（工具 `{tool_name}` 的必填参数）。",
                    "question_en": f"Please provide `{field}` (required by `{tool_name}`).",
                }
            )
        for item in invalid_fields:
            field = str(item.get("field", ""))
            expected = str(item.get("expected", ""))
            questions.append(
                {
                    "field": field,
                    "question_zh": f"请修正 `{field}` 的类型，应为 `{expected}`。",
                    "question_en": f"Please fix `{field}` type. Expected `{expected}`.",
                }
            )
        return {
            "tool": tool_name,
            "ready": not missing_fields and not invalid_fields,
            "missing_fields": missing_fields,
            "invalid_fields": invalid_fields,
            "questions": questions,
            "normalized_arguments": normalized_arguments,
            "suggested_defaults": self._tool_defaults(tool_name),
            "warnings": warnings,
        }

    def _collect_missing_fields(self, schema: Dict[str, Any], args: Dict[str, Any]) -> List[str]:
        required = schema.get("required", [])
        if not isinstance(required, list):
            return []
        out: List[str] = []
        for field in required:
            if not isinstance(field, str):
                continue
            if field not in args or self._is_empty_value(args.get(field)):
                out.append(field)
        return out

    def _collect_invalid_fields(self, schema: Dict[str, Any], args: Dict[str, Any]) -> List[Dict[str, str]]:
        props = schema.get("properties", {})
        if not isinstance(props, dict):
            return []
        out: List[Dict[str, str]] = []
        for key, value in args.items():
            if key not in props:
                continue
            prop = props[key]
            if not isinstance(prop, dict):
                continue
            expected = prop.get("type")
            if not isinstance(expected, str):
                continue
            if not self._is_valid_type(value, expected):
                out.append({"field": str(key), "expected": expected, "actual": type(value).__name__})
        return out

    def _collect_unknown_warnings(self, schema: Dict[str, Any], args: Dict[str, Any]) -> List[str]:
        props = schema.get("properties", {})
        if not isinstance(props, dict):
            return []
        unknown = [key for key in args.keys() if key not in props]
        return [f"Unknown argument `{key}` will be ignored by schema-level validation." for key in sorted(unknown)]

    def _resolve_missing_info_mode(self, name: str, args: Dict[str, Any]) -> str:
        from_args = args.get("missing_info_mode", None)
        if from_args is not None:
            return self._normalize_missing_info_mode(from_args)

        from_env_tool = self._read_env_value([name, "missing_info_mode"])
        if from_env_tool is not None:
            return self._normalize_missing_info_mode(from_env_tool)

        from_env_global = self._read_env_value(["global", "missing_info_mode"])
        if from_env_global is not None:
            return self._normalize_missing_info_mode(from_env_global)

        cfg_global = self._config_data.get("global", {})
        if isinstance(cfg_global, dict):
            return self._normalize_missing_info_mode(cfg_global.get("missing_info_mode"))
        return self.DEFAULT_MISSING_INFO_MODE

    def _normalize_missing_info_mode(self, mode: Any) -> str:
        candidate = str(mode or self.DEFAULT_MISSING_INFO_MODE).strip().lower()
        if candidate in self.MISSING_INFO_MODES:
            return candidate
        return self.DEFAULT_MISSING_INFO_MODE

    @staticmethod
    def _is_empty_value(value: Any) -> bool:
        if value is None:
            return True
        if isinstance(value, str):
            return not value.strip()
        if isinstance(value, (list, tuple, dict, set)):
            return len(value) == 0
        return False

    @staticmethod
    def _is_valid_type(value: Any, expected: str) -> bool:
        if expected == "string":
            return isinstance(value, str)
        if expected == "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        if expected == "number":
            return (isinstance(value, int) and not isinstance(value, bool)) or isinstance(value, float)
        if expected == "boolean":
            return isinstance(value, bool)
        if expected == "array":
            return isinstance(value, list)
        if expected == "object":
            return isinstance(value, dict)
        return True

    def _tool_defaults(self, tool_name: str) -> Dict[str, Any]:
        tools = self._config_data.get("tools", {})
        if not isinstance(tools, dict):
            return {}
        values = tools.get(tool_name, {})
        if not isinstance(values, dict):
            return {}
        return copy.deepcopy(values)

    def _tool_env_defaults(self, tool_name: str) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        prefix = f"{self.ENV_PREFIX}{tool_name.upper()}__"
        for key, raw in os.environ.items():
            if not key.startswith(prefix):
                continue
            suffix = key[len(prefix) :].strip("_")
            if not suffix:
                continue
            path = [seg.lower() for seg in suffix.split("__") if seg]
            if not path:
                continue
            self._set_nested_value(out, path, self._coerce_env_value(raw))
        return out

    def _read_env_value(self, path: List[str]) -> Any:
        key = self.ENV_PREFIX + "__".join(seg.upper() for seg in path)
        if key not in os.environ:
            return None
        return os.environ.get(key)

    @staticmethod
    def _set_nested_value(target: Dict[str, Any], path: List[str], value: Any) -> None:
        current = target
        for idx, key in enumerate(path):
            if idx == len(path) - 1:
                current[key] = value
            else:
                nxt = current.get(key)
                if not isinstance(nxt, dict):
                    nxt = {}
                    current[key] = nxt
                current = nxt

    @staticmethod
    def _coerce_env_value(raw: str) -> Any:
        text = (raw or "").strip()
        if text == "":
            return ""
        if text.lower() in {"true", "false"}:
            return text.lower() == "true"
        if re.fullmatch(r"[-+]?\d+", text):
            try:
                return int(text)
            except ValueError:
                pass
        if re.fullmatch(r"[-+]?\d+\.\d+", text):
            try:
                return float(text)
            except ValueError:
                pass
        if (text.startswith("{") and text.endswith("}")) or (text.startswith("[") and text.endswith("]")):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text
        return text

    @staticmethod
    def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
        result = copy.deepcopy(base or {})
        for key, value in (override or {}).items():
            if isinstance(result.get(key), dict) and isinstance(value, dict):
                result[key] = MCPToolRegistry._deep_merge(result[key], value)
            else:
                result[key] = copy.deepcopy(value)
        return result

    def _build_parameter_contract(self, tool_name: str, schema: Dict[str, Any]) -> Dict[str, Any]:
        required = schema.get("required", [])
        required_fields = [x for x in required if isinstance(x, str)] if isinstance(required, list) else []
        properties = schema.get("properties", {})
        fields: Dict[str, Dict[str, Any]] = {}
        if isinstance(properties, dict):
            for key, val in properties.items():
                field_type = "any"
                if isinstance(val, dict) and isinstance(val.get("type"), str):
                    field_type = str(val.get("type"))
                fields[str(key)] = {"type": field_type, "required": key in required_fields}
        optional_fields = [x for x in fields.keys() if x not in required_fields]
        return {
            "required": required_fields,
            "optional": optional_fields,
            "fields": fields,
            "defaults_priority": ["call_arguments", "environment_variables", "yaml_defaults"],
            "yaml_defaults_path": f"config/agent.defaults.yaml -> tools.{tool_name}",
            "env_pattern": f"{self.ENV_PREFIX}{tool_name.upper()}__<PARAM>(__<SUB_PARAM>...)",
            "controls": {"missing_info_mode": "soft|hard"},
        }

    def _missing_info_protocol_template(self) -> Dict[str, Any]:
        return {
            "default_mode": self.DEFAULT_MISSING_INFO_MODE,
            "modes": {
                "soft": {"shape": {"ok": True, "status": "need_more_info", "need_more_info": "{...}"}},
                "hard": {"shape": {"ok": False, "error_code": "MISSING_INPUT", "need_more_info": "{...}"}},
            },
        }

    @staticmethod
    def _load_yaml_defaults(path: Path) -> Dict[str, Any]:
        if not path.exists() or yaml is None:
            return {}
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(raw, dict):
            return {}
        return raw

    def _tool_pdf_native_extract(self, args: Dict[str, Any]) -> Dict[str, Any]:
        pdf = Path(str(args.get("pdf_path", ""))).resolve()
        raw = PDFNativeExtractSkill().run(pdf)
        return {"ok": True, "result": raw.to_dict()}

    def _tool_layout_reconstruct(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = raw_document_from_dict(dict(args.get("raw_document", {}) or {}))
        out = LayoutReconstructSkill().run(raw)
        return {"ok": True, "result": out.to_dict()}

    def _tool_confidence_score(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = raw_document_from_dict(dict(args.get("raw_document", {}) or {}))
        skill = ConfidenceScoreSkill(low_threshold=float(args.get("low_threshold", 0.65) or 0.65))
        out = skill.run(raw)
        return {"ok": True, "result": out, "raw_document": raw.to_dict()}

    def _tool_vision_repair(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = raw_document_from_dict(dict(args.get("raw_document", {}) or {}))
        ids = [str(x) for x in (args.get("low_confidence_block_ids", []) or [])]
        llm = self._mk_llm(dict(args.get("llm", {}) or {}))
        out_dir = Path(str(args.get("out_dir", ""))).resolve()
        report = VisionRepairSkill(enabled=True).run(raw, ids, llm, out_dir)
        return {"ok": True, "result": report, "raw_document": raw.to_dict()}

    def _tool_terminology_manage(self, args: Dict[str, Any]) -> Dict[str, Any]:
        structured = structured_document_from_dict(dict(args.get("structured_document", {}) or {}))
        out_path = Path(str(args.get("out_path", ""))).resolve()
        terms = TerminologyManageSkill().run(structured, out_path)
        return {"ok": True, "result": terms}

    def _tool_paper_translate(self, args: Dict[str, Any]) -> Dict[str, Any]:
        structured = structured_document_from_dict(dict(args.get("structured_document", {}) or {}))
        llm = self._mk_llm(dict(args.get("llm", {}) or {}))
        terminology_hint = str(args.get("terminology_hint", "") or "")
        attempts = int(args.get("attempts", 2) or 2)
        llm_block_budget = int(args.get("llm_block_budget", 40) or 40)
        translated = PaperTranslateSkill().run(
            structured,
            llm,
            terminology_hint=terminology_hint,
            attempts=attempts,
            llm_block_budget=llm_block_budget,
        )
        return {"ok": True, "result": translated.to_dict()}

    def _tool_translation_review(self, args: Dict[str, Any]) -> Dict[str, Any]:
        structured = structured_document_from_dict(dict(args.get("structured_document", {}) or {}))
        translated = translated_document_from_dict(dict(args.get("translated_document", {}) or {}))
        terminology = dict(args.get("terminology", {}) or {})
        llm_cfg = dict(args.get("llm", {}) or {})
        llm = self._mk_llm(llm_cfg) if llm_cfg else None
        out = TranslationReviewSkill().run(structured, translated, terminology, llm=llm)
        return {"ok": True, "result": out.to_dict()}

    def _tool_latex_render(self, args: Dict[str, Any]) -> Dict[str, Any]:
        structured = structured_document_from_dict(dict(args.get("structured_document", {}) or {}))
        translated = translated_document_from_dict(dict(args.get("translated_document", {}) or {}))
        out_tex = Path(str(args.get("out_tex", ""))).resolve()
        out_tex.parent.mkdir(parents=True, exist_ok=True)
        render_doc = LatexRenderSkill().run(structured, translated, out_tex)
        return {"ok": True, "result": render_doc.to_dict(), "out_tex": str(out_tex)}

    def _tool_latex_compile(self, args: Dict[str, Any]) -> Dict[str, Any]:
        workdir = Path(str(args.get("workdir", ""))).resolve()
        tex_file = Path(str(args.get("tex_file", ""))).resolve()
        log_file = Path(str(args.get("log_file", ""))).resolve()
        script = str(args.get("compile_script", "") or "").strip()
        compile_script = Path(script).resolve() if script else None
        ok, summary = LatexCompileSkill(compile_script=compile_script).run(workdir, tex_file, log_file)
        return {"ok": True, "result": {"compile_ok": ok, "compile_summary": summary[:1200], "log_file": str(log_file)}}

    def _tool_run_pipeline(self, args: Dict[str, Any]) -> Dict[str, Any]:
        opt = PipelineOptions(
            pdf_path=Path(str(args.get("pdf_path", ""))).resolve(),
            out_dir=Path(str(args.get("out_dir", ""))).resolve(),
            base_url=str(args.get("base_url", "")),
            model=str(args.get("model", "auto")),
            api_key=str(args.get("api_key", "")),
            provider=str(args.get("provider", "openai")),
            enable_vision_repair=bool(args.get("enable_vision_repair", True)),
            skip_compile=bool(args.get("skip_compile", False)),
            emit_intermediate_json=bool(args.get("emit_intermediate_json", True)),
            compile_script=Path(str(args.get("compile_script", ""))).resolve()
            if str(args.get("compile_script", "")).strip()
            else None,
            llm_attempts=int(args.get("llm_attempts", 2) or 2),
            llm_block_budget=int(args.get("llm_block_budget", 40) or 40),
            llm_timeout_sec=int(args.get("llm_timeout_sec", 30) or 30),
        )
        result = PaperPipelineOrchestrator(opt).run()
        return {"ok": True, "result": result}

    def _tool_get_artifacts(self, args: Dict[str, Any]) -> Dict[str, Any]:
        out_dir = Path(str(args.get("out_dir", ""))).resolve()
        if not out_dir.exists():
            return self._err("NOT_FOUND", f"Output directory not found: {out_dir}")
        files = []
        for name in [
            "document_raw.json",
            "document_structured.json",
            "document_repaired.json",
            "document_translated.json",
            "review_report.json",
            "main.tex",
            "compile.log",
            "translated_cn.pdf",
            "pipeline_result.json",
        ]:
            p = out_dir / name
            files.append(
                {
                    "name": name,
                    "path": str(p),
                    "exists": p.exists(),
                    "size": p.stat().st_size if p.exists() else 0,
                }
            )
        return {"ok": True, "result": {"out_dir": str(out_dir), "files": files}}

    def _tool_preflight_validate(self, args: Dict[str, Any]) -> Dict[str, Any]:
        call = args.get("call", None)
        calls = args.get("calls", None)
        mode_override = self._normalize_missing_info_mode(args.get("missing_info_mode", None))

        if call is not None and not isinstance(call, dict):
            return self._err("INVALID_ARGUMENT", "`call` must be an object when provided.")
        if calls is not None and not isinstance(calls, list):
            return self._err("INVALID_ARGUMENT", "`calls` must be an array when provided.")
        if call is None and calls is None:
            return self._err("INVALID_ARGUMENT", "Either `call` or `calls` is required.")

        if call is not None:
            return {"ok": True, "result": self._preflight_one(call, mode_override)}

        checks = [self._preflight_one(item, mode_override) for item in (calls or [])]
        return {"ok": True, "result": {"ready": all(bool(x.get("ready", False)) for x in checks), "checks": checks}}

    def _tool_build_pipeline_invocation(self, args: Dict[str, Any]) -> Dict[str, Any]:
        pdf_path = str(args.get("pdf_path", "") or "").strip()
        if not pdf_path:
            return self._err("INVALID_ARGUMENT", "`pdf_path` is required.")

        endpoint_profile = self._normalize_endpoint_profile(str(args.get("endpoint_profile", "local") or "local"))
        selected_base = str(args.get("base_url", "") or "").strip() or self.ENDPOINT_PROFILES.get(endpoint_profile, "")
        selected_out_dir = str(args.get("out_dir", "") or "").strip() or self._derive_default_out_dir(pdf_path)

        call_args: Dict[str, Any] = {
            "pdf_path": pdf_path,
            "base_url": selected_base,
            "out_dir": selected_out_dir,
        }
        for key in [
            "model",
            "api_key",
            "provider",
            "enable_vision_repair",
            "skip_compile",
            "emit_intermediate_json",
            "compile_script",
            "llm_attempts",
            "llm_block_budget",
            "llm_timeout_sec",
            "missing_info_mode",
        ]:
            if key in args:
                call_args[key] = args.get(key)

        run_schema = self.tools["run_pipeline"].input_schema
        prep = self._prepare_arguments(name="run_pipeline", schema=run_schema, raw_args=call_args)
        resolved = dict(prep.get("normalized_arguments", {}) or {})
        need_more_info = dict(prep.get("need_more_info", {}) or {})
        ready = bool(prep.get("ready", False))

        preflight_request = {
            "name": "preflight_validate",
            "arguments": {
                "call": {
                    "name": "run_pipeline",
                    "arguments": resolved,
                }
            },
        }
        execute_request = {"name": "run_pipeline", "arguments": resolved}
        artifact_request = {
            "name": "get_artifacts",
            "arguments": {"out_dir": str(resolved.get("out_dir", selected_out_dir))},
        }
        console_steps = [
            {"step": 1, "name": "build_config", "status": "ok", "detail": "Resolved defaults + overrides."},
            {
                "step": 2,
                "name": "preflight",
                "status": "ok" if ready else "need_more_info",
                "detail": "Run preflight_validate before run_pipeline.",
            },
            {
                "step": 3,
                "name": "execute",
                "status": "ready" if ready else "blocked",
                "detail": "Call run_pipeline when preflight passes.",
            },
            {
                "step": 4,
                "name": "collect_artifacts",
                "status": "ready" if ready else "pending",
                "detail": "Call get_artifacts after pipeline execution.",
            },
        ]
        return {
            "ok": True,
            "result": {
                "ready": ready,
                "endpoint_profile": endpoint_profile,
                "resolved_run_pipeline_arguments": resolved,
                "missing_fields": need_more_info.get("missing_fields", []),
                "questions": need_more_info.get("questions", []),
                "warnings": list(prep.get("warnings", []) or []),
                "workflow": [preflight_request, execute_request, artifact_request],
                "preflight_request": preflight_request,
                "execute_request": execute_request,
                "artifact_request": artifact_request,
                "http_examples": {
                    "preflight_tools_call": {
                        "method": "POST",
                        "path": "/tools/call",
                        "body": preflight_request,
                    },
                    "run_pipeline_tools_call": {
                        "method": "POST",
                        "path": "/tools/call",
                        "body": execute_request,
                    },
                },
                "jsonrpc_examples": {
                    "preflight": {
                        "method": "tools/call",
                        "params": preflight_request,
                    },
                    "execute": {
                        "method": "tools/call",
                        "params": execute_request,
                    },
                },
                "console_output": {
                    "title": "Pipeline Invocation Bundle",
                    "summary": "Deterministic call config for agent-to-agent invocation.",
                    "steps": console_steps,
                },
            },
        }

    def _tool_run_local_translate_agent(self, args: Dict[str, Any]) -> Dict[str, Any]:
        pdf_path_raw = str(args.get("pdf_path", "") or "").strip()
        if not pdf_path_raw:
            return self._err("INVALID_ARGUMENT", "`pdf_path` is required.")
        pdf_path = Path(pdf_path_raw).expanduser().resolve()
        if not pdf_path.exists():
            return self._err("NOT_FOUND", f"Input PDF not found: {pdf_path}")

        out_dir_raw = str(args.get("out_dir", "") or "").strip() or self._derive_default_out_dir(str(pdf_path))
        out_dir = Path(out_dir_raw).expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)

        base_url = str(args.get("base_url", "") or "").strip()
        local_only = bool(args.get("local_only", True))
        if local_only and not self._is_local_base_url(base_url):
            return self._err(
                "LOCAL_BASE_URL_REQUIRED",
                f"`base_url` must be local when `local_only=true`, got: {base_url}",
                details={"base_url": base_url, "local_only": local_only},
            )

        python_executable = str(args.get("python_executable", "") or "").strip() or sys.executable
        timeout_sec = max(1, int(args.get("timeout_sec", 7200) or 7200))
        model = str(args.get("model", "auto") or "auto")
        provider = str(args.get("provider", "openai") or "openai")
        api_key = str(args.get("api_key", "") or "")
        json_report = str(args.get("json_report", "") or "").strip() or str((out_dir / "run_report.json").resolve())

        cmd = [
            python_executable,
            "-m",
            "app.debug_tools.local_translate_runner",
            str(pdf_path),
            "--out-dir",
            str(out_dir),
            "--base-url",
            base_url,
            "--model",
            model,
            "--provider",
            provider,
            "--llm-attempts",
            str(int(args.get("llm_attempts", 1) or 1)),
            "--llm-block-budget",
            str(int(args.get("llm_block_budget", 12) or 12)),
            "--llm-timeout-sec",
            str(int(args.get("llm_timeout_sec", 30) or 30)),
            "--json-report",
            json_report,
        ]
        if api_key:
            cmd.extend(["--api-key", api_key])
        if bool(args.get("skip_compile", False)):
            cmd.append("--skip-compile")
        if bool(args.get("disable_vision_repair", False)):
            cmd.append("--disable-vision-repair")
        if bool(args.get("no_intermediate_json", False)):
            cmd.append("--no-intermediate-json")
        compile_script = str(args.get("compile_script", "") or "").strip()
        if compile_script:
            cmd.extend(["--compile-script", compile_script])

        workspace = Path(__file__).resolve().parents[2]
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(workspace),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
        except subprocess.TimeoutExpired as exc:
            return self._err(
                "AGENT_EXECUTION_TIMEOUT",
                f"Local translate agent timed out after {timeout_sec}s",
                details={
                    "timeout_sec": timeout_sec,
                    "command": cmd,
                    "stdout_tail": self._tail_text(exc.stdout or ""),
                    "stderr_tail": self._tail_text(exc.stderr or ""),
                    "out_dir": str(out_dir),
                },
            )

        payload = {
            "status": "completed" if proc.returncode == 0 else "failed",
            "return_code": proc.returncode,
            "cwd": str(workspace),
            "command": cmd,
            "out_dir": str(out_dir),
            "json_report": json_report,
            "llm": {
                "base_url": base_url,
                "model": model,
                "provider": provider,
                "local_only": local_only,
            },
            "stdout_tail": self._tail_text(proc.stdout),
            "stderr_tail": self._tail_text(proc.stderr),
        }
        if proc.returncode != 0:
            return self._err("AGENT_EXECUTION_FAILED", "Local translate agent exited with non-zero status.", details=payload)
        return {"ok": True, "result": payload}

    @staticmethod
    def _tail_text(text: str, max_chars: int = 4000) -> str:
        if not text:
            return ""
        trimmed = text[-max_chars:]
        return trimmed.strip()

    def _is_local_base_url(self, base_url: str) -> bool:
        normalized = str(base_url or "").strip()
        if not normalized:
            return False
        parsed = urlparse(normalized)
        host = (parsed.hostname or "").lower().strip()
        if not host:
            return False
        return LocalLLMClient._is_local_host(host)

    def _preflight_one(self, item: Dict[str, Any], mode_override: str) -> Dict[str, Any]:
        name = str(item.get("name", "") or "").strip()
        if name not in self.tools:
            return {
                "tool": name,
                "ready": False,
                "normalized_arguments": {},
                "missing_fields": [],
                "invalid_fields": [],
                "questions": [],
                "warnings": [f"Unknown tool: {name}"],
            }
        arguments = item.get("arguments", {})
        if not isinstance(arguments, dict):
            arguments = {}
        arguments = dict(arguments)
        if "missing_info_mode" not in arguments:
            arguments["missing_info_mode"] = mode_override
        spec = self.tools[name]
        prep = self._prepare_arguments(name=name, schema=spec.input_schema, raw_args=arguments)
        need_more_info = prep["need_more_info"]
        return {
            "tool": name,
            "ready": prep["ready"],
            "normalized_arguments": prep["normalized_arguments"],
            "missing_fields": need_more_info.get("missing_fields", []),
            "invalid_fields": need_more_info.get("invalid_fields", []),
            "questions": need_more_info.get("questions", []),
            "warnings": prep.get("warnings", []),
        }

    def _normalize_endpoint_profile(self, profile: str) -> str:
        candidate = (profile or "local").strip().lower()
        return candidate if candidate in self.ENDPOINT_PROFILES else "local"

    def _derive_default_out_dir(self, pdf_path: str) -> str:
        stem = Path(pdf_path).stem.strip() or "paper"
        safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", stem).strip("_").lower()
        safe = safe or "paper"
        return str(Path("artifacts") / f"pipeline_{safe}")


def parse_json_safely(raw: str) -> Dict[str, Any]:
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    return {}
