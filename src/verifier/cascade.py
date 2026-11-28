"""Каскадна маршрутизація за впевненістю і цикл самокорекції (диплом, п. 2.2, 2.3, 2.5).

Стан-машина (рис. 2.5 диплома):
  Tier 0 зчитує всі поля  ->  граф правил  ->
    S_doc ≥ τ_high і C_DAG = 1             => FastVerification_Tier0 (готово)
    τ_low ≤ S_doc < τ_high і C_DAG = 1     => MultimodalResolution_Tier1 (перечитати сумнівні поля)
    S_doc < τ_low або C_DAG = 0            => DeepReasoning_Tier2 (самокорекція конфліктного підграфа, ≤ 2 ітерацій)
Якщо сильніша модель підтверджує ті самі значення — розбіжність справжня: помилка в документі, а не в зчитуванні.
"""
from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import audit
from .confidence import metrics_by_path
from .extraction import (
    CLASSIFY_SCHEMA,
    FIELD_LABELS,
    OPTIONAL,
    SYSTEM,
    coerce,
    coerce_items,
    extraction_prompt,
    reread_prompt,
    schema_for,
)
from .llm import TIERS, LLMClient, LLMResponse, ModelCallError
from .models import (
    DOC_TYPE_UA,
    ERROR_ORIGIN_UA,
    Decision,
    DocType,
    ErrorOrigin,
    ExtractedField,
    ModelCall,
    ReportEntity,
    decision_label,
)
from .parsing import LayoutParsingSystem
from .rules import GraphVerificationSystem
from .sources import Sources

TAU_HIGH = 0.92
TAU_LOW = 0.75
MAX_ITERATIONS = 2

Reporter = Callable[[str, str, dict[str, Any]], None]


def _silent(stage: str, msg: str, data: dict[str, Any]) -> None:  # noqa: ARG001
    return None


