"""Димовий тест дашборда: усі розділи відкриваються на демо-базі без помилок."""
from __future__ import annotations

from pathlib import Path

import pytest
from factories import act_fields, ingest_reports
from fake_llm import FakeLLM
from streamlit.testing.v1 import AppTest

import verifier.dashboard as dashboard_module
from verifier import demo_data as d
from verifier.cascade import CascadeRoutingSystem
from verifier.pipeline import process_file
from verifier.sources import Sources


@pytest.fixture()
def demo_db(tmp_path: Path, monkeypatch) -> Path:
    db = tmp_path / "db.sqlite"
    src = Sources(db)
    d.seed_sources(src)
    ingest_reports(src, tmp_path, d.write_reports(tmp_path / "reports"))
    docs = d.write_documents(tmp_path / "docs")
    spec = d.ACTS["meta"]
    llm = FakeLLM({0: [act_fields(spec)], 2: [{"fields": {"media_spend": spec.media_spend, "media_spend_orig": spec.media_spend_orig}}]})
    from verifier.models import DocType
    process_file(CascadeRoutingSystem(llm, src), docs["act_meta_scan"], tmp_path / "out", doc_type=DocType.ACT)
    monkeypatch.setenv("VERIFIER_DB", str(db))
    monkeypatch.setenv("DASHBOARD_REFRESH", "60s")
    return db


@pytest.mark.parametrize("view", ["Огляд", "Зовнішні джерела", "Документи", "Деталі документа", "Витрати на ШІ"])
def test_every_dashboard_view_renders(demo_db, view):
    at = AppTest.from_file(dashboard_module.__file__, default_timeout=30).run()
    at.radio[0].set_value(view).run()
    assert not at.exception, at.exception
    text = " ".join(m.value for m in at.markdown) + " ".join(str(df.value) for df in at.dataframe)
    if view == "Огляд":
        assert "Meta Ads" in text and "ПОТРЕБУЄ УВАГИ" in text
    if view == "Документи":
        assert "ВІДХИЛЕНО" in text


def test_dashboard_on_empty_database(tmp_path, monkeypatch):
    monkeypatch.setenv("VERIFIER_DB", str(tmp_path / "empty.sqlite"))
    at = AppTest.from_file(dashboard_module.__file__, default_timeout=30).run()
    assert not at.exception


def _text(at: AppTest) -> str:
    return (" ".join(m.value for m in at.markdown) + " " + " ".join(str(df.value.to_dict()) for df in at.dataframe)
            + " " + " ".join(c.value for c in [*at.caption, *at.subheader, *at.info]))


def test_external_sources_view_shows_what_documents_are_checked_against(demo_db):
    """Комісія має бачити, з чим саме звіряються документи: договір (ставка, IBAN), медіаплан, CRM, курс НБУ."""
    at = AppTest.from_file(dashboard_module.__file__, default_timeout=30).run()
    at.radio[0].set_value("Зовнішні джерела").run()
    assert not at.exception, at.exception
    text = _text(at)
    for expected in ["ДОГ-2026/017-МК", "10 %", d.CONTRACT_IBAN, "ТОВ «Діджитал Хвиля»",
                     "медіаплан", "CRM", "paid social", "55.62", "Реєстр"]:
        assert expected in text, expected
    assert "a10" in text and "i7" in text  # які правила беруть ставку й IBAN з договору


def test_overview_names_the_contract_terms(demo_db):
    at = AppTest.from_file(dashboard_module.__file__, default_timeout=30).run()
    text = _text(at)
    assert "ДОГ-2026/017-МК" in text and "10 %" in text


def test_rule_table_shows_document_value_against_source_value(demo_db):
    at = AppTest.from_file(dashboard_module.__file__, default_timeout=30).run()
    at.radio[0].set_value("Деталі документа").run()
    at.selectbox[0].set_value(next(o for o in at.selectbox[0].options if "Meta" in o and ".pdf" in o)).run()
    rules = next(df.value for df in at.dataframe if "Правило" in df.value.columns)
    assert {"У документі", "Очікується", "Джерело"} <= set(rules.columns)
    a8 = rules[rules["ID"] == "a8"].iloc[0]
    assert "звіт майданчика" in a8["Джерело"]
