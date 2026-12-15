# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Pluggable LLM API adapter for KnowledgeAgentPort (OpenAI-compatible / Gemini / GLM / local Ollama)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from personal_context_node.config import AppConfig


class OpenAICompatibleKnowledgeAgent:
    """Calls any OpenAI-compatible `/chat/completions` JSON endpoint without external CLI subprocesses."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        api_key_env: str = "PCN_KNOWLEDGE_API_KEY",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key or os.environ.get(api_key_env) or os.environ.get("OPENAI_API_KEY") or ""

    def _call_json(self, *, system_prompt: str, payload: dict, schema: dict, folder: Path, tag: str, timeout_seconds: float) -> dict:
        endpoint = self.base_url if self.base_url.endswith("/chat/completions") else f"{self.base_url}/chat/completions"
        body = {
            "model": self.model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": system_prompt
                    + "\n\n严格返回符合以下 JSON Schema 的纯 JSON 对象，不要包含 Markdown 代码围栏：\n"
                    + json.dumps(schema, ensure_ascii=False),
                },
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(endpoint, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                raw_resp = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"LLM API HTTP {exc.code}: {err_body}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"LLM API network error: {exc.reason}") from exc

        (folder / f"{tag}_api_response.json").write_text(raw_resp, encoding="utf-8")
        parsed_resp = json.loads(raw_resp)
        content = parsed_resp["choices"][0]["message"]["content"]
        if isinstance(content, str):
            text = content.strip()
            if text.startswith("```"):
                lines = text.splitlines()
                text = "\n".join(lines[1:-1] if lines[-1].strip().startswith("```") else lines[1:]).strip()
            result = json.loads(text)
        elif isinstance(content, dict):
            result = content
        else:
            raise RuntimeError("LLM API returned non-JSON content")
        (folder / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    def reconstruct(self, envelope: dict, folder: Path, *, timeout_seconds: float = 900.0) -> dict:
        from personal_context_node.knowledge_results import Reconstruction
        from personal_context_node.knowledge_runner import PROMPT, build_compact_transport, restore_reconstruction_refs

        transport = build_compact_transport(envelope)
        raw = self._call_json(
            system_prompt=PROMPT,
            payload=transport,
            schema=Reconstruction.model_json_schema(),
            folder=folder,
            tag="reconstruct",
            timeout_seconds=timeout_seconds,
        )
        return restore_reconstruction_refs(raw, envelope)

    def review(self, envelope: dict, folder: Path, *, timeout_seconds: float = 900.0) -> dict:
        from personal_context_node.knowledge_review import REVIEW_PROMPT, SemanticReview, restore_review_refs

        raw = self._call_json(
            system_prompt=REVIEW_PROMPT,
            payload=envelope,
            schema=SemanticReview.model_json_schema(),
            folder=folder,
            tag="review",
            timeout_seconds=timeout_seconds,
        )
        return restore_review_refs(raw, envelope)


def resolve_knowledge_agent(config: AppConfig) -> OpenAICompatibleKnowledgeAgent | None:
    """Return an API KnowledgeAgent when configured for `llm_api`; None for `codex_cli` / `external_agent`."""
    if config.knowledge_runner == "llm_api":
        if not config.knowledge_api_base_url or not config.knowledge_api_model:
            raise ValueError("knowledge.api_base_url and knowledge.api_model are required when knowledge.runner='llm_api'")
        return OpenAICompatibleKnowledgeAgent(
            base_url=config.knowledge_api_base_url,
            model=config.knowledge_api_model,
            api_key_env=config.knowledge_api_key_env,
        )
    return None