@dataclass
class CascadeRoutingSystem:
    llm: LLMClient
    sources: Sources
    report: Reporter = _silent
    tau_high: float = TAU_HIGH
    tau_low: float = TAU_LOW
    crm_threshold: float = 0.25

    def __post_init__(self) -> None:
        self.parser = LayoutParsingSystem()
        self.graph = GraphVerificationSystem(self.sources, self.crm_threshold)

    # ------------------------------------------------------------------ helpers
    def _emit(self, e: ReportEntity, stage: str, msg: str, **data: Any) -> None:
        self.sources.log_event(time.strftime("%Y-%m-%dT%H:%M:%S"), e.doc_id, stage, msg)
        self.report(stage, msg, data)

    def _call(self, e: ReportEntity, tier: int, purpose: str, user: str, schema: dict[str, Any]) -> LLMResponse:
        cfg = TIERS[tier]
        images = [b.image_png_b64 for b in e.blocks if b.image_png_b64]
        try:
            resp = self.llm.complete(cfg, SYSTEM, user, images, schema)
        except ModelCallError as exc:
            raise ModelCallError(f"Tier {tier} · {cfg.title} ({purpose}): {exc}") from exc
        except Exception as exc:  # мережа, таймаут, некоректний JSON
            raise ModelCallError(f"Tier {tier} · {cfg.title} ({purpose}): {type(exc).__name__}: {exc}") from exc
        e.confidence.calls.append(ModelCall(tier=tier, model=cfg.model, purpose=purpose, seconds=resp.seconds,
                                            cost_usd=resp.cost_usd, prompt_tokens=resp.prompt_tokens,
                                            completion_tokens=resp.completion_tokens))
        e.confidence.max_tier = max(e.confidence.max_tier, tier)
        audit.append(e, "model_call", cfg.model, tier=tier, purpose=purpose, seconds=resp.seconds,
                     cost_usd=resp.cost_usd)
        return resp

    def _text_layer(self, e: ReportEntity) -> str:
        return "\n\n".join(b.content for b in e.blocks if b.content)

    def _classify(self, e: ReportEntity, hint: DocType | None) -> DocType:
        if hint:
            return hint
        if all(b.block_type == "table" for b in e.blocks):
            return DocType.PLATFORM_REPORT
        text = self._text_layer(e).lower()
        if "рахунок" in text and "акт" not in text[:200]:
            return DocType.INVOICE
        if "акт" in text:
            return DocType.ACT
        resp = self._call(e, 0, "класифікація", "Визнач тип документа: platform_report (звіт рекламного "
                          "майданчика), act (акт виконаних робіт) чи invoice (рахунок на оплату).", CLASSIFY_SCHEMA)
        return DocType(resp.data["doc_type"])

    # ------------------------------------------------------------------ main
    def process(self, path: Path, source_email: str | None = None, doc_type: DocType | None = None,
                source_subject: str | None = None) -> ReportEntity:
        e = ReportEntity(doc_id=f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}",
                         doc_type=doc_type or DocType.ACT, source_file=Path(path).name, source_email=source_email,
                         source_subject=source_subject, file_sha256=file_sha256(Path(path)))
        try:
            return self._process(e, Path(path), doc_type)
        except ModelCallError as exc:
            audit.append(e, "model_error", "CascadeRoutingSystem", error=str(exc))
            self._emit(e, "error", f"Збій: {exc}")
            exc.entity = e
            raise

    def _process(self, e: ReportEntity, path: Path, doc_type: DocType | None) -> ReportEntity:
        t_start = time.perf_counter()
        audit.append(e, "received", "system", file=path.name, sha256=e.file_sha256, email=e.source_email,
                     subject=e.source_subject)

        # 1. структурний розбір
        e.blocks = self.parser.parse(path)
        self._emit(e, "parse", f"Розбір документа: {len(e.blocks)} блок(и) — "
                   + ", ".join(f"{b.block_type}#{b.block_hash[:12]}" for b in e.blocks))
        audit.append(e, "parsed", "LayoutParsingSystem", blocks=[b.block_hash for b in e.blocks])

        # 2. тип документа
        e.doc_type = self._classify(e, doc_type)
        self._emit(e, "classify", f"Тип документа: {DOC_TYPE_UA[e.doc_type]}")

        # 3. Tier 0 — повне зчитування з logprobs
        self._tier0(e)

        # 4. граф правил + маршрутизація
        self._evaluate(e, "Tier 0")
        self._route(e)

        # 5. рішення
        decision = self._decide(e)
        e.trust_score = self.graph.trust_score(e)
        e.total_seconds = round(time.perf_counter() - t_start, 2)
        audit.append(e, "decision", "CascadeRoutingSystem", decision=decision.value,
                     trust_score=e.trust_score, cost_usd=e.confidence.cost_usd)
        self._emit(e, "decision", f"РІШЕННЯ: {decision_label(decision, e.doc_type)} · Score {e.trust_score:.1f} · "
                   f"${e.confidence.cost_usd:.4f} · {e.total_seconds:.1f} с", decision=decision.value)
        return e

    def _tier0(self, e: ReportEntity) -> None:
        cfg = TIERS[0]
        self._emit(e, "tier0", f"Tier 0 · {cfg.title}: зчитування всіх полів…")
        resp = self._call(e, 0, "повне зчитування", extraction_prompt(e.doc_type, self._text_layer(e)),
                          schema_for(e.doc_type))
        metrics = metrics_by_path(resp.text, resp.tokens) if resp.tokens else {}
        raw_fields = coerce(e.doc_type, resp.data.get("fields") or {})
        for fid, label in FIELD_LABELS[e.doc_type].items():
            m = metrics.get(f"fields.{fid}", {"confidence": 1.0 if not resp.tokens else 0.0,
                                              "entropy": 0.0, "logprobs": []})
            value = raw_fields.get(fid)
            missing = value is None and fid not in OPTIONAL[e.doc_type]
            e.fields[fid] = ExtractedField(field_id=fid, label=label, value=value,
                                           block_hash=self.parser.layout_map.locate(value),
                                           confidence=0.0 if missing else m["confidence"], entropy=m["entropy"],
                                           token_logprobs=m["logprobs"], read_by=cfg.model, tier=0)
        e.items = coerce_items(resp.data.get("items") or [])
        # впевненість табличних рядків: мінімум по клітинках рядка
        for idx, it in enumerate(e.items):
            confs = [v["confidence"] for k, v in metrics.items() if k.startswith(f"items[{idx}].")]
            it["_confidence"] = round(min(confs), 4) if confs else 1.0
        self._update_conf_state(e)
        cs = e.confidence
        self._emit(e, "tier0", f"Tier 0 · зчитано {len(e.fields)} полів і {len(e.items)} рядків · "
                   f"S_doc = {cs.s_doc:.3f}, S̄ = {cs.s_mean:.3f}, H_max = {cs.h_max:.3f} · "
                   f"{resp.seconds:.1f} с · ${resp.cost_usd:.5f}",
                   fields={k: (f.value, f.confidence) for k, f in e.fields.items()})
        for f in e.fields.values():
            audit.append(e, "field_extracted", cfg.model, field=f.field_id, value=f.value, s_conf=f.confidence,
                         h_ent=f.entropy, block=f.block_hash)

    def _confidence_fields(self, e: ReportEntity) -> list[ExtractedField]:
        """Поля, що впливають на впевненість: зчитані та обов'язкові незчитані (S_conf = 0)."""
        return [f for f in e.fields.values() if f.value is not None or f.field_id not in OPTIONAL[e.doc_type]]

    def _update_conf_state(self, e: ReportEntity) -> None:
        fs = self._confidence_fields(e)
        confs = [f.confidence for f in fs] + [it.get("_confidence", 1.0) for it in e.items]
        e.confidence.s_doc = round(min(confs), 4) if confs else 1.0
        e.confidence.s_mean = round(sum(confs) / len(confs), 4) if confs else 1.0
        e.confidence.h_max = round(max((f.entropy for f in fs), default=0.0), 4)

    def _evaluate(self, e: ReportEntity, label: str) -> None:
        res = self.graph.evaluate(e)
        active = [r for r in res if not r.skipped]
        ok = sum(r.passed for r in active)
        self._emit(e, "dag", f"Граф правил ({label}): виконано {ok}/{len(active)} · "
                   f"порядок Кана: {' → '.join(r.rule_id for r in res)}")
        for r in res:
            if not r.passed and not r.skipped:
                kind = "ПОРУШЕНО" if r.severity.value == "critical" else "УВАГА"
                self._emit(e, "rule", f"  {kind} {r.rule_id} «{r.name}»: {r.message}", rule=r.rule_id)
            audit.append(e, "rule", "GraphVerificationSystem", rule=r.rule_id, passed=r.passed, skipped=r.skipped,
                         delta=r.delta, message=r.message)

    def _route(self, e: ReportEntity) -> None:
        cs = e.confidence
        c_dag = not e.dag.critical_failures
        if cs.s_doc >= self.tau_high and c_dag:
            self._emit(e, "route", f"Маршрут: S_doc {cs.s_doc:.3f} ≥ τ_high {self.tau_high} і C_DAG = 1 → "
                       "FastVerification_Tier0, ескалація не потрібна")
            return
        if c_dag and cs.s_doc >= self.tau_low:
            doubtful = [f.field_id for f in self._confidence_fields(e) if f.confidence < self.tau_high]
            self._emit(e, "route", f"Маршрут: τ_low ≤ S_doc {cs.s_doc:.3f} < τ_high → MultimodalResolution_Tier1, "
                       f"перечитати {len(doubtful)} сумнівних полів: {', '.join(doubtful) or 'рядки таблиці'}")
            self._reread(e, 1, doubtful or ["items"], [])
            self._evaluate(e, "після Tier 1")
            if not e.dag.critical_failures:
                return
        # Tier 2 — самокорекція конфліктного підграфа
        for it in range(1, MAX_ITERATIONS + 1):
            conflict = self.graph.conflict_fields(e)
            low = [f.field_id for f in self._confidence_fields(e) if f.confidence < self.tau_low]
            targets = list(dict.fromkeys(conflict + low))
            if not targets:
                break
            tokens = [f"<{r.rule_id}, входи={r.inputs}, очікується={r.expected}, у документі={r.actual}, Δ={r.delta}>"
                      for r in e.dag.critical_failures]
            reason = "C_DAG = 0" if e.dag.critical_failures else f"S_doc {cs.s_doc:.3f} < τ_low {self.tau_low}"
            self._emit(e, "route", f"Маршрут: {reason} → DeepReasoning_Tier2, ітерація {it}/{MAX_ITERATIONS}, "
                       f"конфліктний підграф G_err = {{{', '.join(targets)}}}")
            e.confidence.iterations = it
            before = _violations(e)
            changed = self._reread(e, 2, targets, tokens)
            self._evaluate(e, f"після Tier 2, ітерація {it}")
            if not e.dag.critical_failures:
                self._conclude(e, ErrorOrigin.READING)
                break
            if not changed or _violations(e) == before:  # перечитування не змінило самого порушення
                self._conclude(e, ErrorOrigin.DOCUMENT)
                break
            if it == MAX_ITERATIONS:
                self._conclude(e, ErrorOrigin.DOCUMENT, f"після {it} ітерацій перечитування значення змінювалися, "
                               "але правила все одно порушені — розбіжність вважається помилкою документа")

    def _conclude(self, e: ReportEntity, origin: ErrorOrigin, text: str | None = None) -> None:
        e.error_origin = origin
        audit.append(e, "self_correction", "CascadeRoutingSystem", origin=origin.value,
                     iterations=e.confidence.iterations)
        self._emit(e, "route", f"Самокорекція: {text or ERROR_ORIGIN_UA[origin]}")

    def _reread(self, e: ReportEntity, tier: int, targets: list[str], error_tokens: list[str]) -> bool:
        cfg = TIERS[tier]
        fields = [t for t in targets if t != "items" and t in e.fields]
        with_items = "items" in targets
        current = {f: e.fields[f].value for f in fields}
        self._emit(e, f"tier{tier}", f"Tier {tier} · {cfg.title}: перечитування {', '.join(targets)}…")
        resp = self._call(e, tier, "перечитування сумнівних полів",
                          reread_prompt(e.doc_type, targets, error_tokens, self._text_layer(e), current),
                          schema_for(e.doc_type, only=fields or [next(iter(e.fields))], with_items=with_items))
        new = coerce(e.doc_type, resp.data.get("fields") or {})
        changed = False
        for fid in fields:
            f = e.fields[fid]
            nv = new.get(fid, f.value)
            same = _same(nv, f.value)
            f.history.append({"tier": f.tier, "model": f.read_by, "value": f.value, "confidence": f.confidence})
            if not same:
                changed = True
                f.value = nv
            # Консенсусна оцінка: дві незалежні моделі зійшлися => 0.99; значення змінено => 0.90
            # (остаточно його все одно підтверджує або спростовує граф правил).
            f.confidence = 0.99 if same else 0.90
            f.entropy = 0.0 if same else f.entropy
            f.read_by, f.tier = cfg.model, tier
            audit.append(e, "field_reread", cfg.model, field=fid, old=current[fid], new=f.value, same=same)
            self._emit(e, f"tier{tier}", f"  {fid}: {current[fid]} → {f.value} "
                       f"({'підтверджено' if same else 'ВИПРАВЛЕНО'})")
        if with_items and resp.data.get("items"):
            old_items = [{k: v for k, v in it.items() if k != "_confidence"} for it in e.items]
            new_items = coerce_items(resp.data["items"])
            if old_items != new_items:
                changed = True
            e.items = [{**it, "_confidence": 0.99 if old_items == new_items else 0.90} for it in new_items]
            self._emit(e, f"tier{tier}", f"  рядки таблиці: {'підтверджено' if old_items == new_items else 'ОНОВЛЕНО'}")
        self._update_conf_state(e)
        self._emit(e, f"tier{tier}", f"Tier {tier} · {resp.seconds:.1f} с · ${resp.cost_usd:.5f}")
        return changed

    def _decide(self, e: ReportEntity) -> Decision:
        if e.dag.critical_failures:
            e.decision = Decision.REJECTED
        elif e.dag.warnings:
            e.decision = Decision.NEEDS_REVIEW
        elif e.doc_type == DocType.INVOICE:
            e.decision = Decision.READY_TO_PAY
        else:
            e.decision = Decision.APPROVED
        return e.decision


def _violations(e: ReportEntity) -> set[tuple[str, float | None]]:
    """Відбиток критичних порушень: які правила і з якою нев'язкою."""
    return {(r.rule_id, r.delta) for r in e.dag.critical_failures}


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 0.005
    return str(a).strip() == str(b).strip()
