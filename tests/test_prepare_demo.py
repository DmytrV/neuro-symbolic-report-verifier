"""Підготовка демо однією командою: однаковий стартовий стан перед кожним прогоном."""
from __future__ import annotations

from pathlib import Path

from factories import act_fields, invoice_fields, report_fields
from fake_llm import FakeLLM

from verifier import demo_data as d
from verifier.cascade import CascadeRoutingSystem
from verifier.demo import prepare_demo
from verifier.sources import Sources


def scripted() -> FakeLLM:
    r, v = d.ACTS["reddit"], d.ACTS["reddit_fee12"]
    return FakeLLM({
        0: [report_fields("google"), report_fields("meta"), report_fields("reddit"),
            act_fields(v), act_fields(r), invoice_fields(r, "РАХ-2611-03", iban=d.FAKE_IBAN)],
        2: [{"fields": {"agency_fee": v.fee, "media_spend": v.media_spend}},
            {"fields": {"executor_iban": d.FAKE_IBAN}}],
    })


def state(src: Sources) -> dict:
    docs = {r["source_file"]: r["decision"] for r in src.all("SELECT source_file, decision FROM documents")}
    reg = {r["doc_number"]: r["status"] for r in src.all("SELECT doc_number, status FROM registry")}
    return {"docs": docs, "registry": reg}


def test_prepare_demo_reaches_the_agreed_starting_state(tmp_path: Path):
    src = Sources(tmp_path / "db.sqlite")
    summary = prepare_demo(CascadeRoutingSystem(scripted(), src), tmp_path / "data", tmp_path / "out")
    s = state(src)
    assert s["docs"] == {
        "google_ads_campaigns_2026-11.csv": "APPROVED",
        "meta_ads_raw_2026-11.xlsx": "NEEDS_REVIEW",
        "reddit_ads_report_2026-11.csv": "APPROVED",
        "Акт_АКТ-2611-04_Reddit_комісія12.pdf": "REJECTED",
        "Акт_АКТ-2611-03_Reddit.pdf": "APPROVED",
        "Рахунок_РАХ-2611-03_Reddit.pdf": "REJECTED",
    }
    assert "АКТ-2611-01" not in s["registry"] and "АКТ-2611-02" not in s["registry"]   # живі листи не чіпаємо
    assert len(summary) == 6
    assert (tmp_path / "data" / "mail_attachments" / "Акт_АКТ-2611-01_Google.pdf").exists()


def test_prepare_demo_is_idempotent(tmp_path: Path):
    src = Sources(tmp_path / "db.sqlite")
    prepare_demo(CascadeRoutingSystem(scripted(), src), tmp_path / "data", tmp_path / "out")
    first = state(src)
    prepare_demo(CascadeRoutingSystem(scripted(), src), tmp_path / "data", tmp_path / "out")
    assert state(src) == first
    assert len(list((tmp_path / "out").iterdir())) == 6
