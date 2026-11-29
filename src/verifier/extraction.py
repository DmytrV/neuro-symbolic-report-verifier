"""Схеми полів і промпти для зчитування документів моделлю (Pydantic-схема -> JSON Schema).

Модель отримує текстовий шар і/або зображення сторінок і повертає JSON строго за схемою:
  {"doc_type": ..., "fields": {...}, "items": [...]}
Різні майданчики називають один показник по-різному (Cost / Amount spent / Spend) — модель
зводить їх до канонічних назв полів, а детермінований граф правил потім перевіряє значення.
"""
from __future__ import annotations

import re
from typing import Any

from .models import DocType

FIELD_LABELS: dict[DocType, dict[str, str]] = {
    DocType.PLATFORM_REPORT: {
        "platform": "Майданчик (google / meta / reddit)",
        "account_name": "Рекламний акаунт",
        "period_start": "Початок періоду (YYYY-MM-DD)",
        "period_end": "Кінець періоду (YYYY-MM-DD)",
        "currency": "Валюта (UAH / USD / EUR / GBP)",
        "total_impressions": "Разом покази",
        "total_clicks": "Разом кліки",
        "total_conversions": "Разом конверсії (реєстрації)",
        "total_spend": "Разом витрати",
    },
    DocType.ACT: {
        "act_number": "Номер акта",
        "act_date": "Дата акта (YYYY-MM-DD)",
        "period_start": "Початок звітного періоду (YYYY-MM-DD)",
        "period_end": "Кінець звітного періоду (YYYY-MM-DD)",
        "platform": "Майданчик (google / meta / reddit)",
        "executor_name": "Агенція (виконавець)",
        "executor_edrpou": "ЄДРПОУ агенції",
        "customer_name": "Замовник",
        "customer_edrpou": "ЄДРПОУ замовника",
        "contract_number": "Номер договору",
        "media_spend_orig": "Сума витрат в ІНОЗЕМНІЙ валюті (USD/EUR/GBP), лише якщо в акті прямо надруковано суму у валюті й курс НБУ; для актів лише в гривні — null",
        "orig_currency": "Код іноземної валюти (USD/EUR/GBP), лише якщо в акті є сума у валюті; інакше null",
        "fx_rate": "Курс НБУ, лише якщо надрукований в акті; інакше null",
        "media_spend": "Витрати на рекламу, грн",
        "agency_fee": "Винагорода агенції, грн",
        "total_net": "Разом без ПДВ, грн",
        "vat": "ПДВ, грн",
        "total_with_vat": "Разом з ПДВ, грн",
    },
    DocType.INVOICE: {
        "invoice_number": "Номер рахунку",
        "invoice_date": "Дата рахунку (YYYY-MM-DD)",
        "executor_name": "Агенція (виконавець)",
        "executor_edrpou": "ЄДРПОУ агенції",
        "executor_iban": "IBAN агенції",
        "customer_name": "Платник",
        "customer_edrpou": "ЄДРПОУ платника",
        "contract_number": "Номер договору",
        "act_number": "Номер акта-підстави",
        "media_spend": "Витрати на рекламу, грн",
        "agency_fee": "Винагорода агенції, грн",
        "total_net": "Разом без ПДВ, грн",
        "vat": "ПДВ, грн",
        "total_with_vat": "Всього до сплати, грн",
    },
}

# Поля, яких у документі законно може не бути (решта обов'язкові: якщо не зчитано — S_conf = 0)
OPTIONAL: dict[DocType, set[str]] = {
    DocType.PLATFORM_REPORT: {"account_name", "total_impressions", "total_clicks", "total_conversions", "total_spend"},
    DocType.ACT: {"media_spend_orig", "orig_currency", "fx_rate"},
    DocType.INVOICE: set(),
}

NUMERIC = {
    "total_impressions", "total_clicks", "total_conversions", "total_spend", "media_spend_orig", "fx_rate",
    "media_spend", "agency_fee", "total_net", "vat", "total_with_vat",
}

ITEM_SCHEMA: dict[DocType, dict[str, Any]] = {
    DocType.PLATFORM_REPORT: {
        "type": "object",
        "properties": {"campaign_name": {"type": "string"}, "impressions": {"type": ["number", "null"]},
                       "clicks": {"type": ["number", "null"]}, "conversions": {"type": ["number", "null"]},
                       "spend": {"type": "number"}},
        "required": ["campaign_name", "impressions", "clicks", "conversions", "spend"],
    },
    DocType.ACT: {
        "type": "object",
        "properties": {"description": {"type": "string"}, "amount": {"type": "number"}},
        "required": ["description", "amount"],
    },
}
ITEM_SCHEMA[DocType.INVOICE] = ITEM_SCHEMA[DocType.ACT]


def schema_for(doc_type: DocType, only: list[str] | None = None, with_items: bool = True) -> dict[str, Any]:
    keys = only or list(FIELD_LABELS[doc_type])
    props = {}
    for k in keys:
        t = "number" if k in NUMERIC else "string"
        props[k] = {"type": [t, "null"], "description": FIELD_LABELS[doc_type][k]}
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"fields": {"type": "object", "properties": props, "required": keys}},
        "required": ["fields"],
    }
    if with_items:
        schema["properties"]["items"] = {"type": "array", "items": ITEM_SCHEMA[doc_type]}
        schema["required"].append("items")
    return schema


CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {"doc_type": {"type": "string", "enum": [d.value for d in DocType]}},
    "required": ["doc_type"],
}

