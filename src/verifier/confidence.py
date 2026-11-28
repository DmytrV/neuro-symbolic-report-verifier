"""Оцінка впевненості моделі по кожному полю (диплом, п. 1.3, 2.3).

Модель повертає JSON і для кожного згенерованого токена — його logprob і top-k альтернатив.
Ми знаходимо, які саме токени утворюють значення кожного поля, і рахуємо:

  S_conf(f) = exp( (1/L) * Σ ln P(w_t | w_<t) )        — середня геометрична ймовірність токенів значення
  H_ent(f)  = (1/L) * Σ [ -Σ_k p_k ln p_k / ln(K) ]     — нормалізована ентропія Шеннона, 0..1

Висока ентропія = модель вагалася між кількома варіантами токена; S_conf і H_ent обернено пов'язані.
"""
from __future__ import annotations

import math
from typing import Any

Span = tuple[int, int]


def field_metrics(token_logprobs: list[float], top_logprobs: list[list[float]]) -> tuple[float, float]:
    if not token_logprobs:
        return 1.0, 0.0
    s_conf = math.exp(sum(token_logprobs) / len(token_logprobs))
    entropies = []
    for alts in top_logprobs:
        probs = [math.exp(lp) for lp in alts]
        rest = max(0.0, 1.0 - sum(probs))
        if rest > 1e-9:
            probs.append(rest)
        k = max(len(probs), 2)
        h = -sum(p * math.log(p) for p in probs if p > 0) / math.log(k)
        entropies.append(min(max(h, 0.0), 1.0))
    h_ent = sum(entropies) / len(entropies) if entropies else 0.0
    return round(min(s_conf, 1.0), 4), round(h_ent, 4)


class _SpanParser:
    """Мінімальний JSON-парсер, що запам'ятовує позиції значень: шлях -> (start, end)."""

    def __init__(self, text: str):
        self.s = text
        self.i = 0
        self.spans: dict[str, Span] = {}

    def ws(self) -> None:
        while self.i < len(self.s) and self.s[self.i] in " \t\r\n":
            self.i += 1

    def parse(self) -> dict[str, Span]:
        self.ws()
        # пропускаємо можливий префікс до першої фігурної дужки (```json тощо)
        start = self.s.find("{", self.i)
        if start < 0:
            return {}
        self.i = start
        self.value("")
        return self.spans

    def value(self, path: str) -> None:
        self.ws()
        start = self.i
        c = self.s[self.i]
        if c == "{":
            self.i += 1
            self.ws()
            if self.s[self.i] == "}":
                self.i += 1
            else:
                while True:
                    self.ws()
                    key = self.string_raw()
                    self.ws()
                    assert self.s[self.i] == ":"
                    self.i += 1
                    self.value(f"{path}.{key}" if path else key)
                    self.ws()
                    if self.s[self.i] == ",":
                        self.i += 1
                        continue
                    assert self.s[self.i] == "}"
                    self.i += 1
                    break
        elif c == "[":
            self.i += 1
            self.ws()
            idx = 0
            if self.s[self.i] == "]":
                self.i += 1
            else:
                while True:
                    self.value(f"{path}[{idx}]")
                    idx += 1
                    self.ws()
                    if self.s[self.i] == ",":
                        self.i += 1
                        continue
                    assert self.s[self.i] == "]"
                    self.i += 1
                    break
        elif c == '"':
            self.string_raw()
        else:
            while self.i < len(self.s) and self.s[self.i] not in ",}] \t\r\n":
                self.i += 1
        if path:
            self.spans[path] = (start, self.i)

    def string_raw(self) -> str:
        assert self.s[self.i] == '"', f"expected string at {self.i}"
        self.i += 1
        out = []
        while self.s[self.i] != '"':
            if self.s[self.i] == "\\":
                out.append(self.s[self.i : self.i + 2])
                self.i += 2
            else:
                out.append(self.s[self.i])
                self.i += 1
        self.i += 1
        return "".join(out)


def value_spans(text: str) -> dict[str, Span]:
    try:
        return _SpanParser(text).parse()
    except (AssertionError, IndexError):
        return {}


def metrics_by_path(text: str, tokens: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """tokens: [{"token": str, "logprob": float, "top_logprobs": [{"token","logprob"}]}].

    Повертає для кожного листового шляху JSON: confidence, entropy, logprobs.
    """
    # позиції токенів у відновленому тексті
    offsets = []
    pos = 0
    for t in tokens:
        tok = t.get("token") or ""
        offsets.append((pos, pos + len(tok)))
        pos += len(tok)
    rebuilt = "".join(t.get("token") or "" for t in tokens)
    if rebuilt:
        # позиції рахуємо по тексту, складеному з токенів: він точно збігається з offsets
        text = rebuilt
    spans = value_spans(text)
    out: dict[str, dict[str, Any]] = {}
    for path, (a, b) in spans.items():
        if text[a] in "{[":
            continue  # нас цікавлять листові значення
        lps, tops = [], []
        for (ta, tb), t in zip(offsets, tokens):
            if tb <= a or ta >= b:
                continue
            if (t.get("token") or "").strip() in {'"', '",', ",", ""}:
                continue
            lps.append(float(t.get("logprob", 0.0)))
            tops.append([float(x.get("logprob", -50.0)) for x in t.get("top_logprobs") or []])
        conf, ent = field_metrics(lps, tops)
        out[path] = {"confidence": conf, "entropy": ent, "logprobs": [round(x, 4) for x in lps]}
    return out
