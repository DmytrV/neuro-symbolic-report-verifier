"""Фейкова модель для тестів: повертає наперед задані відповіді з керованими logprobs."""
from __future__ import annotations

import json
from typing import Any

from verifier.llm import LLMResponse, TierConfig


def tokens_for(text: str, low: dict[str, float] | None = None) -> list[dict[str, Any]]:
    """Розбиває текст на токени по 3 символи; значення з low отримують заданий logprob."""
    low = low or {}
    marks: list[tuple[int, int, float]] = []
    for needle, lp in low.items():
        i = text.find(needle)
        if i >= 0:
            marks.append((i, i + len(needle), lp))
    toks = []
    for i in range(0, len(text), 3):
        chunk = text[i : i + 3]
        lp = -0.005
        for a, b, v in marks:
            if i < b and i + 3 > a:
                lp = v
        toks.append({"token": chunk, "logprob": lp,
                     "top_logprobs": [{"token": chunk, "logprob": lp}, {"token": "x", "logprob": -6.0}]})
    return toks


class FakeLLM:
    def __init__(self, script: dict[int, list[dict[str, Any]]], low: dict[str, float] | None = None):
        """script: tier -> черга відповідей (dict з fields/items)."""
        self.script = {k: list(v) for k, v in script.items()}
        self.low = low or {}
        self.calls: list[tuple[int, str]] = []
        self.prompts: list[str] = []

    def complete(self, tier: TierConfig, system: str, user_text: str, images_b64: list[str],
                 schema: dict[str, Any]) -> LLMResponse:
        self.calls.append((tier.tier, user_text[:60]))
        self.prompts.append(user_text)
        data = self.script[tier.tier].pop(0)
        text = json.dumps(data, ensure_ascii=False)
        toks = tokens_for(text, self.low) if tier.logprobs else []
        return LLMResponse(text=text, data=data, tokens=toks, seconds=0.1,
                           cost_usd=0.0001 * (tier.tier + 1) ** 3, model=tier.model)
