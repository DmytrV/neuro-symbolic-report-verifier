"""Структури даних Pydantic v2 (диплом, п. 2.4: композиційна сутність ReportEntity).

Сутність звіту ReportEntity складається з компонентів:
  * LayoutBlockComponent — структурні блоки документа з геометричним хешем H_block;
  * ExtractedField       — зчитане поле з впевненістю S_conf та ентропією H_ent;
  * ConfidenceStateComponent — стан каскаду (поточний Tier, S_doc);
  * RuleDAGComponent     — результати графа правил G = (F, D, C, W);
  * AuditTrailRecord     — ланцюжок журналу аудиту з SHA-256.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class DocType(str, Enum):
    PLATFORM_REPORT = "platform_report"   # звіт майданчика
    ACT = "act"                           # акт виконаних робіт
    INVOICE = "invoice"                   # рахунок на оплату


DOC_TYPE_UA = {
    DocType.PLATFORM_REPORT: "Звіт майданчика",
    DocType.ACT: "Акт виконаних робіт",
    DocType.INVOICE: "Рахунок на оплату",
}


class Decision(str, Enum):
    APPROVED = "APPROVED"            # ЗАТВЕРДЖЕНО (акт) / ПРИЙНЯТО (звіт)
    READY_TO_PAY = "READY_TO_PAY"    # ГОТОВО ДО ОПЛАТИ (рахунок)
    NEEDS_REVIEW = "NEEDS_REVIEW"    # ПОТРЕБУЄ УВАГИ (лише попередження)
    REJECTED = "REJECTED"            # ВІДХИЛЕНО


DECISION_UA = {
    Decision.APPROVED: "ЗАТВЕРДЖЕНО",
    Decision.READY_TO_PAY: "ГОТОВО ДО ОПЛАТИ",
    Decision.NEEDS_REVIEW: "ПОТРЕБУЄ УВАГИ",
    Decision.REJECTED: "ВІДХИЛЕНО",
}


def decision_label(decision: Decision | None, doc_type: DocType) -> str:
    """Для звіту майданчика «затвердити» не вживають: звіт приймають у базу."""
    if decision is None:
        return "—"
    if decision == Decision.APPROVED and doc_type == DocType.PLATFORM_REPORT:
        return "ПРИЙНЯТО"
    return DECISION_UA[decision]


class ErrorOrigin(str, Enum):
    READING = "reading"     # розбіжність через зчитування: сильніша модель виправила, граф виконується
    DOCUMENT = "document"   # розбіжність у самому документі


ERROR_ORIGIN_UA = {
    ErrorOrigin.READING: "помилка зчитування — сильніша модель виправила значення, граф правил виконується",
    ErrorOrigin.DOCUMENT: "помилка в самому документі — сильніша модель підтвердила значення, розбіжність справжня",
}


class Severity(str, Enum):
    CRITICAL = "critical"   # порушення => документ відхилено
    WARNING = "warning"     # порушення => прапорець «потребує уваги»


class ExtractedField(BaseModel):
    """Вершина f_i графа: одне зчитане поле документа."""
    field_id: str
    label: str
    value: Any = None
    block_hash: str = ""
    confidence: float = Field(1.0, description="S_conf(f_i) = exp(середній logprob токенів значення)")
    entropy: float = Field(0.0, description="H_ent(f_i) — нормалізована ентропія Шеннона, 0..1")
    token_logprobs: list[float] = Field(default_factory=list)
    read_by: str = Field("", description="Модель, що дала остаточне значення")
    tier: int = 0
    history: list[dict[str, Any]] = Field(default_factory=list, description="Попередні значення при перечитуванні")


class LayoutBlockComponent(BaseModel):
    """Структурний блок документа (сторінка / аркуш) з адресою H_block(p, y1, y2, t)."""
    block_id: str
    page_num: int
    y1: float
    y2: float
    block_type: Literal["text", "image", "table"]
    block_hash: str
    content: str = Field("", description="Текстовий шар блока (для таблиць і цифрових PDF)")
    image_png_b64: str | None = Field(None, description="Растр сторінки для мультимодальних моделей")


RuleCategory = Literal["арифметика", "логіка", "крос-документ", "зовнішнє джерело"]


class RuleResult(BaseModel):
    """Результат предиката c_j графа правил."""
    rule_id: str
    name: str
    category: RuleCategory
    severity: Severity
    weight: float
    inputs: list[str]
    formula: str
    expected: Any = None
    actual: Any = None
    delta: float | None = None
    passed: bool = True
    skipped: bool = False
    message: str = ""


class RuleDAGComponent(BaseModel):
    topo_order: list[str] = Field(default_factory=list)
    results: list[RuleResult] = Field(default_factory=list)

    @property
    def critical_failures(self) -> list[RuleResult]:
        return [r for r in self.results if not r.passed and not r.skipped and r.severity == Severity.CRITICAL]

    @property
    def warnings(self) -> list[RuleResult]:
        return [r for r in self.results if not r.passed and not r.skipped and r.severity == Severity.WARNING]


class ModelCall(BaseModel):
    tier: int
    model: str
    purpose: str
    seconds: float
    cost_usd: float
    prompt_tokens: int = 0
    completion_tokens: int = 0


class ConfidenceStateComponent(BaseModel):
    s_doc: float = 1.0          # мінімальна впевненість по документу
    s_mean: float = 1.0
    h_max: float = 0.0
    max_tier: int = 0
    iterations: int = 0         # ітерації циклу самокорекції
    calls: list[ModelCall] = Field(default_factory=list)

    @property
    def cost_usd(self) -> float:
        return round(sum(c.cost_usd for c in self.calls), 6)



class AuditTrailRecord(BaseModel):
    seq: int
    ts: str
    event: str
    actor: str
    details: dict[str, Any]
    prev_hash: str
    hash: str


class ReportEntity(BaseModel):
    """Корінь композиції: один вхідний документ і все, що про нього відомо."""
    doc_id: str
    doc_type: DocType
    source_file: str
    source_email: str | None = None
    source_subject: str | None = None
    file_sha256: str = Field("", description="SHA-256 вмісту файлу: той самий файл не перевіряється двічі")
    received_at: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    blocks: list[LayoutBlockComponent] = Field(default_factory=list)
    fields: dict[str, ExtractedField] = Field(default_factory=dict)
    items: list[dict[str, Any]] = Field(default_factory=list, description="Табличні рядки (кампанії / позиції)")
    confidence: ConfidenceStateComponent = Field(default_factory=ConfidenceStateComponent)
    dag: RuleDAGComponent = Field(default_factory=RuleDAGComponent)
    audit: list[AuditTrailRecord] = Field(default_factory=list)
    decision: Decision | None = None
    error_origin: ErrorOrigin | None = Field(
        None, description="Висновок самокорекції: розбіжність через зчитування чи в самому документі")
    trust_score: float = 0.0
    total_seconds: float = 0.0

    def value(self, field_id: str, default: Any = None) -> Any:
        f = self.fields.get(field_id)
        return default if f is None or f.value is None else f.value
