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


@pytest.mark.parametrize("view", ["Огляд", "Документи", "Деталі документа", "Витрати на ШІ"])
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
