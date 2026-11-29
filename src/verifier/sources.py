"""Зовнішні джерела (ERP + CRM компанії) у локальній SQLite-базі.

У реальній компанії ці таблиці синхронізуються з ERP-системою (договори, медіаплан,
реєстр актів і рахунків) та CRM-системою (реєстрації за каналом і міткою кампанії utm_source).
Тут вони наповнюються скриптом seed і оновлюються самим модулем після кожного рішення.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS company (edrpou TEXT PRIMARY KEY, name TEXT);
CREATE TABLE IF NOT EXISTS counterparties (edrpou TEXT PRIMARY KEY, name TEXT, vat_payer INTEGER);
CREATE TABLE IF NOT EXISTS contracts (
    number TEXT PRIMARY KEY, counterparty_edrpou TEXT, subject TEXT,
    valid_from TEXT, valid_to TEXT, agency_fee_rate REAL, iban TEXT);
CREATE TABLE IF NOT EXISTS mediaplan (
    period TEXT, platform TEXT, budget REAL, currency TEXT, PRIMARY KEY (period, platform));
CREATE TABLE IF NOT EXISTS crm_registrations (
    id INTEGER PRIMARY KEY, registered_at TEXT, channel TEXT, utm_source TEXT, utm_campaign TEXT, paid INTEGER);
CREATE TABLE IF NOT EXISTS fx_rates (date TEXT, currency TEXT, rate REAL, PRIMARY KEY (date, currency));
CREATE TABLE IF NOT EXISTS registry (
    doc_number TEXT, doc_type TEXT, counterparty_edrpou TEXT, platform TEXT, period TEXT,
    total_with_vat REAL, status TEXT, basis_act TEXT, doc_id TEXT, updated_at TEXT,
    PRIMARY KEY (doc_type, doc_number));
CREATE TABLE IF NOT EXISTS platform_reports (
    platform TEXT, period TEXT, currency TEXT, impressions INTEGER, clicks INTEGER,
    conversions INTEGER, spend REAL, doc_id TEXT, PRIMARY KEY (platform, period));
CREATE TABLE IF NOT EXISTS documents (
    doc_id TEXT PRIMARY KEY, doc_type TEXT, source_file TEXT, source_email TEXT, file_sha256 TEXT,
    received_at TEXT, decision TEXT, trust_score REAL, max_tier INTEGER, cost_usd REAL,
    seconds REAL, summary TEXT, entity_json TEXT);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, doc_id TEXT, stage TEXT, message TEXT);
"""


class Sources:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.conn() as c:
            c.executescript(SCHEMA)

    def reset(self) -> None:
        """Видалити всі таблиці й створити їх заново за поточною схемою."""
        with self.conn() as c:
            for (name,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                                     ).fetchall():
                c.execute(f'DROP TABLE "{name}"')
            c.executescript(SCHEMA)

    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.db_path, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()

    def one(self, sql: str, *args: Any) -> dict[str, Any] | None:
        with self.conn() as c:
            r = c.execute(sql, args).fetchone()
            return dict(r) if r else None

    def all(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        with self.conn() as c:
            return [dict(r) for r in c.execute(sql, args).fetchall()]

    def exec(self, sql: str, *args: Any) -> None:
        with self.conn() as c:
            c.execute(sql, args)

    # --- зовнішні джерела (множини S_k для теоретико-множинної перевірки) ---
    def company_edrpou(self) -> str | None:
        r = self.one("SELECT edrpou FROM company LIMIT 1")
        return r["edrpou"] if r else None

    def counterparty_set(self) -> set[str]:
        return {r["edrpou"] for r in self.all("SELECT edrpou FROM counterparties")}

    def contract(self, number: str) -> dict[str, Any] | None:
        return self.one("SELECT * FROM contracts WHERE number=?", number)

    def budget(self, period: str, platform: str) -> dict[str, Any] | None:
        return self.one("SELECT * FROM mediaplan WHERE period=? AND platform=?", period, platform)

    def crm_count(self, platform: str, period: str) -> int:
        r = self.one(
            "SELECT COUNT(*) AS n FROM crm_registrations WHERE utm_source=? AND substr(registered_at,1,7)=?",
            platform, period)
        return int(r["n"]) if r else 0

    def crm_channel(self, platform: str) -> str | None:
        """Канал CRM (як Original source у HubSpot: paid search / paid social), до якого належить майданчик."""
        r = self.one("SELECT channel FROM crm_registrations WHERE utm_source=? LIMIT 1", platform)
        return r["channel"] if r else None

    def fx_rate(self, date: str, currency: str) -> float | None:
        r = self.one("SELECT rate FROM fx_rates WHERE currency=? AND date<=? ORDER BY date DESC LIMIT 1",
                     currency, date)
        return float(r["rate"]) if r else None

    def platform_report(self, platform: str, period: str) -> dict[str, Any] | None:
        return self.one("SELECT * FROM platform_reports WHERE platform=? AND period=?", platform, period)

    def registry_doc(self, doc_type: str, number: str) -> dict[str, Any] | None:
        return self.one("SELECT * FROM registry WHERE doc_type=? AND doc_number=?", doc_type, number)

    def invoices_for_act(self, act_number: str) -> list[dict[str, Any]]:
        return self.all("SELECT * FROM registry WHERE doc_type='invoice' AND basis_act=?", act_number)

    # --- запис результатів ---
    def log_event(self, ts: str, doc_id: str, stage: str, message: str) -> None:
        self.exec("INSERT INTO events (ts, doc_id, stage, message) VALUES (?,?,?,?)", ts, doc_id, stage, message)

    def save_document(self, row: dict[str, Any]) -> None:
        cols = ",".join(row)
        qs = ",".join("?" for _ in row)
        self.exec(f"INSERT OR REPLACE INTO documents ({cols}) VALUES ({qs})", *row.values())

    def upsert_registry(self, row: dict[str, Any]) -> None:
        cols = ",".join(row)
        qs = ",".join("?" for _ in row)
        self.exec(f"INSERT OR REPLACE INTO registry ({cols}) VALUES ({qs})", *row.values())

    def upsert_platform_report(self, row: dict[str, Any]) -> None:
        cols = ",".join(row)
        qs = ",".join("?" for _ in row)
        self.exec(f"INSERT OR REPLACE INTO platform_reports ({cols}) VALUES ({qs})", *row.values())
