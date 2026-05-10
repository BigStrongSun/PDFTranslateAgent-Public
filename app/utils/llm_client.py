from __future__ import annotations

import base64
import json
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional


@dataclass
class LLMConfig:
    provider: str = "openai"
    base_url: str = ""
    model: str = "auto"
    api_key: str = ""
    timeout_sec: int = 180


class LocalLLMClient:
    def __init__(self, cfg: LLMConfig) -> None:
        self.cfg = cfg
        self.base_url = self._normalize_base_url(cfg.base_url)
        self.model = cfg.model

    def _normalize_base_url(self, base_url: str) -> str:
        base = (base_url or "").strip().rstrip("/")
        if not base:
            return ""
        if base.endswith("/models"):
            base = base[: -len("/models")]
        if self.cfg.provider == "openai" and not base.endswith("/v1"):
            base += "/v1"
        return base

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.cfg.api_key:
            headers["Authorization"] = f"Bearer {self.cfg.api_key}"
        return headers

    def _request(
        self,
        path: str,
        payload: Optional[Dict[str, object]] = None,
        method: str = "POST",
    ) -> Dict[str, object]:
        url = f"{self.base_url}{path}"
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url=url, method=method, data=data, headers=self._headers())
        try:
            with self._open(req, timeout=self.cfg.timeout_sec) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="ignore") if hasattr(exc, "read") else ""
            raise RuntimeError(f"LLM HTTP {exc.code} {url}: {body[:400]}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"LLM request failed for {url}: {exc}") from exc
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"LLM returned non-JSON from {url}") from exc
        if not isinstance(parsed, dict):
            raise RuntimeError(f"LLM response malformed from {url}")
        return parsed

    def _open(self, req: urllib.request.Request, timeout: int) -> object:
        parsed = urlparse(req.full_url)
        host = (parsed.hostname or "").lower().strip()
        if self._is_local_host(host):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            return opener.open(req, timeout=timeout)
        return urllib.request.urlopen(req, timeout=timeout)

    @staticmethod
    def _is_local_host(host: str) -> bool:
        if host in {"localhost", "127.0.0.1", "::1"}:
            return True
        if host.startswith("10.") or host.startswith("100.") or host.startswith("192.168."):
            return True
        if host.startswith("172."):
            parts = host.split(".")
            if len(parts) >= 2 and parts[1].isdigit():
                second = int(parts[1])
                return 16 <= second <= 31
        return False

    def ensure_model(self) -> str:
        if self.model and self.model.lower() != "auto":
            return self.model
        data = self._request("/models", payload=None, method="GET")
        for item in data.get("data", []) if isinstance(data.get("data", []), list) else []:
            if isinstance(item, dict) and item.get("id"):
                self.model = str(item["id"]).strip()
                break
        if not self.model:
            self.model = "qwen3.5"
        return self.model

    def chat(
        self,
        user_prompt: str,
        system_prompt: str = "",
        temperature: float = 0.2,
        max_tokens: int = 2048,
    ) -> str:
        model = self.ensure_model()
        messages: List[Dict[str, str]] = []
        if system_prompt.strip():
            messages.append({"role": "system", "content": system_prompt.strip()})
        messages.append({"role": "user", "content": user_prompt})
        payload: Dict[str, object] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        data = self._request("/chat/completions", payload=payload, method="POST")
        choices = data.get("choices", [])
        if isinstance(choices, list) and choices:
            first = choices[0] if isinstance(choices[0], dict) else {}
            msg = first.get("message", {}) if isinstance(first, dict) else {}
            if isinstance(msg, dict) and msg.get("content"):
                return sanitize_response_text(str(msg.get("content", "")))
            if isinstance(first, dict) and first.get("text"):
                return sanitize_response_text(str(first.get("text", "")))
        return ""

    def chat_with_retry(
        self,
        user_prompt: str,
        system_prompt: str = "",
        temperature: float = 0.2,
        max_tokens: int = 2048,
        attempts: int = 2,
        backoff_sec: float = 0.8,
    ) -> str:
        last_err: Optional[Exception] = None
        for i in range(max(1, attempts)):
            try:
                return self.chat(
                    user_prompt=user_prompt,
                    system_prompt=system_prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
            except Exception as exc:  # pragma: no cover
                last_err = exc
                if i < attempts - 1:
                    time.sleep(backoff_sec * (i + 1))
        if last_err:
            raise last_err
        return ""

    def chat_json_with_fallback(
        self,
        user_prompt: str,
        system_prompt: str = "",
        temperature: float = 0.0,
        max_tokens: int = 1200,
        attempts: int = 2,
    ) -> Dict[str, object]:
        text = self.chat_with_retry(
            user_prompt=user_prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            attempts=attempts,
        )
        obj = safe_json_parse(text)
        if obj:
            return obj
        return {"raw_text": text}

    def translate_block(self, source_text: str, terminology_hint: str = "") -> str:
        prompt = (
            "Translate the following academic block to Simplified Chinese. "
            "Keep equations, citations, variable names, units, numbers unchanged. "
            "Do not add new facts. Return only translated text.\n"
            f"Terminology hints:\n{terminology_hint}\n\n"
            f"Source:\n{source_text}"
        )
        return self.chat_with_retry(
            prompt,
            system_prompt="You are an academic translation assistant.",
            temperature=0.1,
            max_tokens=2200,
            attempts=2,
        )

    def review_translation(self, source_text: str, translated_text: str) -> str:
        prompt = (
            "Review translation quality. Focus on missing content, wrong numbers, term mismatch, citation damage. "
            "Return concise JSON with keys: issues(list), score(float).\n"
            f"Source:\n{source_text}\n\nTranslation:\n{translated_text}"
        )
        return self.chat_with_retry(
            prompt,
            system_prompt="You are a strict QA reviewer.",
            temperature=0.0,
            max_tokens=800,
            attempts=2,
        )

    def repair_block_from_crop(self, crop_image: Path, context_text: str) -> str:
        # Multimodal best-effort path using OpenAI-compatible image_url content.
        model = self.ensure_model()
        try:
            img_b64 = base64.b64encode(crop_image.read_bytes()).decode("ascii")
        except OSError:
            return ""
        payload: Dict[str, object] = {
            "model": model,
            "messages": [
                {"role": "system", "content": "You repair noisy OCR text from scientific PDFs."},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Repair the text in this crop. Keep original language and symbols. If uncertain, keep ???.",
                        },
                        {"type": "text", "text": f"Context around block:\n{context_text[:1200]}"},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img_b64}"}},
                    ],
                },
            ],
            "temperature": 0.0,
            "max_tokens": 1200,
        }
        try:
            data = self._request("/chat/completions", payload=payload, method="POST")
        except Exception:
            return ""
        choices = data.get("choices", [])
        if isinstance(choices, list) and choices:
            first = choices[0] if isinstance(choices[0], dict) else {}
            msg = first.get("message", {}) if isinstance(first, dict) else {}
            if isinstance(msg, dict) and msg.get("content"):
                return sanitize_response_text(str(msg.get("content", "")))
        return ""


def safe_json_parse(text: str) -> Dict[str, object]:
    if not text:
        return {}
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        return {}
    try:
        obj2 = json.loads(m.group(0))
        if isinstance(obj2, dict):
            return obj2
    except json.JSONDecodeError:
        return {}
    return {}


def sanitize_response_text(text: str) -> str:
    t = (text or "").replace("\r\n", "\n").strip()
    if not t:
        return ""
    t = t.replace("```latex", "").replace("```json", "").replace("```", "").strip()
    lines = [ln for ln in t.splitlines() if ln.strip()]
    bad_prefixes = (
        "thinking process",
        "reasoning:",
        "analysis:",
        "let me think",
        "i should",
        "first, i",
    )
    while lines and lines[0].strip().lower().startswith(bad_prefixes):
        lines.pop(0)
    t = "\n".join(lines).strip()
    t = re.sub(r"(?is)^thinking process:\s*", "", t).strip()
    return t
