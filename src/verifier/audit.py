"""Журнал аудиту T_audit: кожна подія зчеплена з попередньою через SHA-256 (диплом, п. 2.6).

hash_k = SHA-256(prev_hash || seq || ts || event || actor || details)
Зміна будь-якого запису заднім числом ламає всі наступні хеші — це видно функцією verify_chain.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from .models import AuditTrailRecord, ReportEntity

GENESIS = "0" * 64

EVENT_UA = {
    "received": "документ отримано", "parsed": "розбір на блоки", "model_call": "виклик моделі",
    "field_extracted": "поле зчитано", "rule": "перевірка правила", "field_reread": "поле перечитано",
    "self_correction": "висновок самокорекції", "decision": "рішення", "model_error": "збій моделі",
}


def _digest(prev: str, seq: int, ts: str, event: str, actor: str, details: dict[str, Any]) -> str:
    body = json.dumps([prev, seq, ts, event, actor, details], ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def append(entity: ReportEntity, event: str, actor: str, **details: Any) -> AuditTrailRecord:
    prev = entity.audit[-1].hash if entity.audit else GENESIS
    seq = len(entity.audit) + 1
    ts = datetime.now().isoformat(timespec="milliseconds")
    rec = AuditTrailRecord(seq=seq, ts=ts, event=event, actor=actor, details=details, prev_hash=prev,
                           hash=_digest(prev, seq, ts, event, actor, details))
    entity.audit.append(rec)
    return rec


def verify_chain(records: list[AuditTrailRecord]) -> bool:
    prev = GENESIS
    for r in records:
        if r.prev_hash != prev or r.hash != _digest(prev, r.seq, r.ts, r.event, r.actor, r.details):
            return False
        prev = r.hash
    return True