SYSTEM = (
    "Ти — модуль зчитування фінансових і маркетингових документів. Повертай лише JSON за схемою. "
    "Числа пиши без пробілів і символів валют, десятковий роздільник — крапка (45200.00). "
    "Дати — у форматі YYYY-MM-DD. Якщо поля в документі немає — null. Нічого не обчислюй і не виправляй: "
    "переписуй рівно те, що надруковано, навіть якщо підозрюєш помилку."
)

ITEM_HINT = {
    DocType.PLATFORM_REPORT: (
        "items — кожна кампанія окремим рядком (рядок «Total/Разом» у items не включай). "
        "Зведи назви показників до канонічних: Impr./Impressions -> impressions; Clicks/Link clicks -> clicks; "
        "Conversions/Results/Total Results/Sign ups -> conversions; Cost/Amount spent (GBP)/Amount Spent (GBP)/"
        "Spend -> spend. Якщо стовпця в звіті немає (наприклад, показів чи кліків), пиши null, а не 0. "
        "total_* — значення з рядка підсумку, якщо він є у файлі, інакше null. "
        "currency — код валюти (£ або «(GBP)» у назві стовпця — GBP). "
        "platform: google, meta або reddit. Якщо майданчик чи період не вказано у вмісті, візьми їх із назви файлу."
    ),
    DocType.ACT: "items — рядки таблиці акта (найменування послуги і сума без ПДВ). platform: google, meta або reddit.",
    DocType.INVOICE: "items — рядки таблиці рахунку (найменування і сума без ПДВ).",
}


def extraction_prompt(doc_type: DocType, text_layer: str, file_name: str = "") -> str:
    parts = [f"Тип документа: {doc_type.value}. Зчитай усі поля за схемою. {ITEM_HINT[doc_type]}"]
    if file_name and doc_type == DocType.PLATFORM_REPORT:   # період і майданчик часто є лише в назві вивантаження
        parts.append(f"Назва файлу: {file_name}")            # (в актах назва файлу лише плутає номери документів)
    if text_layer.strip():
        parts.append("Текстовий шар документа (може бути неповним; головне джерело — зображення, якщо воно є):\n"
                     + text_layer[:60000])
    return "\n\n".join(parts)


def reread_prompt(doc_type: DocType, field_ids: list[str], error_tokens: list[str], text_layer: str,
                  current: dict[str, Any]) -> str:
    """Структурований токен діагностики F_err(t) — жорстке обмеження для перечитування."""
    lines = [
        (f"Тип документа: {doc_type.value}. Попередня модель зчитала ці поля з низькою впевненістю "
        f"або вони порушують контрольні співвідношення. Уважно перечитай З ОРИГІНАЛУ лише поля: {', '.join(field_ids)}."),
        f"Попередні значення: {current}",
    ]
    if error_tokens:
        lines.append("Діагностика графа правил (НЕ підганяй значення під правило — перепиши, що надруковано):\n"
                     + "\n".join(error_tokens))
    if text_layer.strip():
        lines.append("Текстовий шар:\n" + text_layer[:60000])
    return "\n\n".join(lines)


ITEM_NUMERIC = {"impressions", "clicks", "conversions", "spend", "amount"}


def to_number(v: Any) -> float | None:
    """Число з тексту, як його пишуть у звітах: "$1,141.50", "1 968,15", "25 214,40", "12.69%"."""
    if v is None or isinstance(v, (int, float)):
        return None if v is None else float(v)
    s = "".join(ch for ch in str(v) if ch.isdigit() or ch in ",.-")
    if not any(ch.isdigit() for ch in s):
        return None
    if "," in s and "." in s:  # останній із роздільників — десятковий
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(dec, ".")
    elif "," in s:  # "1,141" — тисячі; "1968,15" — десяткова кома
        s = s.replace(",", "") if len(s.rsplit(",", 1)[1]) == 3 else s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def coerce_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: (to_number(v) if k in ITEM_NUMERIC else v) for k, v in it.items()} for it in items]


# Латинські літери, що виглядають як кириличні: модель може прочитати «АКТ» як «AKT».
LOOKALIKE = str.maketrans("ABCEHKMOPTXaceopx", "АВСЕНКМОРТХасеорх")
CURRENCY_SYMBOLS = {"£": "GBP", "$": "USD", "€": "EUR", "₴": "UAH", "грн": "UAH"}
DOC_NUMBERS = {"act_number", "invoice_number", "contract_number"}


def confidence_fields(fields: dict[str, Any], doc_type: DocType) -> list[Any]:
    """Поля, що впливають на впевненість: зчитані та обов'язкові незчитані (S_conf = 0)."""
    return [f for f in fields.values() if f.value is not None or f.field_id not in OPTIONAL[doc_type]]


def canon_doc_number(v: str) -> str:
    """Номер документа в канонічному вигляді: кирилиця замість латинських двійників, без пробілів."""
    v = re.split(r"\s+(?:від|from|dated)\s+", v.strip(), maxsplit=1, flags=re.IGNORECASE)[0]  # «№ … від 15.01.2026»
    return v.lstrip("№").strip().replace(" ", "").translate(LOOKALIKE)


def coerce(doc_type: DocType, fields: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in fields.items():
        if k in NUMERIC:
            v = to_number(v)
        if k in DOC_NUMBERS and isinstance(v, str):
            v = canon_doc_number(v)
        if k in {"executor_edrpou", "customer_edrpou"} and v is not None:
            v = "".join(ch for ch in str(v) if ch.isdigit())
        if k in {"currency", "orig_currency"} and isinstance(v, str):
            v = CURRENCY_SYMBOLS.get(v.strip(), v.strip().upper())
        if k == "platform" and isinstance(v, str):
            v = v.strip().lower()
            for p in ("google", "meta", "reddit"):
                if p in v or (p == "meta" and "facebook" in v):
                    v = p
        out[k] = v
    return out
