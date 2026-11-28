"""Наскрізний конвеєр: документ -> каскад -> рішення -> оновлення ERP-реєстрів -> протокол на диску."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .cascade import CascadeRoutingSystem
from .models import DOC_TYPE_UA, Decision, DocType, ReportEntity, decision_label
from .protocol import render_protocol, summary_line


def record(e: ReportEntity, cascade: CascadeRoutingSystem, out_root: Path) -> Path:
    src = cascade.sources
    if e.decision is None:
        raise ValueError("документ ще не має рішення")
    decision = e.decision
    period = str(e.value("period_start", ""))[:7]
    platform = str(e.value("platform", "") or "").lower()

    if e.doc_type == DocType.PLATFORM_REPORT and e.decision != Decision.REJECTED:
        items = e.items

        def total(field: str, key: str) -> float:
            v = e.value(field)
            return float(v) if v is not None else sum(float(i.get(key) or 0) for i in items)

        src.upsert_platform_report({
            "platform": platform, "period": period, "currency": e.value("currency", "UAH"),
            "impressions": int(total("total_impressions", "impressions")),
            "clicks": int(total("total_clicks", "clicks")),
            "conversions": int(total("total_conversions", "conversions")),
            "spend": round(total("total_spend", "spend"), 2), "doc_id": e.doc_id})
    elif e.doc_type == DocType.ACT:
        src.upsert_registry({
            "doc_number": e.value("act_number"), "doc_type": "act", "counterparty_edrpou": e.value("executor_edrpou"),
            "platform": platform, "period": period, "total_with_vat": e.value("total_with_vat"),
            "status": decision.value, "basis_act": None, "doc_id": e.doc_id,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    elif e.doc_type == DocType.INVOICE:
        src.upsert_registry({
            "doc_number": e.value("invoice_number"), "doc_type": "invoice",
            "counterparty_edrpou": e.value("executor_edrpou"), "platform": None, "period": None,
            "total_with_vat": e.value("total_with_vat"), "status": decision.value,
            "basis_act": e.value("act_number"), "doc_id": e.doc_id, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S")})

    out_dir = out_root / e.doc_id
    out_dir.mkdir(parents=True, exist_ok=True)
    slim = e.model_copy(deep=True)
    for b in slim.blocks:
        b.image_png_b64 = None
    (out_dir / "result.json").write_text(slim.model_dump_json(indent=2), encoding="utf-8")
    (out_dir / "audit.jsonl").write_text(
        "\n".join(r.model_dump_json() for r in e.audit) + "\n", encoding="utf-8")
    (out_dir / "protocol.html").write_text(render_protocol(e), encoding="utf-8")

    src.save_document({
        "doc_id": e.doc_id, "doc_type": e.doc_type.value, "source_file": e.source_file,
        "source_email": e.source_email, "received_at": e.received_at,
        "decision": e.decision.value if e.decision else None, "trust_score": e.trust_score,
        "max_tier": e.confidence.max_tier, "cost_usd": e.confidence.cost_usd, "seconds": e.total_seconds,
        "summary": summary_line(e), "entity_json": slim.model_dump_json()})
    return out_dir


def process_file(cascade: CascadeRoutingSystem, path: Path, out_root: Path, source_email: str | None = None,
                 doc_type: DocType | None = None) -> tuple[ReportEntity, Path]:
    e = cascade.process(path, source_email=source_email, doc_type=doc_type)
    out = record(e, cascade, out_root)
    return e, out


def short(e: ReportEntity) -> dict[str, Any]:
    return {"doc": DOC_TYPE_UA[e.doc_type], "decision": decision_label(e.decision, e.doc_type),
            "score": e.trust_score, "cost": e.confidence.cost_usd, "tier": e.confidence.max_tier,
            "seconds": e.total_seconds}


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)
