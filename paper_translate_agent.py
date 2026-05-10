#!/usr/bin/env python3
"""
Paper PDF -> Chinese LaTeX translation agent.

Features:
- PDF input, LaTeX output (append-only)
- resumable progress tracking via progress.json
- terminology tracking via terminology.md
- translation run logging via translation_log.md
- local compile validation after each batch
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from pypdf import PdfReader
from app.utils.llm_client import sanitize_response_text


DEFAULT_TERMS: Dict[str, str] = {
    "delegation": "委派",
    "delegator": "委派方",
    "delegatee": "受托方",
    "principal": "委托方",
    "accountability": "问责",
    "authority": "权限",
    "responsibility": "责任",
    "trust": "信任",
    "agent": "智能体",
    "agentic": "智能体式",
    "delegation network": "委派网络",
}


TEX_TEMPLATE = r"""\documentclass[10pt]{article}
\usepackage[UTF8]{ctex}
\usepackage[a4paper,margin=0.78in]{geometry}
\usepackage{amsmath,amssymb,amsthm}
\usepackage{graphicx}
\usepackage{booktabs}
\usepackage{longtable}
\usepackage{hyperref}
\usepackage{enumitem}
\usepackage{multirow}
\setlength{\columnsep}{18pt}

\title{论文中文译稿（持续更新）}
\author{}
\date{\today}

\begin{document}
\maketitle

\section*{译稿说明}
本文档由论文翻译智能体持续追加维护。每次运行后会进行本地编译验证，并同步更新进度和术语记录。

