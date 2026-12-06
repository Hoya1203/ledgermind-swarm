"""HTTP providers. Optional: the product is fully functional without them."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from app.llm.base import (
    STAGE_SCHEMAS,
    STAGE_SYSTEM_PROMPTS,
    LLMResponse,
    ProviderCallError,
    ProviderTimeout,
)


def _user_prompt(stage: str, facts: dict[str, Any]) -> str:
    schema = json.dumps(STAGE_SCHEMAS[stage], ensure_ascii=False, indent=None)
    return (
        f"Stage: {stage}\nRequired JSON schema: {schema}\n\nFacts (JSON):\n"
        + json.dumps(facts, ensure_ascii=False, indent=None)
        + "\n\nReturn only the JSON object."
    )


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```")[1] if "```" in text[3:] else text
        if text.lstrip().startswith("json"):
            text = text.lstrip()[4:]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ProviderCallError("provider returned no JSON object", retryable=False)
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ProviderCallError(f"provider returned invalid JSON: {exc}", retryable=True) from exc
    if not isinstance(parsed, dict):
        raise ProviderCallError("provider JSON is not an object", retryable=False)
    return parsed


class OpenAIProvider:
    name = "openai"

    def __init__(self, api_key: str, model: str = "gpt-4o-mini", base_url: str | None = None):
        self.api_key = api_key
        self.model = model
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")

    def generate(self, stage: str, facts: dict[str, Any], *, timeout_ms: int = 4000) -> LLMResponse:
        started = time.perf_counter()
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": STAGE_SYSTEM_PROMPTS[stage]},
                {"role": "user", "content": _user_prompt(stage, facts)},
            ],
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
        }
        try:
            with httpx.Client(timeout=timeout_ms / 1000) as client:
                resp = client.post(
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=body,
                )
        except httpx.TimeoutException as exc:
            raise ProviderTimeout(f"openai timeout after {timeout_ms}ms") from exc
        except httpx.HTTPError as exc:
            raise ProviderCallError(f"openai transport error: {exc}") from exc
        if resp.status_code == 429:
            raise ProviderCallError("openai rate limited", retryable=True, status=429)
        if resp.status_code >= 500:
            raise ProviderCallError(f"openai server error {resp.status_code}", retryable=True)
        if resp.status_code >= 400:
            raise ProviderCallError(
                f"openai rejected request {resp.status_code}: {resp.text[:200]}", retryable=False
            )
        data = resp.json()
        text = data["choices"][0]["message"]["content"]
        return LLMResponse(
            payload=_extract_json(text),
            provider=self.name,
            model=self.model,
            latency_ms=int((time.perf_counter() - started) * 1000),
            raw_text=text,
            usage=data.get("usage", {}),
        )


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str, model: str = "claude-3-5-haiku-latest"):
        self.api_key = api_key
        self.model = model
        self.base_url = "https://api.anthropic.com/v1"

    def generate(self, stage: str, facts: dict[str, Any], *, timeout_ms: int = 4000) -> LLMResponse:
        started = time.perf_counter()
        body = {
            "model": self.model,
            "max_tokens": 700,
            "temperature": 0.0,
            "system": STAGE_SYSTEM_PROMPTS[stage],
            "messages": [{"role": "user", "content": _user_prompt(stage, facts)}],
        }
        try:
            with httpx.Client(timeout=timeout_ms / 1000) as client:
                resp = client.post(
                    f"{self.base_url}/messages",
                    headers={
                        "x-api-key": self.api_key,
                        "anthropic-version": "2023-06-01",
                    },
                    json=body,
                )
        except httpx.TimeoutException as exc:
            raise ProviderTimeout(f"anthropic timeout after {timeout_ms}ms") from exc
        except httpx.HTTPError as exc:
            raise ProviderCallError(f"anthropic transport error: {exc}") from exc
        if resp.status_code == 429:
            raise ProviderCallError("anthropic rate limited", retryable=True, status=429)
        if resp.status_code >= 500:
            raise ProviderCallError(f"anthropic server error {resp.status_code}", retryable=True)
        if resp.status_code >= 400:
            raise ProviderCallError(
                f"anthropic rejected request {resp.status_code}: {resp.text[:200]}", retryable=False
            )
        data = resp.json()
        text = "".join(
            block.get("text", "") for block in data.get("content", []) if block.get("type") == "text"
        )
        return LLMResponse(
            payload=_extract_json(text),
            provider=self.name,
            model=self.model,
            latency_ms=int((time.perf_counter() - started) * 1000),
            raw_text=text,
            usage=data.get("usage", {}),
        )


__all__ = ["AnthropicProvider", "OpenAIProvider", "_extract_json"]
