from __future__ import annotations

from pathlib import Path

import pytest
from factories import act_fields, report_fields
from fake_llm import FakeLLM

from verifier import cli
from verifier import demo_data as d


@pytest.fixture()
def workdir(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["seed"]) == 0
    assert cli.main(["gen"]) == 0
    return tmp_path


def run(argv, llm):
    return cli.main(argv, llm=llm)


def test_seed_and_gen_prepare_data(capsys, workdir):
    out = capsys.readouterr().out
    assert "Стрімлайф" in out
    assert (workdir / "data" / "reports" / "google_ads_campaigns_2026-11-01_2026-11-29.csv").exists()
    assert any((workdir / "data" / "mail_attachments").glob("*Google.pdf"))


def test_verify_prints_steps_and_writes_protocol(workdir, capsys):
    reports = sorted((workdir / "data" / "reports").iterdir())
    google = next(p for p in reports if p.name.startswith("google"))
    assert run(["verify", str(google), "--type", "platform_report"], FakeLLM({0: [report_fields("google")]})) == 0
    act = next((workdir / "data" / "mail_attachments").glob("*АКТ-2611-01*"))
    capsys.readouterr()
    assert run(["verify", str(act)], FakeLLM({0: [act_fields(d.ACTS["google"])]})) == 0
    out = capsys.readouterr().out
    for step in ("Розбір документа", "Акт виконаних робіт", "Tier 0", "S_doc", "Граф правил", "порядок Кана",
                 "Маршрут", "ЗАТВЕРДЖЕНО", "$"):
        assert step in out, step
    folders = list((workdir / "output").iterdir())
    assert len(folders) == 2
    assert all((f / "protocol.html").exists() and (f / "result.json").exists() and (f / "audit.jsonl").exists()
               for f in folders)
    assert "image_png_b64\": \"iVBOR" not in (folders[0] / "result.json").read_text()


def test_verify_without_key_explains_what_is_missing(workdir, capsys, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    act = next((workdir / "data" / "mail_attachments").glob("*АКТ-2611-01*"))
    assert cli.main(["verify", str(act)]) == 2
    assert "OPENROUTER_API_KEY" in capsys.readouterr().out


def test_network_failure_is_readable_and_logged_to_audit(workdir, capsys):
    import httpx

    class Down(FakeLLM):
        def complete(self, *a, **k):
            raise httpx.ConnectError("Name or service not known")

    act = next((workdir / "data" / "mail_attachments").glob("*АКТ-2611-01*"))
    capsys.readouterr()
    assert run(["verify", str(act)], Down({})) == 1
    out = capsys.readouterr().out
    assert "Збій моделі або мережі" in out and "Traceback" not in out
    folder = next((workdir / "output").iterdir())
    audit = (folder / "audit.jsonl").read_text()
    assert '"event":"model_error"' in audit.replace(" ", "") and "Name or service not known" in audit


def test_unsupported_file_gives_readable_message(workdir, capsys):
    bad = workdir / "звіт.docx"
    bad.write_bytes(b"x")
    assert run(["verify", str(bad)], FakeLLM({})) == 2
    out = capsys.readouterr().out
    assert "непідтримуваний формат" in out and "Traceback" not in out


def test_watch_without_mail_settings_explains(workdir, capsys, monkeypatch):
    monkeypatch.delenv("GMAIL_ADDRESS", raising=False)
    assert run(["watch", "--once"], FakeLLM({})) == 2
    assert "GMAIL_ADDRESS" in capsys.readouterr().out


def test_prepare_demo_command_prints_starting_state(workdir, capsys):
    from factories import scripted_prepare_demo as scripted
    capsys.readouterr()
    assert run(["prepare-demo"], scripted()) == 0
    out = capsys.readouterr().out
    assert "Стартовий стан демо" in out and "ПОТРЕБУЄ УВАГИ" in out and "ВІДХИЛЕНО" in out


def test_doctor_reports_each_missing_setting(workdir, capsys, monkeypatch):
    for k in ("OPENROUTER_API_KEY", "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "OPENROUTER_API_KEY" in out and "GMAIL_ADDRESS" in out
    assert "База ERP/CRM" in out and "✓" in out          # база після seed — на місці
