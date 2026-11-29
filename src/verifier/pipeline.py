"""Наскрізний конвеєр: документ -> каскад -> рішення -> оновлення ERP-реєстрів -> протокол на диску."""
from __future__ import annotations

import time
from pathlib import Path

from .cascade import CascadeRoutingSystem
from .llm import ModelCallError
from .models import Decision, DocType, ReportEntity
from .protocol import render_protocol, summary_line
from .sources import Sources


def record(e: ReportEntity, cascade: CascadeRoutingSystem, out_root: Path) -> Path:
    src = cascade.sources
    if e.decision is None:
        raise ValueError("документ ще не має рішення")
    decision = e.decision
    period = str(e.value("period_start", ""))[:7]
    platform = str(e.value("platform", "") or "").lower()

    if e.doc_type == DocType.PLATFORM_REPORT and e.decision != Decision.REJECTED:
        items = e.items

        def total(field: str, key: str) -> float | None:
            """Підсумок зі звіту або сума рядків; None — стовпця у вивантаженні немає зовсім."""
            v = e.value(field)
            if v is not None:
                return float(v)
            vals = [float(i[key]) for i in items if i.get(key) is not None]
            return sum(vals) if vals else None

        def count(field: str, key: str) -> int | None:
            v = total(field, key)
            return None if v is None else round(v)

        src.upsert_platform_report({
            "platform": platform, "period": period, "currency": e.value("currency", "UAH"),
            "impressions": count("total_impressions", "impressions"),
            "clicks": count("total_clicks", "clicks"),
            "conversions": count("total_conversions", "conversions") or 0,
            "spend": round(total("total_spend", "spend") or 0.0, 2), "doc_id": e.doc_id})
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

    _save(e, src, summary_line(e))
    return out_dir


def process_file(cascade: CascadeRoutingSystem, path: Path, out_root: Path, source_email: str | None = None,
                 doc_type: DocType | None = None, source_subject: str | None = None) -> tuple[ReportEntity, Path]:
    try:
        e = cascade.process(path, source_email=source_email, doc_type=doc_type, source_subject=source_subject)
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
    _save(e, cascade.sources, f"Збій: {error}")
    return out_dir


def _save(e: ReportEntity, src: Sources, summary: str) -> None:
    """Рядок у таблиці документів (його читає дашборд). Без рішення — означає збій перевірки."""
    src.save_document({
        "doc_id": e.doc_id, "doc_type": e.doc_type.value, "source_file": e.source_file,
        "source_email": e.source_email, "file_sha256": e.file_sha256, "received_at": e.received_at,
        "decision": e.decision.value if e.decision else None, "trust_score": e.trust_score if e.decision else None,
        "max_tier": e.confidence.max_tier, "cost_usd": e.confidence.cost_usd,
        "seconds": e.total_seconds if e.decision else None, "summary": summary,
        "entity_json": _slim(e).model_dump_json()})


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
