"""Наскрізний конвеєр: документ -> каскад -> рішення -> оновлення ERP-реєстрів -> протокол на диску."""
from __future__ import annotations

import time
from pathlib import Path

from .cascade import CascadeRoutingSystem
from .llm import ModelCallError
from .models import Decision, DocType, ReportEntity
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
    _write_files(e, out_dir)

    src.save_document({
        "doc_id": e.doc_id, "doc_type": e.doc_type.value, "source_file": e.source_file,
        "source_email": e.source_email, "received_at": e.received_at,
        "decision": e.decision.value if e.decision else None, "trust_score": e.trust_score,
        "max_tier": e.confidence.max_tier, "cost_usd": e.confidence.cost_usd, "seconds": e.total_seconds,
        "summary": summary_line(e), "entity_json": _slim(e).model_dump_json()})
    return out_dir


def process_file(cascade: CascadeRoutingSystem, path: Path, out_root: Path, source_email: str | None = None,
                 doc_type: DocType | None = None) -> tuple[ReportEntity, Path]:
    try:
        e = cascade.process(path, source_email=source_email, doc_type=doc_type)
    except ModelCallError as exc:
        if exc.entity is not None:
            record_failure(exc.entity, cascade, out_root, str(exc))
        raise
    out = record(e, cascade, out_root)
    return e, out


def record_failure(e: ReportEntity, cascade: CascadeRoutingSystem, out_root: Path, error: str) -> Path:
    """Збій моделі/мережі: рішення немає, але журнал і причина лишаються на диску й у базі."""
    out_dir = out_root / e.doc_id
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_files(e, out_dir, protocol=False)
    (out_dir / "error.txt").write_text(error + "\n", encoding="utf-8")
    cascade.sources.save_document({
        "doc_id": e.doc_id, "doc_type": e.doc_type.value, "source_file": e.source_file,
        "source_email": e.source_email, "received_at": e.received_at, "decision": None, "trust_score": None,
        "max_tier": e.confidence.max_tier, "cost_usd": e.confidence.cost_usd, "seconds": None,
        "summary": f"Збій: {error}", "entity_json": _slim(e).model_dump_json()})
    return out_dir


def _slim(e: ReportEntity) -> ReportEntity:
    slim = e.model_copy(deep=True)
    for b in slim.blocks:
        b.image_png_b64 = None
    return slim


def _write_files(e: ReportEntity, out_dir: Path, protocol: bool = True) -> None:
    (out_dir / "result.json").write_text(_slim(e).model_dump_json(indent=2), encoding="utf-8")
    (out_dir / "audit.jsonl").write_text("\n".join(r.model_dump_json() for r in e.audit) + "\n", encoding="utf-8")
    if protocol:
        (out_dir / "protocol.html").write_text(render_protocol(e), encoding="utf-8")
