"""Клієнт моделей через OpenRouter і конфігурація каскаду Tier 0/1/2.

Tier 0 — DeepSeek V4.1 Flash: дешевий і швидкий, повертає logprobs => рахуємо S_conf і H_ent.
Tier 1 — GPT-6.1 Sol (OpenAI): перечитує сумнівні поля.
Tier 2 — Claude Opus 5.5 (Anthropic), reasoning medium: розв'язує конфлікти графа правил.
Три різні виробники — незалежніші «думки» на кожному рівні.
"""
from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


@dataclass(frozen=True)
class TierConfig:
    tier: int
    model: str
    title: str
    logprobs: bool = False
    reasoning_effort: str | None = None


TIERS: dict[int, TierConfig] = {
    0: TierConfig(0, os.getenv("TIER0_MODEL", "deepseek/deepseek-v4.1-flash"), "DeepSeek V4.1 Flash", logprobs=True),
    1: TierConfig(1, os.getenv("TIER1_MODEL", "openai/gpt-6.1-sol"), "GPT-6.1 Sol", reasoning_effort="low"),
    2: TierConfig(2, os.getenv("TIER2_MODEL", "anthropic/claude-opus-5.5"), "Claude Opus 5.5", reasoning_effort="medium"),
}


@dataclass
class LLMResponse:
    text: str
    data: dict[str, Any]
    tokens: list[dict[str, Any]] = field(default_factory=list)  # logprobs content
    seconds: float = 0.0
    cost_usd: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str = ""


class ModelCallError(RuntimeError):
    """Модель або мережа не відповіли як слід; повідомлення придатне для показу користувачеві.

    `entity` — частково оброблений документ (з журналом аудиту), щоб записати збій на диск.
    """

    entity: Any = None


class LLMClient(Protocol):
    def complete(self, tier: TierConfig, system: str, user_text: str, images_b64: list[str],
                 schema: dict[str, Any]) -> LLMResponse: ...


def _extract_json(text: str) -> dict[str, Any]:
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("{"):]
    a, b = t.find("{"), t.rfind("}")
    return json.loads(t[a : b + 1])


class _Transient(Exception):
    """Тимчасовий збій: варто повторити запит."""


class OpenRouterClient:
    ATTEMPTS = 3

    def __init__(self, api_key: str | None = None, transport: httpx.BaseTransport | None = None,
                 backoff: float = 1.5):
        self.api_key = api_key or os.getenv("OPENROUTER_API_KEY", "")
        if not self.api_key:
            raise ModelCallError("OPENROUTER_API_KEY не задано (див. .env.example)")
        self.http = httpx.Client(timeout=180, transport=transport)
        self.backoff = backoff

    def complete(self, tier: TierConfig, system: str, user_text: str, images_b64: list[str],
                 schema: dict[str, Any]) -> LLMResponse:
        content: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
        for img in images_b64:
            content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img}"}})
        payload: dict[str, Any] = {
            "model": tier.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "extraction", "strict": False, "schema": schema}},
            "usage": {"include": True},
            "max_tokens": 8000,
        }
        if tier.logprobs:
            payload.update({"logprobs": True, "top_logprobs": 5, "temperature": 0,
                            "reasoning": {"enabled": False}})
        if tier.reasoning_effort:
            payload["reasoning"] = {"effort": tier.reasoning_effort, "exclude": True}

        last = ""
        spent = {"cost": 0.0, "seconds": 0.0}   # вартість і час моделі за всі спроби (без пауз)
        for attempt in range(1, self.ATTEMPTS + 1):
            try:
                resp = self._once(tier, payload, spent)
                resp.cost_usd, resp.seconds = round(spent["cost"], 6), round(spent["seconds"], 2)
                return resp
            except _Transient as exc:  # 5xx, 429, таймаут, обірваний JSON — повторюємо з паузою
                last = str(exc)
                if attempt < self.ATTEMPTS:
                    time.sleep(self.backoff * attempt)
        raise ModelCallError(f"{last} (після {self.ATTEMPTS} спроб)")

    def _once(self, tier: TierConfig, payload: dict[str, Any], spent: dict[str, float]) -> LLMResponse:
        t0 = time.perf_counter()
        try:
            r = self.http.post(OPENROUTER_URL, json=payload, headers={
                "Authorization": f"Bearer {self.api_key}",
                "X-Title": "Diploma report verifier",
            })
        except httpx.TransportError as exc:
            raise _Transient(f"мережа: {type(exc).__name__}: {exc}") from exc
        finally:
            spent["seconds"] += time.perf_counter() - t0
        if r.status_code == 429 or r.status_code >= 500:
            raise _Transient(f"OpenRouter {r.status_code}: {r.text[:300]}")
        if r.status_code >= 400:
            raise ModelCallError(f"OpenRouter {r.status_code}: {r.text[:500]}")
        raw = r.json()
        usage = raw.get("usage") or {}
        spent["cost"] += float(usage.get("cost") or 0.0)
        if "error" in raw:
            raise _Transient(f"OpenRouter: {raw['error']}")
        choice = raw["choices"][0]
        text = choice["message"].get("content") or ""
        try:
            data = _extract_json(text)
        except ValueError as exc:  # модель обірвала або зіпсувала JSON
            raise _Transient(f"модель повернула некоректний JSON: {text[:120]!r}") from exc
        tokens = ((choice.get("logprobs") or {}).get("content")) or []
        return LLMResponse(
            text=text, data=data, tokens=tokens, seconds=0.0, cost_usd=0.0, prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0), model=raw.get("model", tier.model))


def png_b64(path: Path) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode()