\end{document}
"""


PROGRESS_TEMPLATE = {
    "source_file": "",
    "total_pages": 0,
    "last_completed_page": 0,
    "last_completed_section": "",
    "last_completed_heading": "",
    "last_translated_snippet_en": "",
    "last_translated_snippet_zh": "",
    "output_tex_file": "main.tex",
    "terminology_file": "terminology.md",
    "notes": "",
    "updated_at": "",
}

QUEUE_TEMPLATE = {
    "version": 1,
    "repo_dir": "",
    "output_dir": "",
    "updated_at": "",
    "items": [],
}

QUEUE_STATUS_ORDER = {
    "in_progress": 0,
    "pending": 1,
    "failed": 2,
    "completed": 3,
    "missing": 4,
}

DEFAULT_LOCAL_OPENAI_BASE = os.getenv(
    "OPENAI_BASE_URL",
    "http://127.0.0.1:5000/v1",
)


def iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="microseconds")


def log_time() -> str:
    dt = datetime.now().astimezone()
    offset = dt.strftime("%z")
    offset = f"{offset[:3]}:{offset[3:]}" if offset else "+00:00"
    return dt.strftime("%Y-%m-%d %H:%M:%S ") + offset


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def tail_snippet(text: str, limit: int = 220) -> str:
    clean = re.sub(r"\s+", " ", text).strip()
    if len(clean) <= limit:
        return clean
    return clean[-limit:]


def _normalize_openai_base_url(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/models"):
        base = base[: -len("/models")]
    if not base.endswith("/v1"):
        base = base + "/v1"
    return base


def _http_json_request(
    url: str,
    method: str,
    payload: Optional[Dict[str, object]] = None,
    api_key: str = "",
    timeout: int = 300,
) -> Dict[str, object]:
    headers = {"Content-Type": "application/json"}
    token = (api_key or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url=url,
        method=method.upper(),
        data=data,
        headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="ignore") if hasattr(exc, "read") else ""
        raise RuntimeError(f"HTTP {exc.code} calling {url}: {tail_snippet(err_body, 500)}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Request failed for {url}: {exc}") from exc
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON from {url}: {tail_snippet(raw, 300)}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError(f"Unexpected response shape from {url}")
    return parsed


def _pick_model_from_models_response(data: Dict[str, object]) -> str:
    items = data.get("data", [])
    if not isinstance(items, list):
        return ""
    for it in items:
        if isinstance(it, dict):
            model_id = str(it.get("id", "")).strip()
            if model_id:
                return model_id
    return ""


def _resolve_model_name(model: str, base_url: str, api_key: str) -> str:
    chosen = (model or "").strip()
    if chosen and chosen.lower() != "auto":
        return chosen
    if not base_url:
        return chosen or "gpt-4.1"
    data = _http_json_request(
        url=f"{base_url}/models",
        method="GET",
        payload=None,
        api_key=api_key,
        timeout=90,
    )
    auto = _pick_model_from_models_response(data)
    if auto:
        return auto
    return chosen or "gpt-4.1"


@dataclass
class AgentConfig:
    workdir: Path
    pdf: Path
    tex_file: Path
    progress_file: Path
    terminology_file: Path
    log_file: Path
    compile_script: Path
    mode: str
    translator: str
    model: str
    api_key: str
    base_url: str
    max_pages: int
    min_words: int
    max_words: int
    audit_enabled: bool
    audit_max_overfull_pt: float
    audit_allow_placeholders: bool
    audit_skip_asset_check: bool
    max_repair_attempts: int
    auto_image_insert: bool
    image_min_bytes: int
    max_auto_images_per_batch: int


class RepositoryQueueManager:
    def __init__(
        self,
        repo_dir: Path,
        output_dir: Path,
        queue_file: Path,
        exclude_dirs: Optional[List[Path]] = None,
    ) -> None:
        self.repo_dir = repo_dir
        self.output_dir = output_dir
        self.queue_file = queue_file
        roots: List[Path] = [output_dir]
        for d in exclude_dirs or []:
            roots.append(d)
        # Normalize and deduplicate excluded scan roots.
        uniq = {str(p.resolve()): p.resolve() for p in roots}
        self.excluded_roots = list(uniq.values())

    def _new_state(self) -> Dict[str, object]:
        payload = dict(QUEUE_TEMPLATE)
        payload["repo_dir"] = str(self.repo_dir)
        payload["output_dir"] = str(self.output_dir)
        payload["updated_at"] = iso_now()
        payload["items"] = []
        return payload

    def load(self) -> Dict[str, object]:
        if not self.queue_file.exists():
            return self._new_state()
        raw = self.queue_file.read_text(encoding="utf-8")
        try:
            state = json.loads(raw)
        except json.JSONDecodeError:
            return self._new_state()
        if not isinstance(state, dict):
            return self._new_state()
        if not isinstance(state.get("items"), list):
            state["items"] = []
        state.setdefault("version", 1)
        state.setdefault("repo_dir", str(self.repo_dir))
        state.setdefault("output_dir", str(self.output_dir))
        state.setdefault("updated_at", iso_now())
        return state

    def save(self, state: Dict[str, object]) -> None:
        self.queue_file.parent.mkdir(parents=True, exist_ok=True)
        self.queue_file.write_text(
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def _is_under_excluded_roots(self, p: Path) -> bool:
        resolved = p.resolve()
        for root in self.excluded_roots:
            try:
                resolved.relative_to(root)
                return True
            except ValueError:
                continue
        return False

    def _scan_pdfs(self) -> List[Path]:
        pdfs: List[Path] = []
        for p in self.repo_dir.rglob("*"):
            if not p.is_file() or p.suffix.lower() != ".pdf":
                continue
            if self._is_under_excluded_roots(p):
                continue
            pdfs.append(p.resolve())
        pdfs.sort(key=lambda x: x.as_posix().lower())
        return pdfs

    def _workspace_name(self, pdf_path: Path) -> str:
        rel = pdf_path.relative_to(self.repo_dir).with_suffix("").as_posix()
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", rel).strip("._")
        if not safe:
            safe = "paper"
        digest = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:10]
        return f"{safe[-96:]}_{digest}"

    def workspace_for_pdf(self, pdf_path: Path) -> Path:
        return (self.output_dir / self._workspace_name(pdf_path)).resolve()

    def sync(self) -> Dict[str, object]:
        state = self.load()
        existing_items = {}
        for item in state.get("items", []):
            if isinstance(item, dict):
                key = str(item.get("pdf_path", "")).strip()
                if key:
                    existing_items[key] = item

        synced_items: List[Dict[str, object]] = []
        found_paths = set()
        now = iso_now()

        for pdf_path in self._scan_pdfs():
            key = str(pdf_path)
            found_paths.add(key)
            relative_path = pdf_path.relative_to(self.repo_dir).as_posix()
            workspace = str(self.workspace_for_pdf(pdf_path))
            item = dict(existing_items.get(key, {}))
            created = not item

            prev_status = str(item.get("status", "pending"))
            item["pdf_name"] = pdf_path.name
            item["pdf_path"] = key
            item["relative_path"] = relative_path
            item["workspace"] = workspace
            item["batches_completed"] = int(item.get("batches_completed", 0) or 0)
            item.setdefault("started_at", "")
            item.setdefault("completed_at", "")
            item.setdefault("last_error", "")
            if created:
                item["status"] = "pending"
                item["updated_at"] = now
            elif prev_status == "missing":
                item["status"] = "pending"
                item["updated_at"] = now
            else:
                item.setdefault("status", "pending")
                item.setdefault("updated_at", now)
            synced_items.append(item)

        for key, item in existing_items.items():
            if key in found_paths:
                continue
            missing = dict(item)
            if str(missing.get("status")) != "missing":
                missing["status"] = "missing"
                missing["updated_at"] = now
            synced_items.append(missing)

        synced_items.sort(
            key=lambda x: (
                QUEUE_STATUS_ORDER.get(str(x.get("status", "pending")), 99),
                str(x.get("relative_path", x.get("pdf_name", ""))).lower(),
            )
        )
        state["version"] = 1
        state["repo_dir"] = str(self.repo_dir)
        state["output_dir"] = str(self.output_dir)
        state["updated_at"] = now
        state["items"] = synced_items
        self.save(state)
        return state

    def iter_items(self, state: Dict[str, object]) -> List[Dict[str, object]]:
        items = []
        for item in state.get("items", []):
            if isinstance(item, dict):
                items.append(item)
        return items

    def pick_next_item(
        self, state: Dict[str, object], include_failed: bool = False
    ) -> Optional[Dict[str, object]]:
        status_order = ["in_progress", "pending"]
        if include_failed:
            status_order.append("failed")
        items = self.iter_items(state)
        for status in status_order:
            for item in items:
                if str(item.get("status", "")).lower() == status:
                    return item
        return None

    def status_counts(self, state: Dict[str, object]) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for item in self.iter_items(state):
            status = str(item.get("status", "pending")).lower()
            counts[status] = counts.get(status, 0) + 1
        return counts


class PaperTranslateAgent:
    def __init__(self, cfg: AgentConfig) -> None:
        self.cfg = cfg
        self.reader = PdfReader(str(cfg.pdf))
        self.pages_text = [p.extract_text() or "" for p in self.reader.pages]
        self.total_pages = len(self.pages_text)

    def initialize_files(self) -> None:
        self.cfg.workdir.mkdir(parents=True, exist_ok=True)
        if not self.cfg.tex_file.exists():
            self.cfg.tex_file.write_text(TEX_TEMPLATE, encoding="utf-8")
        self._ensure_tex_packages()
        self._harden_tex_layout()

        if not self.cfg.terminology_file.exists():
            lines = ["# Terminology", ""]
            for en, zh in sorted(DEFAULT_TERMS.items()):
                lines.append(f"- {en} -> {zh}")
            lines.append("")
            self.cfg.terminology_file.write_text("\n".join(lines), encoding="utf-8")

        if not self.cfg.log_file.exists():
            self.cfg.log_file.write_text("# Translation Log\n", encoding="utf-8")

        if not self.cfg.progress_file.exists():
            payload = dict(PROGRESS_TEMPLATE)
            payload["source_file"] = self.cfg.pdf.name
            payload["total_pages"] = self.total_pages
            payload["updated_at"] = iso_now()
            self._save_progress(payload)
        else:
            progress = self._load_progress()
            progress["source_file"] = self.cfg.pdf.name
            progress["total_pages"] = self.total_pages
            progress["updated_at"] = iso_now()
            self._save_progress(progress)

    def _ensure_tex_packages(self) -> None:
        tex = self.cfg.tex_file.read_text(encoding="utf-8")
        required = [r"\usepackage{multirow}"]
        missing = [pkg for pkg in required if pkg not in tex]
        if not missing:
            return

        insert_block = "\n".join(missing) + "\n"
        anchor = r"\setlength{\columnsep}{18pt}"
        if anchor in tex:
            tex = tex.replace(anchor, insert_block + anchor, 1)
        else:
            begin_doc = r"\begin{document}"
            idx = tex.find(begin_doc)
            if idx >= 0:
                tex = tex[:idx] + insert_block + "\n" + tex[idx:]
            else:
                tex = tex.rstrip() + "\n" + insert_block
        self.cfg.tex_file.write_text(tex, encoding="utf-8")

    def _harden_tex_layout(self) -> None:
        tex = self.cfg.tex_file.read_text(encoding="utf-8")
        original = tex

        tex = tex.replace(r"\documentclass[10pt,twocolumn]{article}", r"\documentclass[10pt]{article}")
        tex = tex.replace(r"\documentclass[11pt,twocolumn]{article}", r"\documentclass[11pt]{article}")

        required = [
            r"\usepackage{array}",
            r"\usepackage{tabularx}",
            r"\usepackage{makecell}",
            r"\usepackage{microtype}",
            r"\usepackage{caption}",
        ]
        for pkg in required:
            if pkg not in tex:
                anchor = r"\setlength{\columnsep}{18pt}"
                if anchor in tex:
                    tex = tex.replace(anchor, pkg + "\n" + anchor, 1)
                else:
                    begin_doc = r"\begin{document}"
                    idx = tex.find(begin_doc)
                    if idx >= 0:
                        tex = tex[:idx] + pkg + "\n" + tex[idx:]
                    else:
                        tex = tex.rstrip() + "\n" + pkg + "\n"

        tex = self._remove_missing_package(tex, "stfloats")

        if "% AutoLayoutHardening" not in tex:
            block = "\n".join(
                [
                    "% AutoLayoutHardening",
                    r"\setlength{\emergencystretch}{3em}",
                    r"\setlength{\tabcolsep}{4pt}",
                    r"\renewcommand{\arraystretch}{1.1}",
                    r"\sloppy",
                    "",
                ]
            )
            begin_doc = r"\begin{document}"
            idx = tex.find(begin_doc)
            if idx >= 0:
                tex = tex[:idx] + block + tex[idx:]
            else:
                tex = tex.rstrip() + "\n" + block

        tex = re.sub(
            r"\\includegraphics\{([^}]+)\}",
            r"\\includegraphics[width=\\linewidth,keepaspectratio]{\1}",
            tex,
        )

        if tex != original:
            self.cfg.tex_file.write_text(tex, encoding="utf-8")

    def _remove_missing_package(self, tex: str, package_name: str) -> str:
        pattern = re.compile(
            rf"(?m)^\\usepackage(?:\[[^\]]*\])?\{{[^}}]*\b{re.escape(package_name)}\b[^}}]*\}}\s*\n?"
        )
        return pattern.sub("", tex)

    def _load_progress(self) -> Dict[str, object]:
        return json.loads(self.cfg.progress_file.read_text(encoding="utf-8"))

    def _save_progress(self, data: Dict[str, object]) -> None:
        self.cfg.progress_file.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def _existing_terms(self) -> Dict[str, str]:
        terms: Dict[str, str] = {}
        if not self.cfg.terminology_file.exists():
            return terms
        for line in self.cfg.terminology_file.read_text(encoding="utf-8").splitlines():
            m = re.match(r"-\s*(.+?)\s*->\s*(.+?)\s*$", line.strip())
            if m:
                terms[m.group(1).strip().lower()] = m.group(2).strip()
        return terms

    def _append_new_terms(self, source_text: str, translated_latex: str) -> None:
        existing = self._existing_terms()
        # Prefer explicit “中文（English）” style terms in translation.
        found = re.findall(r"([一-龥A-Za-z0-9·\-]{2,30})（([A-Za-z][A-Za-z0-9\-\s]{2,60})）", translated_latex)
        updates: Dict[str, str] = {}
        for zh, en in found:
            key = en.strip().lower()
            if key not in existing and key not in updates:
                updates[key] = zh.strip()

        # Add default domain terms if they appear in source text.
        source_norm = normalize(source_text)
        for en, zh in DEFAULT_TERMS.items():
            if en in source_norm and en not in existing and en not in updates:
                updates[en] = zh

        if not updates:
            return

        lines = self.cfg.terminology_file.read_text(encoding="utf-8").rstrip() + "\n"
        for en in sorted(updates):
            lines += f"- {en} -> {updates[en]}\n"
        self.cfg.terminology_file.write_text(lines, encoding="utf-8")

    def _find_resume_page(self, progress: Dict[str, object]) -> int:
        base = int(progress.get("last_completed_page", 0) or 0) + 1
        base = max(1, min(base, self.total_pages + 1))

        snippet = str(progress.get("last_translated_snippet_en", "") or "").strip()
        if not snippet:
            return base
        target = normalize(snippet[:120])
        if not target:
            return base

        # Fuzzy locate around nearby pages first.
        lo = max(1, base - 2)
        hi = min(self.total_pages, base + 3)
        candidates = list(range(lo, hi + 1)) + list(range(1, self.total_pages + 1))
        seen = set()
        for p in candidates:
            if p in seen:
                continue
            seen.add(p)
            text = normalize(self.pages_text[p - 1])
            if target and target in text:
                return min(p + 1, self.total_pages + 1)
        return base

    def _select_batch(self, start_page: int) -> Tuple[int, int, str]:
        if start_page > self.total_pages:
            return (self.total_pages + 1, self.total_pages, "")

        end_page = start_page
        words = 0
        chunks: List[str] = []
        for p in range(start_page, min(self.total_pages, start_page + self.cfg.max_pages - 1) + 1):
            text = (self.pages_text[p - 1] or "").strip()
            chunks.append(f"[PAGE {p}]\n{text}\n")
            words += len(re.findall(r"[A-Za-z0-9\-]+", text))
            end_page = p
            if words >= self.cfg.max_words:
                break
            if words >= self.cfg.min_words and (p - start_page + 1) >= 1:
                break
        return (start_page, end_page, "\n".join(chunks).strip())

    def _translate_text(self, source_text: str, start_page: int, end_page: int) -> str:
        if self.cfg.translator == "mock":
            return self._mock_translate(source_text, start_page, end_page)
        if self.cfg.translator == "ollama":
            return self._ollama_translate(source_text, start_page, end_page)
        if self.cfg.translator == "codex":
            return self._codex_translate(source_text, start_page, end_page)
        return self._openai_translate(source_text, start_page, end_page)

    def _mock_translate(self, source_text: str, start_page: int, end_page: int) -> str:
        escaped = source_text.replace("\\", r"\textbackslash{}")
        escaped = escaped.replace("%", r"\%").replace("&", r"\&").replace("#", r"\#")
        escaped = escaped.replace("_", r"\_").replace("$", r"\$")
        escaped = escaped.replace("{", r"\{").replace("}", r"\}")
        body = textwrap.dedent(
            f"""
            \\section*{{批次占位翻译（Mock）}}
            当前配置为 mock 翻译器。请设置 OPENAI_API_KEY 并使用 --translator openai 获得真实中文译文。

            \\subsection*{{源文本（第 {start_page}-{end_page} 页）}}
            \\begin{{verbatim}}
            {escaped}
            \\end{{verbatim}}
            """
        ).strip()
        return body + "\n"

    def _openai_translate(self, source_text: str, start_page: int, end_page: int) -> str:
        api_key = (self.cfg.api_key or os.getenv("OPENAI_API_KEY", "")).strip()
        base_url = _normalize_openai_base_url(
            self.cfg.base_url or os.getenv("OPENAI_BASE_URL", "")
        )
        if not base_url:
            raise RuntimeError("OpenAI-compatible base URL is required for --translator openai.")
        model = _resolve_model_name(self.cfg.model, base_url, api_key)

        prompt = textwrap.dedent(
            f"""
            你是论文翻译智能体。请将以下英文学术文本翻译为简体中文 LaTeX 片段。
            要求：
            1) 忠实完整，不省略论证，不总结代替翻译。
            2) 只输出可直接插入 main.tex 的正文片段，不要输出导言区，不要输出```代码围栏。
            3) 标题层级映射：一级\\section{{}}，二级\\subsection{{}}，三级\\subsubsection{{}}。
            4) 公式尽量保留原样；特殊字符要正确转义。
            5) 图表无法完全解析时保留图题/表题并加“【原文图/表插入位置】”。
            6) 首次重要术语可写为“中文（英文）”，后续保持一致。
            7) 严禁编造原文不存在的信息。

            本批次页码：{start_page}-{end_page}
            原文如下：
            {source_text}
            """
        ).strip()

        text = self._openai_chat_complete(
            prompt=prompt,
            model=model,
            api_key=api_key,
            base_url=base_url,
            system_prompt="You are a precise academic translation assistant.",
            temperature=0.2,
            max_tokens=8000,
        )
        if not text:
            raise RuntimeError("OpenAI-compatible response did not contain message text.")
        return text.strip() + "\n"

    def _openai_chat_complete(
        self,
        prompt: str,
        model: str,
        api_key: str,
        base_url: str,
        system_prompt: str = "",
        temperature: float = 0.2,
        max_tokens: int = 4000,
    ) -> str:
        messages: List[Dict[str, str]] = []
        if system_prompt.strip():
            messages.append({"role": "system", "content": system_prompt.strip()})
        messages.append({"role": "user", "content": prompt})
        payload: Dict[str, object] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        data = _http_json_request(
            url=f"{base_url}/chat/completions",
            method="POST",
            payload=payload,
            api_key=api_key,
            timeout=600,
        )
        choices = data.get("choices", [])
        if isinstance(choices, list) and choices:
            first = choices[0] if isinstance(choices[0], dict) else {}
            msg = first.get("message", {}) if isinstance(first, dict) else {}
            if isinstance(msg, dict):
                txt = str(msg.get("content", "") or "").strip()
                if txt:
                    return sanitize_response_text(txt)
            txt2 = str(first.get("text", "") if isinstance(first, dict) else "").strip()
            if txt2:
                return sanitize_response_text(txt2)
        return ""

    def _codex_translate(self, source_text: str, start_page: int, end_page: int) -> str:
        codex_bin = shutil.which("codex")
        if not codex_bin:
            raise RuntimeError("codex CLI not found in PATH.")

        prompt = textwrap.dedent(
            f"""
            你是论文翻译智能体。请将以下英文学术文本翻译为简体中文 LaTeX 片段。
            要求：
            1) 忠实完整，不省略论证，不总结代替翻译。
            2) 只输出可直接插入 main.tex 的正文片段，不要输出导言区，不要输出```代码围栏。
            3) 标题层级映射：一级用\\section{{}}，二级用\\subsection{{}}，三级用\\subsubsection{{}}。
            4) 公式尽量保留原样；特殊字符要正确转义。
            5) 图表无法完全解析时保留图题/表题并加“【原文图/表插入位置】”。
            6) 首次重要术语可写“中文（英文）”，后续保持一致。
            7) 严禁编造原文不存在的信息。
            本批次页码：{start_page}-{end_page}
            原文如下：
            {source_text}
            """
        ).strip()

        out_file = self.cfg.workdir / (
            f".codex_translate_{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{uuid.uuid4().hex[:8]}.txt"
        )
        cmd = [
            codex_bin,
            "exec",
            "--skip-git-repo-check",
            "-o",
            str(out_file),
            "-",
        ]
        proc = subprocess.run(
            cmd,
            cwd=str(self.cfg.workdir),
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )
        if proc.returncode != 0:
            output = (proc.stdout or "") + (proc.stderr or "")
            raise RuntimeError(
                "codex exec failed:\n" + tail_snippet(output, 1200)
            )
        if not out_file.exists():
            raise RuntimeError("codex exec succeeded but output file was not created.")

        text = out_file.read_text(encoding="utf-8", errors="ignore").strip()
        try:
            out_file.unlink()
        except OSError:
            pass
        if not text:
            raise RuntimeError("codex output is empty.")
        return text + "\n"

    def _ollama_translate(self, source_text: str, start_page: int, end_page: int) -> str:
        base_url = (self.cfg.base_url or os.getenv("OLLAMA_BASE_URL", "")).strip()
        if not base_url:
            base_url = "http://127.0.0.1:11434"
        url = base_url.rstrip("/") + "/api/chat"

        prompt = textwrap.dedent(
            f"""
            你是论文翻译智能体。请将以下英文学术文本翻译为简体中文 LaTeX 片段。
            要求：
            1) 忠实完整，不省略论证，不总结代替翻译。
            2) 只输出可直接插入 main.tex 的正文片段，不要输出导言区，不要输出```代码围栏。
            3) 标题层级映射：一级\\section{{}}，二级\\subsection{{}}，三级\\subsubsection{{}}。
            4) 公式尽量保留原样；特殊字符要正确转义。
            5) 图表无法完全解析时保留图题/表题并加“【原文图/表插入位置】”。
            6) 首次重要术语可写为“中文（英文）”，后续保持一致。
            7) 严禁编造原文不存在的信息。

            本批次页码：{start_page}-{end_page}
            原文如下：
            {source_text}
            """
        ).strip()

        payload = {
            "model": self.cfg.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url=url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Ollama request failed: {exc}") from exc

        text = (
            data.get("message", {}).get("content", "")
            if isinstance(data, dict)
            else ""
        )
        text = (text or "").strip()
        if not text:
            raise RuntimeError("Ollama response did not contain message.content.")
        return text + "\n"

    def _insert_before_end_document(self, snippet: str, marker: str) -> None:
        tex = self.cfg.tex_file.read_text(encoding="utf-8")
        end_tag = r"\end{document}"
        idx = tex.rfind(end_tag)
        if idx < 0:
            raise RuntimeError(r"main.tex missing \end{document}")
        block = (
            f"% === {marker} BEGIN ===\n"
            f"{snippet.rstrip()}\n"
            f"% === {marker} END ===\n\n"
        )
        new_tex = tex[:idx] + block + tex[idx:]
        self.cfg.tex_file.write_text(new_tex, encoding="utf-8")

    def _remove_marker_block(self, marker: str) -> None:
        tex = self.cfg.tex_file.read_text(encoding="utf-8")
        pattern = re.compile(
            rf"\n?% === {re.escape(marker)} BEGIN ===.*?% === {re.escape(marker)} END ===\n?",
            flags=re.S,
        )
        new_tex, _ = pattern.subn("\n", tex)
        self.cfg.tex_file.write_text(new_tex, encoding="utf-8")

    def _get_marker_block(self, marker: str) -> str:
        tex = self.cfg.tex_file.read_text(encoding="utf-8")
        m = re.search(
            rf"% === {re.escape(marker)} BEGIN ===\n(.*?)\n% === {re.escape(marker)} END ===",
            tex,
            flags=re.S,
        )
        if not m:
            return ""
        return m.group(1)

    def _replace_marker_block(self, marker: str, snippet: str) -> None:
        tex = self.cfg.tex_file.read_text(encoding="utf-8")
        pattern = re.compile(
            rf"(% === {re.escape(marker)} BEGIN ===\n)(.*?)(\n% === {re.escape(marker)} END ===)",
            flags=re.S,
        )
        new_tex, n = pattern.subn(
            lambda m: f"{m.group(1)}{snippet.rstrip()}{m.group(3)}", tex, count=1
        )
        if n != 1:
            raise RuntimeError(f"Cannot find marker block to replace: {marker}")
        self.cfg.tex_file.write_text(new_tex, encoding="utf-8")

    def _sanitize_translated_latex(self, latex_text: str) -> str:
        cleaned = latex_text.replace("\r\n", "\n")
        # Fix malformed nested math delimiters like \($\dagger$\) -> $\dagger$.
        cleaned = re.sub(r"\\\(\s*\$(.+?)\$\s*\\\)", r"$\1$", cleaned, flags=re.S)
        # Common compile pitfall from LLM output: math-only markers used in text mode.
        # Replace them only when outside math mode to avoid breaking expressions like $^{2\dagger}$.
        cleaned = self._replace_latex_command_outside_math(
            cleaned, r"\dagger", r"$\dagger$"
        )
        cleaned = self._replace_latex_command_outside_math(
            cleaned, r"\ddagger", r"$\ddagger$"
        )
        return cleaned

    def _replace_latex_command_outside_math(
        self, text: str, command: str, replacement: str
    ) -> str:
        out: List[str] = []
        i = 0
        in_math = False
        n = len(text)
        while i < n:
            ch = text[i]
            if ch == "$" and (i == 0 or text[i - 1] != "\\"):
                if i + 1 < n and text[i + 1] == "$":
                    in_math = not in_math
                    out.append("$$")
                    i += 2
                    continue
                in_math = not in_math
                out.append(ch)
                i += 1
                continue
            if not in_math and text.startswith(command, i):
                out.append(replacement)
                i += len(command)
                continue
            out.append(ch)
            i += 1
        return "".join(out)

    def _extract_page_images(self, start_page: int, end_page: int) -> List[Tuple[int, Path]]:
        composite = self._extract_composite_page_figures(start_page, end_page)
        if composite:
            return composite
        assets_dir = self.cfg.workdir / "assets_auto"
        assets_dir.mkdir(parents=True, exist_ok=True)
        out: List[Tuple[int, Path]] = []
        for page_no in range(start_page, end_page + 1):
            if page_no < 1 or page_no > self.total_pages:
                continue
            images = getattr(self.reader.pages[page_no - 1], "images", []) or []
            for idx, img in enumerate(images, 1):
                data = getattr(img, "data", b"") or b""
                if len(data) < self.cfg.image_min_bytes:
                    continue
                raw_name = getattr(img, "name", "") or f"img{idx}.bin"
                safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name)
                if "." not in safe_name:
                    safe_name = safe_name + ".bin"
                filename = f"page{page_no:03d}_img{idx:02d}_{safe_name}"
                path = assets_dir / filename
                if not path.exists():
                    path.write_bytes(data)
                out.append((page_no, path))
        return out

    def _extract_composite_page_figures(
        self, start_page: int, end_page: int
    ) -> List[Tuple[int, Path]]:
        try:
            import fitz  # PyMuPDF
        except Exception:
            return []

        assets_dir = self.cfg.workdir / "assets_auto"
        assets_dir.mkdir(parents=True, exist_ok=True)
        out: List[Tuple[int, Path]] = []

        doc = fitz.open(str(self.cfg.pdf))
        try:
            for page_no in range(start_page, end_page + 1):
                if page_no < 1 or page_no > doc.page_count:
                    continue
                page = doc.load_page(page_no - 1)
                rects = []
                for img in page.get_images(full=True):
                    xref = int(img[0])
                    for r in page.get_image_rects(xref):
                        if r.width * r.height < 900:
                            continue
                        rects.append(r)
                if not rects:
                    continue
                # Cluster nearby image rectangles so one page can produce multiple figure crops.
                clusters: List[List[fitz.Rect]] = []
                pad = 26.0
                for r in rects:
                    assigned = False
                    for c in clusters:
                        if any(
                            not (
                                (x.x1 + pad < r.x0)
                                or (r.x1 + pad < x.x0)
                                or (x.y1 + pad < r.y0)
                                or (r.y1 + pad < x.y0)
                            )
                            for x in c
                        ):
                            c.append(r)
                            assigned = True
                            break
                    if not assigned:
                        clusters.append([r])

                changed = True
                while changed and len(clusters) > 1:
                    changed = False
                    merged: List[List[fitz.Rect]] = []
                    while clusters:
                        base = clusters.pop(0)
                        i = 0
                        while i < len(clusters):
                            other = clusters[i]
                            if any(
                                not (
                                    (a.x1 + pad < b.x0)
                                    or (b.x1 + pad < a.x0)
                                    or (a.y1 + pad < b.y0)
                                    or (b.y1 + pad < a.y0)
                                )
                                for a in base
                                for b in other
                            ):
                                base.extend(other)
                                clusters.pop(i)
                                changed = True
                            else:
                                i += 1
                        merged.append(base)
                    clusters = merged

                unions: List[fitz.Rect] = []
                for c in clusters:
                    u = c[0]
                    for r in c[1:]:
                        u = u | r
                    if u.width < 20 or u.height < 20:
                        continue
                    unions.append(u)

                unions.sort(key=lambda r: (r.y0, r.x0))
                for idx, union in enumerate(unions, 1):
                    margin = 8
                    clip = fitz.Rect(
                        max(page.rect.x0, union.x0 - margin),
                        max(page.rect.y0, union.y0 - margin),
                        min(page.rect.x1, union.x1 + margin),
                        min(page.rect.y1, union.y1 + margin),
                    )
                    if clip.width < 20 or clip.height < 20:
                        continue
                    filename = f"page{page_no:03d}_composite_{idx:02d}.png"
                    path = assets_dir / filename
                    if not path.exists():
                        pix = page.get_pixmap(clip=clip, dpi=220, alpha=False)
                        pix.save(str(path))
                    out.append((page_no, path))
        finally:
            doc.close()

        return out

    def _resolve_fig_placeholders_in_tex(self) -> int:
        tex = self.cfg.tex_file.read_text(encoding="utf-8", errors="ignore")
        placeholders = list(re.finditer(r"\\figplaceholder\{[^}]*\}", tex))
        if not placeholders:
            return 0
        extracted = self._extract_page_images(1, self.total_pages)
        if not extracted:
            return 0
        replaced = 0
        cursor = 0
        out_parts: List[str] = []
        for m in placeholders:
            if replaced >= len(extracted):
                break
            page_no, img_path = extracted[replaced]
            rel = img_path.relative_to(self.cfg.workdir).as_posix()
            repl = "\\centering\n" + f"\\includegraphics[width=\\linewidth,keepaspectratio]{{{rel}}}"
            out_parts.append(tex[cursor : m.start()])
            out_parts.append(repl)
            cursor = m.end()
            replaced += 1
        if replaced == 0:
            return 0
        out_parts.append(tex[cursor:])
        new_tex = "".join(out_parts)
        self.cfg.tex_file.write_text(new_tex, encoding="utf-8")
        return replaced

    def _remove_auto_doc_images_section(self) -> bool:
        tex = self.cfg.tex_file.read_text(encoding="utf-8", errors="ignore")
        pattern = re.compile(
            r"\n% AutoInsertedDocImages BEGIN.*?% AutoInsertedDocImages END\n?",
            flags=re.S,
        )
        new_tex, n = pattern.subn("\n", tex)
        if n > 0:
            self.cfg.tex_file.write_text(new_tex, encoding="utf-8")
            return True
        return False

    def _inject_images_into_figure_envs(self) -> int:
        tex = self.cfg.tex_file.read_text(encoding="utf-8", errors="ignore")
        fig_pattern = re.compile(
            r"\\begin\{figure\*?\}(.*?)\\end\{figure\*?\}",
            flags=re.S,
        )
        blocks = list(fig_pattern.finditer(tex))
        if not blocks:
            return 0

        extracted = self._extract_page_images(1, self.total_pages)
        if not extracted:
            return 0

        out_parts: List[str] = []
        cursor = 0
        used = 0
        replaced = 0
        for m in blocks:
            block = m.group(0)
            if "\\includegraphics" in block:
                continue
            if used >= len(extracted):
                break
            page_no, img_path = extracted[used]
            used += 1
            rel = img_path.relative_to(self.cfg.workdir).as_posix()
            img_line = f"\\includegraphics[width=\\linewidth,keepaspectratio]{{{rel}}}"
            new_block = block
            if "\\centering" in block:
                new_block = block.replace("\\centering", "\\centering\n" + img_line, 1)
            else:
                begin_tag = re.search(r"\\begin\{figure\*?\}", block)
                if begin_tag:
                    idx = begin_tag.end()
                    new_block = block[:idx] + "\n\\centering\n" + img_line + "\n" + block[idx:]
            if new_block != block:
                out_parts.append(tex[cursor : m.start()])
                out_parts.append(new_block)
                cursor = m.end()
                replaced += 1

        if replaced == 0:
            return 0
        out_parts.append(tex[cursor:])
        self.cfg.tex_file.write_text("".join(out_parts), encoding="utf-8")
        return replaced

    def _retarget_figure_images_to_composites(self) -> int:
        tex = self.cfg.tex_file.read_text(encoding="utf-8", errors="ignore")
        composites = self._extract_composite_page_figures(1, self.total_pages)
        if not composites:
            return 0
        by_page: Dict[int, List[Path]] = {}
        for pno, path in composites:
            by_page.setdefault(pno, []).append(path)
        page_cursor: Dict[int, int] = {k: 0 for k in by_page}

        fig_no_to_page = self._extract_figure_caption_pages_from_pdf()

        fig_pattern = re.compile(r"\\begin\{figure\*?\}(.*?)\\end\{figure\*?\}", flags=re.S)
        matches = list(fig_pattern.finditer(tex))
        if not matches:
            return 0

        figure_numbers: List[Optional[int]] = []
        next_no = 1
        for m in matches:
            block = m.group(0)
            cap = re.search(r"\\caption\{([^}]*)\}", block, flags=re.S)
            cap_text = cap.group(1) if cap else ""
            n_match = re.search(r"(?:图|Figure|Fig\.?)\s*([0-9]{1,2})", cap_text, flags=re.I)
            n_val: Optional[int] = None
            if n_match:
                n_val = int(n_match.group(1))
                next_no = n_val + 1
            else:
                n_val = next_no
                next_no += 1
            figure_numbers.append(n_val)

        out_parts: List[str] = []
        cursor = 0
        changed = 0
        img_idx = 0
        for m, inferred_no in zip(matches, figure_numbers):
            block = m.group(0)
            if "\\includegraphics" not in block:
                continue
            img_path: Optional[Path] = None
            if inferred_no is not None:
                fig_no = inferred_no
                pno = fig_no_to_page.get(fig_no)
                if pno and pno in by_page:
                    i = page_cursor.get(pno, 0)
                    if i < len(by_page[pno]):
                        img_path = by_page[pno][i]
                        page_cursor[pno] = i + 1
                if img_path is None and pno:
                    # Some pages (e.g. vector pseudocode figures) have no image objects;
                    # render the visual region above the detected caption as a fallback.
                    img_path = self._render_page_region_from_figure_caption(pno, fig_no)

            if img_path is None:
                if img_idx >= len(composites):
                    continue
                _pno, img_path = composites[img_idx]
                img_idx += 1
            rel = img_path.relative_to(self.cfg.workdir).as_posix()
            repl = f"\\includegraphics[width=\\linewidth,keepaspectratio]{{{rel}}}"
            replaced = re.sub(
                r"\\includegraphics(?:\[[^\]]*\])?\{[^}]+\}",
                lambda _m: repl,
                block,
                count=1,
            )
            if replaced != block:
                out_parts.append(tex[cursor : m.start()])
                out_parts.append(replaced)
                cursor = m.end()
                changed += 1

        if changed == 0:
            return 0
        out_parts.append(tex[cursor:])
        self.cfg.tex_file.write_text("".join(out_parts), encoding="utf-8")
        return changed

    def _extract_figure_caption_pages_from_pdf(self) -> Dict[int, int]:
        try:
            import fitz  # PyMuPDF
        except Exception:
            return {}

        figure_to_pages: Dict[int, List[int]] = {}
        caption_pat = re.compile(r"\b(?:Figure|Fig\.?)\s*([0-9]{1,2})\s*[:.]", flags=re.I)
        doc = fitz.open(str(self.cfg.pdf))
        try:
            for page_no in range(1, doc.page_count + 1):
                text = doc.load_page(page_no - 1).get_text("text")
                for m in caption_pat.finditer(text):
                    n = int(m.group(1))
                    figure_to_pages.setdefault(n, []).append(page_no)
        finally:
            doc.close()

        out: Dict[int, int] = {}
        for fig_no, pages in figure_to_pages.items():
            if pages:
                out[fig_no] = pages[0]
        return out

    def _render_page_region_from_figure_caption(self, page_no: int, fig_no: int) -> Optional[Path]:
        try:
            import fitz  # PyMuPDF
        except Exception:
            return None

        assets_dir = self.cfg.workdir / "assets_auto"
        assets_dir.mkdir(parents=True, exist_ok=True)
        out_path = assets_dir / f"page{page_no:03d}_figure{fig_no:02d}_captionclip.png"
        if out_path.exists() and out_path.stat().st_size > 0:
            return out_path

        doc = fitz.open(str(self.cfg.pdf))
        try:
            if page_no < 1 or page_no > doc.page_count:
                return None
            page = doc.load_page(page_no - 1)
            probes = [f"Figure {fig_no}", f"Fig. {fig_no}", f"Fig {fig_no}"]
            hits: List[fitz.Rect] = []
            for p in probes:
                found = page.search_for(p)
                if found:
                    hits.extend(found)
            if not hits:
                return None
            hit = sorted(hits, key=lambda r: (r.y0, r.x0))[0]
            pr = page.rect
            mid_x = (pr.x0 + pr.x1) * 0.5
            is_left_col = hit.x0 <= mid_x
            margin = 16.0
            gutter = 8.0
            if is_left_col:
                x0 = pr.x0 + margin
                x1 = mid_x - gutter
            else:
                x0 = mid_x + gutter
                x1 = pr.x1 - margin
            y0 = pr.y0 + margin
            y1 = max(y0 + 60.0, hit.y0 - 4.0)
            if y1 - y0 < 90.0:
                y0 = max(pr.y0 + margin, hit.y0 - 360.0)
            clip = fitz.Rect(x0, y0, x1, y1)
            if clip.width < 30 or clip.height < 30:
                return None
            pix = page.get_pixmap(clip=clip, dpi=220, alpha=False)
            pix.save(str(out_path))
        finally:
            doc.close()
        return out_path if out_path.exists() else None

    def _figure_block_for_image(self, page_no: int, img_path: Path) -> str:
        rel = img_path.relative_to(self.cfg.workdir).as_posix()
        return textwrap.dedent(
            f"""
            \\begin{{figure}}[htbp]
            \\centering
            \\includegraphics[width=\\linewidth,keepaspectratio]{{{rel}}}
            \\caption{{自动插入原文图像（源 PDF 第 {page_no} 页）}}
            \\end{{figure}}
            """
        ).strip()

    def _auto_attach_images(
        self, source_text: str, translated_latex: str, start_page: int, end_page: int
    ) -> str:
        if not self.cfg.auto_image_insert:
            return translated_latex
        extracted = self._extract_page_images(start_page, end_page)
        if not extracted:
            return translated_latex
        extracted = extracted[: self.cfg.max_auto_images_per_batch]

        result = translated_latex
        placeholder = "【原文图/表插入位置】"
        if placeholder in result:
            for page_no, path in extracted:
                if placeholder not in result:
                    break
                block = self._figure_block_for_image(page_no, path)
                result = result.replace(placeholder, block, 1)
            return result

        source_has_fig_ref = bool(re.search(r"\b(Figure|Fig\.)\b", source_text, flags=re.I))
        has_image_env = "\\includegraphics" in result
        if source_has_fig_ref and not has_image_env:
            blocks = [self._figure_block_for_image(p, path) for p, path in extracted]
            appendix = "\n\n% Auto inserted figures from source PDF\n" + "\n\n".join(blocks)
            return result.rstrip() + "\n" + appendix + "\n"
        return result

    def _ensure_images_present_for_document(self) -> None:
        if not self.cfg.auto_image_insert:
            return
        tex = self.cfg.tex_file.read_text(encoding="utf-8", errors="ignore")
        if "\\figplaceholder{" in tex:
            return
        if "\\includegraphics" in tex:
            return
        if "% AutoInsertedDocImages BEGIN" in tex:
            return
        extracted = self._extract_page_images(1, self.total_pages)
        if not extracted:
            return
        extracted = extracted[: max(6, self.cfg.max_auto_images_per_batch)]
        blocks = [self._figure_block_for_image(p, path) for p, path in extracted]
        appendix = (
            "\n% AutoInsertedDocImages BEGIN\n"
            "\\section*{原文图像补充}\n"
            + "\n\n".join(blocks)
            + "\n% AutoInsertedDocImages END\n"
        )
        end_tag = r"\end{document}"
        idx = tex.rfind(end_tag)
        if idx < 0:
            tex = tex.rstrip() + "\n" + appendix + "\n"
        else:
            tex = tex[:idx] + appendix + "\n" + tex[idx:]
        self.cfg.tex_file.write_text(tex, encoding="utf-8")

    def _repair_translated_latex_block(
        self, source_text: str, current_latex: str, issue_summary: str, attempt_no: int
    ) -> str:
        prompt = textwrap.dedent(
            f"""
            你是 LaTeX 修复助手。请仅修复下面片段里的 LaTeX 渲染问题，不要改动语义，不要删减内容。
            修复目标：
            1) 保证 XeLaTeX 可编译。
            2) 解决版面问题（如 overfull、公式/表格出栏）并尽量保持结构。
            3) 保留图表、公式、章节层级。
            4) 只输出“修复后的 LaTeX 片段”，不要输出解释。

            本次修复轮次：{attempt_no}
            诊断信息：
            {tail_snippet(issue_summary, 2500)}

            对应原文（仅供语义对齐）：
            {tail_snippet(source_text, 2500)}

            当前 LaTeX 片段：
            {current_latex}
            """
        ).strip()
        fixed = self._run_llm_prompt(prompt, max_tokens=8000)
        return (fixed or "").strip() or current_latex

    def _repair_entire_tex_document(self, issue_summary: str, attempt_no: int) -> str:
        tex = self.cfg.tex_file.read_text(encoding="utf-8")
        prompt = textwrap.dedent(
            f"""
            你是 LaTeX 修复助手。请修复下面整篇 tex 文档的渲染与编译问题。
            要求：
            1) 保持原有语义和章节结构。
            2) 优先修复 overfull、表格/公式出栏、浮动体遮挡、编译报错。
            3) 不要删除正文内容。
            4) 只输出完整修复后的 tex 文档，不要解释。

            修复轮次：{attempt_no}
            诊断信息：
            {tail_snippet(issue_summary, 3000)}

            当前 tex：
            {tex}
            """
        ).strip()
        fixed = self._run_llm_prompt(prompt, max_tokens=12000)
        return (fixed or "").strip() or tex

    def _run_llm_prompt(self, prompt: str, max_tokens: int = 4000) -> str:
        translator = (self.cfg.translator or "").strip().lower()
        if translator == "mock":
            return ""
        if translator == "codex":
            codex_bin = shutil.which("codex")
            if not codex_bin:
                return ""
            out_file = self.cfg.workdir / (
                f".codex_llm_{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{uuid.uuid4().hex[:8]}.txt"
            )
            cmd = [codex_bin, "exec", "--skip-git-repo-check", "-o", str(out_file), "-"]
            proc = subprocess.run(
                cmd,
                cwd=str(self.cfg.workdir),
                input=prompt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
            )
            if proc.returncode != 0 or not out_file.exists():
                return ""
            text = out_file.read_text(encoding="utf-8", errors="ignore").strip()
            try:
                out_file.unlink()
            except OSError:
                pass
            return text

        if translator == "ollama":
            base_url = (self.cfg.base_url or os.getenv("OLLAMA_BASE_URL", "")).strip()
            if not base_url:
                base_url = "http://127.0.0.1:11434"
            url = base_url.rstrip("/") + "/api/chat"
            payload = {
                "model": self.cfg.model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
            }
            try:
                data = _http_json_request(
                    url=url,
                    method="POST",
                    payload=payload,
                    api_key="",
                    timeout=600,
                )
            except Exception:
                return ""
            return sanitize_response_text(str(data.get("message", {}).get("content", "") or "").strip())

        api_key = (self.cfg.api_key or os.getenv("OPENAI_API_KEY", "")).strip()
        base_url = _normalize_openai_base_url(
            self.cfg.base_url or os.getenv("OPENAI_BASE_URL", "")
        )
        if not base_url:
            return ""
        model = _resolve_model_name(self.cfg.model, base_url, api_key)
        return self._openai_chat_complete(
            prompt=prompt,
            model=model,
            api_key=api_key,
            base_url=base_url,
            system_prompt="You are a rigorous LaTeX editing assistant.",
            temperature=0.1,
            max_tokens=max_tokens,
        ).strip()

    def _compile_validate(self) -> Tuple[bool, str]:
        if self.cfg.compile_script.exists():
            cmd = [
                "powershell",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self.cfg.compile_script),
                self.cfg.tex_file.name,
            ]
            proc = subprocess.run(
                cmd,
                cwd=str(self.cfg.workdir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
            )
            output = (proc.stdout or "") + (proc.stderr or "")
            return (proc.returncode == 0, output)

        out = []
        for _ in range(2):
            cmd = [
                "xelatex",
                "-interaction=nonstopmode",
                "-halt-on-error",
                "-file-line-error",
                self.cfg.tex_file.name,
            ]
            proc = subprocess.run(
                cmd,
                cwd=str(self.cfg.workdir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
            )
            out.append((proc.stdout or "") + (proc.stderr or ""))
            if proc.returncode != 0:
                return (False, "\n".join(out))
        return (True, "\n".join(out))

    def _pdf_path(self) -> Path:
        return self.cfg.workdir / f"{self.cfg.tex_file.stem}.pdf"

    def _log_path(self) -> Path:
        return self.cfg.workdir / f"{self.cfg.tex_file.stem}.log"

    def _audit_render_output(self, source_text: str, translated_latex: str) -> Tuple[bool, str]:
        issues: List[str] = []
        pdf_path = self._pdf_path()
        log_path = self._log_path()

        if not pdf_path.exists() or pdf_path.stat().st_size <= 0:
            issues.append(f"PDF output missing or empty: {pdf_path.name}")

        log_text = ""
        if log_path.exists():
            log_text = log_path.read_text(encoding="utf-8", errors="ignore")

        if log_text:
            overfull = re.findall(r"Overfull \\[hv]box \(([\d.]+)pt too wide\)", log_text)
            bad = [float(x) for x in overfull if float(x) > self.cfg.audit_max_overfull_pt]
            if bad:
                issues.append(
                    f"Overfull boxes exceed {self.cfg.audit_max_overfull_pt}pt: count={len(bad)}, max={max(bad):.2f}pt"
                )
            if re.search(r"LaTeX Warning: Float too large", log_text):
                issues.append("Detected oversized float (Float too large) in LaTeX log.")

        if not self.cfg.audit_allow_placeholders:
            combined = translated_latex + "\n" + self.cfg.tex_file.read_text(encoding="utf-8", errors="ignore")
            placeholders = len(re.findall(r"【原文图/表插入位置】", combined))
            if placeholders > 0:
                issues.append(f"Unresolved figure/table placeholders found: {placeholders}")
            fig_placeholders = len(re.findall(r"\\figplaceholder\{", combined))
            if fig_placeholders > 0:
                issues.append(f"Unresolved figure placeholders (\\\\figplaceholder) found: {fig_placeholders}")

        if not self.cfg.audit_skip_asset_check:
            source_has_visual_ref = bool(
                re.search(r"\b(Figure|Fig\.|Table|Algorithm)\b", source_text, flags=re.I)
            )
            translated_has_visual_env = bool(
                re.search(
                    r"\\includegraphics|\\begin\{figure\}|\\begin\{table\}|\\begin\{tabular\}|\\begin\{longtable\}",
                    translated_latex,
                )
            )
            if source_has_visual_ref and not translated_has_visual_env:
                issues.append(
                    "Source mentions figures/tables but translated LaTeX has no figure/table environments."
                )

        if issues:
            return (False, "; ".join(issues))
        return (True, "render audit passed")

    def _guess_last_heading(self, translated_latex: str) -> Tuple[str, str]:
        sec = re.findall(r"\\section\{([^}]+)\}", translated_latex)
        sub = re.findall(r"\\subsection\{([^}]+)\}", translated_latex)
        if sub:
            return ("subsection", sub[-1].strip())
        if sec:
            return ("section", sec[-1].strip())
        return ("text", "N/A")

    def _append_log(
        self,
        start_page: int,
        end_page: int,
        heading: str,
        compile_ok: bool,
        compile_summary: str,
    ) -> None:
        msg = textwrap.dedent(
            f"""

            ## {log_time()}

            - 本次处理范围：{self.cfg.pdf.name} 第 {start_page}-{end_page} 页。
            - 新增章节/定位：{heading}
            - 已更新文件：{self.cfg.tex_file.name}、{self.cfg.progress_file.name}、{self.cfg.terminology_file.name}、{self.cfg.log_file.name}
            - 本地编译验证：{"通过" if compile_ok else "失败"}；{compile_summary}
            - 下次建议起点：第 {end_page + 1} 页（若存在）
            """
        )
        self.cfg.log_file.write_text(
            self.cfg.log_file.read_text(encoding="utf-8").rstrip() + msg + "\n",
            encoding="utf-8",
        )

    def run_one_batch(self) -> bool:
        self.initialize_files()
        progress = self._load_progress()
        start_page = self._find_resume_page(progress)
        if start_page > self.total_pages:
            return False

        s_page, e_page, batch_text = self._select_batch(start_page)
        if not batch_text.strip():
            return False

        marker = f"AutoBatch {datetime.now().strftime('%Y-%m-%d-%H%M%S')}"
        translated = self._translate_text(batch_text, s_page, e_page)
        translated = self._sanitize_translated_latex(translated)
        translated = self._auto_attach_images(batch_text, translated, s_page, e_page)
        self._insert_before_end_document(translated, marker)

        compile_output = ""
        audit_summary = ""
        passed = False
        for attempt in range(self.cfg.max_repair_attempts + 1):
            ok, compile_output = self._compile_validate()
            if ok:
                if self.cfg.audit_enabled:
                    current_block = self._get_marker_block(marker)
                    audit_ok, audit_summary = self._audit_render_output(
                        batch_text, current_block
                    )
                    if audit_ok:
                        passed = True
                        translated = current_block
                        break
                    issue_summary = f"Render audit failed: {audit_summary}"
                else:
                    audit_summary = "render audit skipped"
                    passed = True
                    translated = self._get_marker_block(marker)
                    break
            else:
                issue_summary = "Compile failed:\n" + tail_snippet(compile_output, 2000)

            if attempt >= self.cfg.max_repair_attempts:
                self._remove_marker_block(marker)
                raise RuntimeError(
                    "Batch failed after compile/audit and auto-repair attempts. Batch has been rolled back.\n"
                    + tail_snippet(issue_summary, 1500)
                )

            current_block = self._get_marker_block(marker)
            fixed_block = self._repair_translated_latex_block(
                source_text=batch_text,
                current_latex=current_block or translated,
                issue_summary=issue_summary,
                attempt_no=attempt + 1,
            )
            fixed_block = self._sanitize_translated_latex(fixed_block)
            self._replace_marker_block(marker, fixed_block)

        if not passed:
            self._remove_marker_block(marker)
            raise RuntimeError("Unexpected state: batch did not pass compile/audit.")

        self._append_new_terms(batch_text, translated)
        kind, heading = self._guess_last_heading(translated)
        compile_summary = f"XeLaTeX x2 passed; {audit_summary}"
        self._append_log(s_page, e_page, f"{kind}:{heading}", True, compile_summary)

        progress["source_file"] = self.cfg.pdf.name
        progress["total_pages"] = self.total_pages
        progress["last_completed_page"] = e_page
        progress["last_completed_section"] = heading
        progress["last_completed_heading"] = heading
        progress["last_translated_snippet_en"] = tail_snippet(batch_text, 220)
        progress["last_translated_snippet_zh"] = tail_snippet(
            re.sub(r"\\[a-zA-Z]+\{[^}]*\}", "", translated), 220
        )
        progress["output_tex_file"] = self.cfg.tex_file.name
        progress["terminology_file"] = self.cfg.terminology_file.name
        progress["notes"] = (
            f"Latest batch translated pages {s_page}-{e_page}; compile validation passed."
        )
        progress["updated_at"] = iso_now()
        self._save_progress(progress)
        return True

    def run_all(self) -> int:
        rounds = 0
        while True:
            ran = self.run_one_batch()
            if not ran:
                return rounds
            rounds += 1

    def audit_and_repair_existing_output(self) -> Tuple[bool, str]:
        self.initialize_files()
        self._resolve_fig_placeholders_in_tex()
        self._remove_auto_doc_images_section()
        self._inject_images_into_figure_envs()
        self._retarget_figure_images_to_composites()
        self._ensure_images_present_for_document()
        last_issue = ""
        for attempt in range(self.cfg.max_repair_attempts + 1):
            ok, compile_output = self._compile_validate()
            if ok:
                if self.cfg.audit_enabled:
                    tex = self.cfg.tex_file.read_text(encoding="utf-8", errors="ignore")
                    audit_ok, audit_summary = self._audit_render_output("", tex)
                    if audit_ok:
                        return (True, "compile + audit passed")
                    last_issue = f"Render audit failed: {audit_summary}"
                else:
                    return (True, "compile passed; audit skipped")
            else:
                missing_pkg = re.search(r"File `([^`]+)\.sty' not found", compile_output)
                if missing_pkg:
                    pkg = missing_pkg.group(1).strip()
                    tex = self.cfg.tex_file.read_text(encoding="utf-8", errors="ignore")
                    fixed = self._remove_missing_package(tex, pkg)
                    if fixed != tex:
                        self.cfg.tex_file.write_text(fixed, encoding="utf-8")
                        continue
                last_issue = "Compile failed:\n" + tail_snippet(compile_output, 2000)

            if attempt >= self.cfg.max_repair_attempts:
                return (False, last_issue)

            fixed_tex = self._repair_entire_tex_document(last_issue, attempt + 1)
            self.cfg.tex_file.write_text(fixed_tex, encoding="utf-8")
            self._harden_tex_layout()

        return (False, last_issue or "unknown audit/repair failure")


def _resolve_path(base_dir: Path, raw_path: str) -> Path:
    p = Path(raw_path)
    if p.is_absolute():
        return p.resolve()
    return (base_dir / p).resolve()


def _resolve_compile_script(
    raw_script: str, workdir: Path, fallback_dirs: List[Path]
) -> Path:
    script = Path(raw_script)
    if script.is_absolute():
        return script.resolve()

    candidates: List[Path] = [(workdir / script).resolve()]
    for base in fallback_dirs:
        cand = (base / script).resolve()
        if cand not in candidates:
            candidates.append(cand)
    for cand in candidates:
        if cand.exists():
            return cand
    return candidates[0]


def build_config_for_pdf(
    args: argparse.Namespace,
    workdir: Path,
    pdf: Path,
    compile_lookup_dirs: Optional[List[Path]] = None,
) -> AgentConfig:
    if not pdf.exists():
        raise FileNotFoundError(f"PDF not found: {pdf}")
    lookup_dirs = compile_lookup_dirs or []
    compile_script = _resolve_compile_script(args.compile_script, workdir, lookup_dirs)

    return AgentConfig(
        workdir=workdir,
        pdf=pdf,
        tex_file=workdir / args.tex,
        progress_file=workdir / args.progress,
        terminology_file=workdir / args.terminology,
        log_file=workdir / args.log,
        compile_script=compile_script,
        mode=args.mode,
        translator=args.translator,
        model=args.model,
        api_key=args.api_key,
        base_url=args.base_url,
        max_pages=args.max_pages,
        min_words=args.min_words,
        max_words=args.max_words,
        audit_enabled=not args.disable_pdf_audit,
        audit_max_overfull_pt=args.audit_max_overfull_pt,
        audit_allow_placeholders=args.audit_allow_placeholders,
        audit_skip_asset_check=args.audit_skip_asset_check,
        max_repair_attempts=args.max_repair_attempts,
        auto_image_insert=not args.disable_auto_image_insert,
        image_min_bytes=args.image_min_bytes,
        max_auto_images_per_batch=args.max_auto_images_per_batch,
    )


def build_config(args: argparse.Namespace) -> AgentConfig:
    if not args.pdf:
        raise ValueError("--pdf is required when --repo-dir is not set.")
    workdir = Path(args.workdir).resolve()
    pdf = _resolve_path(workdir, args.pdf)
    return build_config_for_pdf(args, workdir=workdir, pdf=pdf, compile_lookup_dirs=[workdir])


def run_single_pdf_mode(args: argparse.Namespace) -> int:
    if args.mode == "pipeline":
        from app.orchestrator.pipeline import PaperPipelineOrchestrator, PipelineOptions

        workdir = Path(args.workdir).resolve()
        pdf_path = _resolve_path(workdir, args.pdf)
        out_dir = (
            _resolve_path(workdir, args.out_dir)
            if args.out_dir
            else (workdir / f"{pdf_path.stem}_pipeline_out")
        )
        options = PipelineOptions(
            pdf_path=pdf_path,
            out_dir=out_dir,
            base_url=args.base_url,
            model=args.model,
            api_key=args.api_key,
            provider="openai" if args.translator == "openai" else args.translator,
            enable_vision_repair=not args.disable_vision_repair,
            skip_compile=args.skip_pipeline_compile,
            emit_intermediate_json=not args.no_intermediate_json,
            compile_script=_resolve_compile_script(
                args.compile_script, out_dir, [workdir]
            )
            if args.compile_script
            else None,
            llm_attempts=args.llm_attempts,
            llm_block_budget=args.llm_block_budget,
            llm_timeout_sec=args.llm_timeout_sec,
        )
        result = PaperPipelineOrchestrator(options).run()
        print(
            f"Pipeline completed | compile_ok={result.get('compile_ok')} | out={result.get('out_dir')}"
        )
        return 0 if result.get("compile_ok") or args.skip_pipeline_compile else 1

    cfg = build_config(args)
    agent = PaperTranslateAgent(cfg)

    if args.mode == "init":
        agent.initialize_files()
        print("Initialized project files.")
        return 0

    if args.mode == "run":
        ran = agent.run_one_batch()
        if ran:
            print("Completed one translation batch.")
        else:
            print("No remaining pages to translate.")
        return 0

    rounds = agent.run_all()
    print(f"Completed {rounds} batch(es).")
    return 0


def _count_for_status(counts: Dict[str, int], status: str) -> int:
    return int(counts.get(status, 0))


def _format_queue_summary(counts: Dict[str, int]) -> str:
    return (
        f"pending={_count_for_status(counts, 'pending')}, "
        f"in_progress={_count_for_status(counts, 'in_progress')}, "
        f"failed={_count_for_status(counts, 'failed')}, "
        f"completed={_count_for_status(counts, 'completed')}, "
        f"missing={_count_for_status(counts, 'missing')}"
    )


def _safe_dir_component(name: str, limit: int = 80) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1F]+', " ", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip().strip(".")
    if not cleaned:
        cleaned = "untitled"
    trimmed = cleaned[:limit].strip().strip(".")
    return trimmed or "untitled"


def _read_pdf_title(pdf_path: Path) -> str:
    try:
        reader = PdfReader(str(pdf_path))
        raw = ""
        meta = getattr(reader, "metadata", None)
        if meta:
            raw = str(getattr(meta, "title", "") or meta.get("/Title", "") or "").strip()
        if raw and raw.lower() not in {"untitled", "none", "null"}:
            return re.sub(r"\s+", " ", raw).strip()
    except Exception:
        pass
    return re.sub(r"\s+", " ", pdf_path.stem).strip()


def _run_codex_prompt(workdir: Path, prompt: str) -> str:
    codex_bin = shutil.which("codex")
    if not codex_bin:
        return ""
    out_file = workdir / (
        f".codex_meta_{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{uuid.uuid4().hex[:8]}.txt"
    )
    cmd = [codex_bin, "exec", "--skip-git-repo-check", "-o", str(out_file), "-"]
    proc = subprocess.run(
        cmd,
        cwd=str(workdir),
        input=prompt,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
    )
    if proc.returncode != 0 or not out_file.exists():
        return ""
    text = out_file.read_text(encoding="utf-8", errors="ignore").strip()
    try:
        out_file.unlink()
    except OSError:
        pass
    return text


def _run_llm_prompt_with_args(workdir: Path, args: argparse.Namespace, prompt: str) -> str:
    translator = str(getattr(args, "translator", "openai") or "openai").strip().lower()
    if translator == "mock":
        return ""
    if translator == "codex":
        return _run_codex_prompt(workdir, prompt)
    if translator == "ollama":
        base_url = str(getattr(args, "base_url", "") or os.getenv("OLLAMA_BASE_URL", "")).strip()
        if not base_url:
            base_url = "http://127.0.0.1:11434"
        payload = {
            "model": str(getattr(args, "model", "") or "qwen2.5:14b"),
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
        }
        try:
            data = _http_json_request(
                url=base_url.rstrip("/") + "/api/chat",
                method="POST",
                payload=payload,
                api_key="",
                timeout=300,
            )
        except Exception:
            return ""
        return str(data.get("message", {}).get("content", "") or "").strip()

    api_key = str(getattr(args, "api_key", "") or os.getenv("OPENAI_API_KEY", "")).strip()
    base_url = _normalize_openai_base_url(
        str(getattr(args, "base_url", "") or os.getenv("OPENAI_BASE_URL", ""))
    )
    if not base_url:
        return ""
    model = _resolve_model_name(str(getattr(args, "model", "") or "auto"), base_url, api_key)
    payload: Dict[str, object] = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a concise bilingual title translator."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
        "max_tokens": 200,
    }
    try:
        data = _http_json_request(
            url=f"{base_url}/chat/completions",
            method="POST",
            payload=payload,
            api_key=api_key,
            timeout=300,
        )
    except Exception:
        return ""
    choices = data.get("choices", [])
    if isinstance(choices, list) and choices:
        first = choices[0] if isinstance(choices[0], dict) else {}
        msg = first.get("message", {}) if isinstance(first, dict) else {}
        if isinstance(msg, dict):
            return sanitize_response_text(str(msg.get("content", "") or "").strip())
        return sanitize_response_text(str(first.get("text", "") or "").strip())
    return ""


def _translate_title_to_zh(workdir: Path, english_title: str, args: argparse.Namespace) -> str:
    if not english_title:
        return ""
    prompt = textwrap.dedent(
        f"""
        请把下面论文标题翻译成简体中文。
        只输出标题文本本身，不要解释，不要引号，不要换行符号编号。
        标题：{english_title}
        """
    ).strip()
    out = _run_llm_prompt_with_args(workdir, args, prompt)
    return re.sub(r"\s+", " ", out).strip()


def _unique_subdir(base_dir: Path, preferred_name: str) -> Path:
    candidate = base_dir / preferred_name
    if not candidate.exists():
        return candidate
    idx = 2
    while True:
        c = base_dir / f"{preferred_name}_{idx}"
        if not c.exists():
            return c
        idx += 1


def archive_workspace_for_item(
    item: Dict[str, object],
    pdf_path: Path,
    workspace: Path,
    final_dir: Path,
    args: argparse.Namespace,
) -> Tuple[Path, str, str]:
    final_dir.mkdir(parents=True, exist_ok=True)
    english_title = str(item.get("title_en", "")).strip() or _read_pdf_title(pdf_path)
    chinese_title = str(item.get("title_zh", "")).strip() or _translate_title_to_zh(
        workspace, english_title, args
    )
    if not chinese_title:
        chinese_title = "中文译文"
    zh = _safe_dir_component(chinese_title, 36)
    en = _safe_dir_component(english_title, 36)
    folder_name = f"{zh}-{en}"
    target = _unique_subdir(final_dir, folder_name)
    shutil.copytree(workspace, target)
    return target.resolve(), chinese_title, english_title


def sync_workspace_to_archive(workspace: Path, archive_dir: Path) -> None:
    archive_dir.mkdir(parents=True, exist_ok=True)
    for src in workspace.rglob("*"):
        rel = src.relative_to(workspace)
        dst = archive_dir / rel
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def run_repository_mode(args: argparse.Namespace) -> int:
    if not args.repo_dir:
        raise ValueError("--repo-dir is required in repository mode.")
    if args.mode == "pipeline":
        raise ValueError("Pipeline mode currently supports single --pdf input only.")

    launcher_workdir = Path(args.workdir).resolve()
    repo_dir = _resolve_path(launcher_workdir, args.repo_dir)
    if not repo_dir.exists():
        raise FileNotFoundError(f"Repository directory not found: {repo_dir}")
    if not repo_dir.is_dir():
        raise NotADirectoryError(f"Not a directory: {repo_dir}")

    output_dir = _resolve_path(repo_dir, args.repo_output_dir)
    final_dir = _resolve_path(repo_dir, args.final_dir)
    queue_file = _resolve_path(repo_dir, args.queue_file)
    queue = RepositoryQueueManager(
        repo_dir=repo_dir,
        output_dir=output_dir,
        queue_file=queue_file,
        exclude_dirs=[final_dir],
    )
    state = queue.sync()
    counts = queue.status_counts(state)

    if args.mode == "init":
        print(f"Queue synchronized: {_format_queue_summary(counts)}")
        return 0

    if args.audit_existing:
        checked = 0
        failed = 0
        for item in queue.iter_items(state):
            if str(item.get("status", "")).lower() == "missing":
                continue
            pdf_path = Path(str(item.get("pdf_path", "")))
            workspace = Path(str(item.get("workspace", "")))
            if not pdf_path.exists() or not workspace.exists():
                continue
            rel = str(item.get("relative_path", pdf_path.name))
            print(f"[AUDIT] Checking existing output: {rel}")
            cfg = build_config_for_pdf(
                args=args,
                workdir=workspace,
                pdf=pdf_path,
                compile_lookup_dirs=[workspace, launcher_workdir, repo_dir],
            )
            agent = PaperTranslateAgent(cfg)
            ok, summary = agent.audit_and_repair_existing_output()
            checked += 1
            if ok:
                item["status"] = "completed"
                item["last_error"] = ""
                item["updated_at"] = iso_now()
                existing_archive = Path(str(item.get("archive_dir", "")))
                if existing_archive.exists():
                    sync_workspace_to_archive(workspace, existing_archive)
                    print(f"[AUDIT] Passed + archive synced: {existing_archive}")
                else:
                    archive_dir, zh_title, en_title = archive_workspace_for_item(
                        item=item,
                        pdf_path=pdf_path,
                        workspace=workspace,
                        final_dir=final_dir,
                        args=args,
                    )
                    item["archive_dir"] = str(archive_dir)
                    item["title_zh"] = zh_title
                    item["title_en"] = en_title
                    print(f"[AUDIT] Passed + archived: {archive_dir}")
            else:
                failed += 1
                item["status"] = "failed"
                item["last_error"] = summary
                item["updated_at"] = iso_now()
                print(f"[AUDIT] Failed: {rel} | {summary}")
            queue.save(state)
        final_state = queue.sync()
        final_counts = queue.status_counts(final_state)
        print(
            "Existing-output audit finished: "
            f"checked={checked}, failed={failed}, {_format_queue_summary(final_counts)}"
        )
        return 1 if failed else 0

    paper_limit = 1 if args.mode == "run" else None
    processed = 0
    had_failures = False

    while True:
        state = queue.sync()
        item = queue.pick_next_item(state, include_failed=args.retry_failed)
        if item is None:
            break
        if paper_limit is not None and processed >= paper_limit:
            break

        pdf_path = Path(str(item.get("pdf_path", "")))
        if not pdf_path.exists():
            item["status"] = "missing"
            item["updated_at"] = iso_now()
            queue.save(state)
            continue

        workspace = Path(str(item.get("workspace", ""))).resolve()
        workspace.mkdir(parents=True, exist_ok=True)
        item["status"] = "in_progress"
        item["last_error"] = ""
        if not str(item.get("started_at", "")).strip():
            item["started_at"] = iso_now()
        item["updated_at"] = iso_now()
        queue.save(state)
        rel = str(item.get("relative_path", pdf_path.name))
        print(f"[QUEUE] Translating: {rel}")

        cfg = build_config_for_pdf(
            args=args,
            workdir=workspace,
            pdf=pdf_path,
            compile_lookup_dirs=[workspace, launcher_workdir, repo_dir],
        )
        agent = PaperTranslateAgent(cfg)

        try:
            rounds = agent.run_all()
            progress = agent._load_progress()
            last_completed_page = int(progress.get("last_completed_page", 0) or 0)
            total_pages = int(progress.get("total_pages", agent.total_pages) or agent.total_pages)
            item["batches_completed"] = int(item.get("batches_completed", 0) or 0) + rounds
            item["updated_at"] = iso_now()
            if last_completed_page >= total_pages:
                item["status"] = "completed"
                item["completed_at"] = iso_now()
                archive_dir, zh_title, en_title = archive_workspace_for_item(
                    item=item,
                    pdf_path=pdf_path,
                    workspace=workspace,
                    final_dir=final_dir,
                    args=args,
                )
                item["archive_dir"] = str(archive_dir)
                item["title_zh"] = zh_title
                item["title_en"] = en_title
                print(f"[QUEUE] Archived to: {archive_dir}")
            else:
                item["status"] = "in_progress"
            queue.save(state)
            print(f"[QUEUE] Completed: {rel} (batches +{rounds})")
            processed += 1
        except Exception as exc:
            item["status"] = "failed"
            item["last_error"] = str(exc)
            item["updated_at"] = iso_now()
            queue.save(state)
            if args.mode == "run":
                raise RuntimeError(f"Failed translating {rel}: {exc}") from exc
            had_failures = True
            print(f"[WARN] Failed translating {rel}: {exc}")
            continue

    final_state = queue.sync()
    final_counts = queue.status_counts(final_state)
    print(
        "Queue run finished: "
        f"processed_papers={processed}, {_format_queue_summary(final_counts)}"
    )
    if had_failures:
        return 1
    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="PDF -> Chinese LaTeX translation agent with resumable progress."
    )
    p.add_argument(
        "--mode",
        choices=["init", "run", "run-all", "pipeline", "mcp-stdio", "mcp-http"],
        default="run",
    )
    p.add_argument("--workdir", default=".")
    source_group = p.add_mutually_exclusive_group(required=False)
    source_group.add_argument(
        "--pdf", help="Single input PDF filename or absolute path."
    )
    source_group.add_argument(
        "--repo-dir",
        help="Directory repository containing PDFs; all PDFs will be queued and translated.",
    )
    p.add_argument("--tex", default="main.tex")
    p.add_argument("--progress", default="progress.json")
    p.add_argument("--terminology", default="terminology.md")
    p.add_argument("--log", default="translation_log.md")
    p.add_argument("--compile-script", default="compile_main_tex.ps1")
    p.add_argument(
        "--translator", choices=["openai", "ollama", "mock", "codex"], default="openai"
    )
    p.add_argument(
        "--model",
        default=os.getenv("OPENAI_MODEL", "auto"),
        help="Model name. Use auto to query /models and pick the first available model.",
    )
    p.add_argument("--api-key", default=os.getenv("OPENAI_API_KEY", ""))
    p.add_argument(
        "--base-url",
        default=DEFAULT_LOCAL_OPENAI_BASE,
        help="OpenAI-compatible base URL. Supports either .../v1 or .../v1/models (auto-normalized). For --translator ollama, pass the Ollama server base URL.",
    )
    p.add_argument("--max-pages", type=int, default=3)
    p.add_argument("--min-words", type=int, default=1200)
    p.add_argument("--max-words", type=int, default=2500)
    p.add_argument("--llm-attempts", type=int, default=2, help="Pipeline mode LLM retry attempts.")
    p.add_argument(
        "--llm-block-budget",
        type=int,
        default=40,
        help="Pipeline mode max blocks sent to LLM; remaining blocks fall back to source text.",
    )
    p.add_argument(
        "--llm-timeout-sec",
        type=int,
        default=30,
        help="Pipeline mode per-request timeout (seconds) for local LLM calls.",
    )
    p.add_argument("--mcp-host", default="127.0.0.1", help="MCP HTTP server host.")
    p.add_argument("--mcp-port", type=int, default=8787, help="MCP HTTP server port.")
    p.add_argument(
        "--out-dir",
        default="",
        help="Pipeline mode output directory for JSON/LaTeX/PDF artifacts.",
    )
    p.add_argument(
        "--disable-vision-repair",
        action="store_true",
        help="Pipeline mode: disable multimodal/local repair for low-confidence blocks.",
    )
    p.add_argument(
        "--skip-pipeline-compile",
        action="store_true",
        help="Pipeline mode: skip xelatex compile step.",
    )
    p.add_argument(
        "--no-intermediate-json",
        action="store_true",
        help="Pipeline mode: only keep final outputs, skip most intermediate JSON files.",
    )
    p.add_argument(
        "--disable-pdf-audit",
        action="store_true",
        help="Disable post-compile render audit. By default, each batch must pass audit.",
    )
    p.add_argument(
        "--audit-max-overfull-pt",
        type=float,
        default=8.0,
        help="Fail audit if Overfull h/v box exceeds this pt threshold.",
    )
    p.add_argument(
        "--audit-allow-placeholders",
        action="store_true",
        help="Allow unresolved placeholders like 【原文图/表插入位置】 in output.",
    )
    p.add_argument(
        "--audit-skip-asset-check",
        action="store_true",
        help="Skip source-vs-output figure/table presence check in render audit.",
    )
    p.add_argument(
        "--max-repair-attempts",
        type=int,
        default=2,
        help="Max auto-repair attempts after compile/audit failure before rollback.",
    )
    p.add_argument(
        "--disable-auto-image-insert",
        action="store_true",
        help="Disable auto extraction/insertion of source PDF images into translated LaTeX.",
    )
    p.add_argument(
        "--image-min-bytes",
        type=int,
        default=15000,
        help="Minimum image bytes to keep when extracting images from source PDF.",
    )
    p.add_argument(
        "--max-auto-images-per-batch",
        type=int,
        default=6,
        help="Maximum auto-inserted images for each translated batch.",
    )
    p.add_argument(
        "--audit-existing",
        action="store_true",
        help="Repository mode: audit and repair existing completed outputs without re-translation.",
    )
    p.add_argument(
        "--queue-file",
        default="translation_queue.json",
        help="Queue metadata file (repository mode). Relative paths are based on --repo-dir.",
    )
    p.add_argument(
        "--repo-output-dir",
        default="_translations",
        help="Output root directory for per-paper translation workspaces (repository mode).",
    )
    p.add_argument(
        "--final-dir",
        default="_final_outputs",
        help="Final archive root. Each completed paper will be copied into a dedicated subdirectory.",
    )
    p.add_argument(
        "--retry-failed",
        action="store_true",
        help="In repository mode, also pick failed queue items for retry.",
    )
    args = p.parse_args()
    if args.mode not in {"mcp-stdio", "mcp-http"} and not args.pdf and not args.repo_dir:
        p.error("one of --pdf or --repo-dir is required unless mode is mcp-stdio/mcp-http")
    return args


def main() -> int:
    args = parse_args()
    if args.mode == "mcp-stdio":
        from app.mcp_server.server_stdio import main as mcp_stdio_main

        return int(mcp_stdio_main())
    if args.mode == "mcp-http":
        from app.mcp_server.server_http import MCPHTTPServer

        srv = MCPHTTPServer(host=args.mcp_host, port=args.mcp_port)
        print(f"MCP HTTP server listening on http://{args.mcp_host}:{args.mcp_port}")
        try:
            srv.serve_forever()
        finally:
            srv.shutdown()
        return 0
    if args.repo_dir:
        return run_repository_mode(args)
    return run_single_pdf_mode(args)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        raise
