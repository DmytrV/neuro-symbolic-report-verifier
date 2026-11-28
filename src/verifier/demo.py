"""Підготовка демо: однаковий стартовий стан перед кожним прогоном (тікет 05).

1. Обнулити базу й папки результатів, наповнити зовнішні джерела (ERP/CRM), згенерувати документи.
2. Завантажити звіти Google, Meta, Reddit тим самим конвеєром (Meta — ПОТРЕБУЄ УВАГИ через CRM).
3. Заздалегідь прогнати Reddit: акт із винагородою агенції 12 % (ВІДХИЛЕНО), правильний акт (ЗАТВЕРДЖЕНО),
   рахунок із підміненим IBAN (ВІДХИЛЕНО).
Живі листи демо (акт і рахунок Google, акт Meta) лишаються неопрацьованими.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from . import demo_data
from .cascade import CascadeRoutingSystem
from .models import DocType, ReportEntity
from .pipeline import process_file

PREPARED = [  # (ключ документа, примусовий тип або None)
    ("report_google", DocType.PLATFORM_REPORT),
    ("report_meta", DocType.PLATFORM_REPORT),
    ("report_reddit", DocType.PLATFORM_REPORT),
    ("act_reddit_fee12", None),
    ("act_reddit", None),
    ("invoice_reddit_fake_iban", None),
]


def prepare_demo(cascade: CascadeRoutingSystem, data_dir: Path, out_root: Path) -> list[ReportEntity]:
    for folder in (out_root, data_dir / "inbox"):
        shutil.rmtree(folder, ignore_errors=True)
    demo_data.seed_sources(cascade.sources)
    reports = demo_data.write_reports(data_dir / "reports")
    files: dict[str, Path] = {"report_google": reports[0], "report_meta": reports[1], "report_reddit": reports[2],
                              **demo_data.write_documents(data_dir / "mail_attachments")}
    return [process_file(cascade, files[key], out_root, doc_type=doc_type)[0] for key, doc_type in PREPARED]
