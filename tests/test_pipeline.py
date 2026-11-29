from __future__ import annotations

from pathlib import Path

import pytest
from factories import act_fields, ingest_reports, invoice_fields, report_fields
from fake_llm import FakeLLM

from verifier import audit
from verifier import demo_data as d
from verifier.cascade import CascadeRoutingSystem
from verifier.confidence import metrics_by_path
from verifier.models import Decision, DocType
from verifier.pipeline import process_file
from verifier.rules import RULESETS, topo_sort
from verifier.sources import Sources


# ----------------------------------------------------------------------------- фікстури
@pytest.fixture()
def env(tmp_path: Path):
    src = Sources(tmp_path / "db.sqlite")
    d.seed_sources(src)
    reports = d.write_reports(tmp_path / "reports")
    docs = d.write_documents(tmp_path / "docs")
    return src, tmp_path, reports, docs


# ----------------------------------------------------------------------------- одиничні
def test_confidence_drops_for_uncertain_value():
    text = '{"fields": {"a": 100.0, "b": "XYZ"}}'
    from fake_llm import tokens_for
    m = metrics_by_path(text, tokens_for(text, {"100.0": -0.7}))
    assert m["fields.a"]["confidence"] < 0.6
    assert m["fields.b"]["confidence"] > 0.99


def test_rule_graphs_are_acyclic():
    for make in RULESETS.values():
        order = topo_sort(make())
        assert len(order) == len(set(order))


def test_audit_chain_detects_tampering(env):
    src, tmp, reports, _ = env
    e = ingest_reports(src, tmp, reports)[0]
    assert audit.verify_chain(e.audit)
    e.audit[2].details["value"] = "підробка"
    assert not audit.verify_chain(e.audit)


# ----------------------------------------------------------------------------- сценарій демо
def test_reports_ingested_meta_flagged_by_crm(env):
    src, tmp, reports, _ = env
    g, m, r = ingest_reports(src, tmp, reports)
    assert g.decision == Decision.APPROVED
    assert r.decision == Decision.APPROVED
    assert m.decision == Decision.NEEDS_REVIEW
    assert [w.rule_id for w in m.dag.warnings] == ["r5"]
    assert src.platform_report("meta", "2026-11")["spend"] == 4423.0
    assert src.platform_report("meta", "2026-11")["currency"] == "GBP"
    r5 = next(w for w in m.dag.warnings if w.rule_id == "r5")
    assert r5.actual == 332 and r5.expected == 212 and "paid social" in r5.message


# ----------------------------------------------------------------------------- нові звіти (GBP, рідний формат)
def test_native_reports_keep_the_source_totals():
    rows = {p: d.report_rows(p) for p in ("google", "meta", "reddit")}
    assert {p: d.report_spend(p) for p in rows} == {"google": 23815.13, "meta": 4423.00, "reddit": 3499.82}
    assert {p: sum(r[3] for r in rs) for p, rs in rows.items()} == {"google": 437, "meta": 332, "reddit": 48}
    assert sum(r[2] for r in rows["google"]) == 11521
    assert all(r[1] is None for r in rows["google"]) and all(r[2] is None for r in rows["meta"])


def test_pound_amounts_with_thousands_separators_are_parsed():
    from verifier.extraction import to_number
    assert to_number("£6,941.13") == 6941.13
    assert to_number("£765.77") == 765.77
    assert to_number("6,547") == 6547


def test_currency_symbol_is_normalised_to_code():
    from verifier.extraction import coerce
    assert coerce(DocType.PLATFORM_REPORT, {"currency": "£"})["currency"] == "GBP"
    assert coerce(DocType.PLATFORM_REPORT, {"currency": "gbp"})["currency"] == "GBP"
    assert coerce(DocType.ACT, {"orig_currency": "£"})["orig_currency"] == "GBP"


def test_report_prompt_carries_the_file_name(env):
    src, tmp, reports, _ = env      # період і майданчик Google і Reddit видно лише з назви файлу
    llm = FakeLLM({0: [report_fields("google")]})
    process_file(CascadeRoutingSystem(llm, src), reports[0], tmp / "out", doc_type=DocType.PLATFORM_REPORT)
    assert "google_ads_campaigns_2026-11-01_2026-11-29.csv" in llm.prompts[0]


def test_invoice_prompt_does_not_carry_the_file_name(env):
    src, tmp, reports, docs = env    # «Рахунок_РАХ-2611-01…» у промпті модель плутала з номером акта-підстави
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["google"]
    llm = FakeLLM({0: [act_fields(spec), invoice_fields(spec, "РАХ-2611-01")]})
    cas = CascadeRoutingSystem(llm, src)
    process_file(cas, docs["act_google"], tmp / "out")
    process_file(cas, docs["invoice_google"], tmp / "out")
    assert all("Рахунок_РАХ" not in p and "Акт_АКТ" not in p for p in llm.prompts)


def test_missing_impressions_or_clicks_columns_are_not_violations(env):
    src, tmp, reports, _ = env
    g, m, _ = ingest_reports(src, tmp, reports)
    for rep in (g, m):
        r1 = next(r for r in rep.dag.results if r.rule_id == "r1")
        assert r1.skipped and r1.passed
    assert src.platform_report("google", "2026-11")["impressions"] is None
    assert src.platform_report("meta", "2026-11")["clicks"] is None
    assert src.platform_report("reddit", "2026-11")["impressions"] == 268160


def test_crm_channels_are_hubspot_style(env):
    src = env[0]
    assert src.crm_channel("google") == "paid search"
    assert src.crm_channel("meta") == src.crm_channel("reddit") == "paid social"
    assert src.crm_count("meta", "2026-11") == 212


def test_acts_are_in_hryvnia_at_the_nbu_pound_rate():
    g, m = d.ACTS["google"], d.ACTS["meta"]
    assert (g.orig_currency, g.fx_rate, g.media_spend_orig) == ("GBP", 55.62, 23815.13)
    assert g.media_spend == round(23815.13 * 55.62, 2)
    assert round(m.media_spend - round(4423.00 * 55.62, 2), 2) == 3000.00
    assert d.ACTS["reddit_fee12"].fee == round(d.ACTS["reddit"].media_spend * 0.12, 2)


def test_google_act_then_invoice(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    llm = FakeLLM({0: [act_fields(d.ACTS["google"]), invoice_fields(d.ACTS["google"], "РАХ-2611-01")]})
    cas = CascadeRoutingSystem(llm, src)
    act, out = process_file(cas, docs["act_google"], tmp / "out")
    assert act.decision == Decision.APPROVED, [r.message for r in act.dag.critical_failures]
    assert act.confidence.max_tier == 0
    assert (out / "protocol.html").exists() and (out / "audit.jsonl").exists()
    inv, _ = process_file(cas, docs["invoice_google"], tmp / "out")
    assert inv.doc_type == DocType.INVOICE
    assert inv.decision == Decision.READY_TO_PAY, [r.message for r in inv.dag.critical_failures]
    # той самий рахунок ще раз під іншим номером — подвійна оплата
    llm.script[0].append(invoice_fields(d.ACTS["google"], "РАХ-2611-01-2"))
    llm.script[2] = [{"fields": {"act_number": d.ACTS["google"].number}}]   # Tier 2 підтверджує номер акта
    dup, _ = process_file(cas, docs["invoice_google"], tmp / "out")
    assert dup.decision == Decision.REJECTED
    assert "i10" in [r.rule_id for r in dup.dag.critical_failures]


def test_meta_act_overbilled_is_rejected_after_tier2_confirms(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["meta"]
    confirm = {"fields": {"media_spend": spec.media_spend, "media_spend_orig": spec.media_spend_orig,
                          "fx_rate": spec.fx_rate}}
    llm = FakeLLM({0: [act_fields(spec)], 2: [confirm]})
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_meta_scan"], tmp / "out", doc_type=DocType.ACT)
    assert act.decision == Decision.REJECTED
    assert [c[0] for c in llm.calls] == [0, 2]
    a8 = next(r for r in act.dag.results if r.rule_id == "a8")
    assert not a8.passed and a8.delta == 3000.0 and "3 000,00" in a8.message      # у гривні, за курсом НБУ
    assert act.error_origin == "document"
    assert any(r.event == "self_correction" and r.details["origin"] == "document" for r in act.audit)
    assert src.registry_doc("act", spec.number)["status"] == "REJECTED"


def test_tier2_fixes_misread_value(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["google"]
    misread = act_fields(spec, media_spend=158050.0)           # модель «не так» зчитала одну цифру
    llm = FakeLLM({0: [misread], 2: [{"fields": {"media_spend": spec.media_spend, "agency_fee": spec.fee}}]},
                  low={"158050.0": -0.9})
    act, out = process_file(CascadeRoutingSystem(llm, src), docs["act_google"], tmp / "out")
    assert act.decision == Decision.APPROVED
    assert act.fields["media_spend"].history[0]["value"] == 158050.0
    assert act.fields["media_spend"].tier == 2
    assert act.error_origin == "reading"
    assert "помилка зчитування" in (out / "protocol.html").read_text()


def test_medium_confidence_goes_to_tier1(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["google"]
    llm = FakeLLM({0: [act_fields(spec)], 1: [{"fields": {"contract_number": d.CONTRACT["number"]}}]},
                  low={d.CONTRACT["number"]: -0.12})
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_google"], tmp / "out")
    assert [c[0] for c in llm.calls] == [0, 1]
    assert act.decision == Decision.APPROVED


def test_invoice_with_substituted_iban_rejected(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["reddit"]
    llm = FakeLLM({0: [act_fields(spec), invoice_fields(spec, "РАХ-2611-03", iban=d.FAKE_IBAN)],
                   2: [{"fields": {"executor_iban": d.FAKE_IBAN}}]})
    cas = CascadeRoutingSystem(llm, src)
    act, _ = process_file(cas, docs["act_reddit"], tmp / "out")
    assert act.decision == Decision.APPROVED, [r.message for r in act.dag.critical_failures]
    inv, _ = process_file(cas, docs["invoice_reddit_fake_iban"], tmp / "out")
    assert inv.decision == Decision.REJECTED
    assert "i7" in [r.rule_id for r in inv.dag.critical_failures]


def test_invoice_for_rejected_act_is_blocked(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["meta"]
    llm = FakeLLM({0: [act_fields(spec), invoice_fields(spec, "РАХ-2611-02")],
                   2: [{"fields": {"media_spend": spec.media_spend, "media_spend_orig": spec.media_spend_orig}},
                       {"fields": {"act_number": spec.number, "total_with_vat": spec.total}}]})
    cas = CascadeRoutingSystem(llm, src)
    process_file(cas, docs["act_meta_scan"], tmp / "out", doc_type=DocType.ACT)
    inv, _ = process_file(cas, docs["invoice_google"], tmp / "out", doc_type=DocType.INVOICE)
    assert inv.decision == Decision.REJECTED
    assert "i8" in [r.rule_id for r in inv.dag.critical_failures]


def test_network_failure_gives_readable_error_and_records_nothing(env):
    import httpx

    from verifier.llm import ModelCallError
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)

    class Down(FakeLLM):
        def complete(self, *a, **k):
            raise httpx.ConnectError("Name or service not known")

    with pytest.raises(ModelCallError) as err:
        process_file(CascadeRoutingSystem(Down({}), src), docs["act_google"], tmp / "out")
    assert "Tier 0" in str(err.value) and "DeepSeek" in str(err.value)
    assert src.registry_doc("act", d.ACTS["google"].number) is None


def test_agency_fee_above_contract_rate_is_rejected(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["google"]
    fee = round(spec.media_spend * 0.12, 2)
    net = round(spec.media_spend + fee, 2)
    vat = round(net * 0.2, 2)
    bad = act_fields(spec, agency_fee=fee, total_net=net, vat=vat, total_with_vat=round(net + vat, 2))
    bad["items"][1]["amount"] = fee
    llm = FakeLLM({0: [bad], 2: [{"fields": {"agency_fee": fee, "media_spend": spec.media_spend}}]})
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_google"], tmp / "out")
    assert act.decision == Decision.REJECTED
    assert [r.rule_id for r in act.dag.critical_failures] == ["a10"]


def test_crm_threshold_is_configurable(env):
    src, tmp, reports, _ = env
    llm = FakeLLM({0: [report_fields("meta")]})
    cas = CascadeRoutingSystem(llm, src, crm_threshold=0.40)
    rep, _ = process_file(cas, reports[1], tmp / "out", doc_type=DocType.PLATFORM_REPORT)
    assert rep.decision == Decision.APPROVED


def test_accepted_report_protocol_says_accepted(env):
    src, tmp, reports, _ = env
    llm = FakeLLM({0: [report_fields("google")]})
    _rep, out = process_file(CascadeRoutingSystem(llm, src), reports[0], tmp / "out",
                            doc_type=DocType.PLATFORM_REPORT)
    html = (out / "protocol.html").read_text()
    assert "ПРИЙНЯТО" in html and "ЗАТВЕРДЖЕНО" not in html


def test_numbers_written_as_text_are_understood(env):
    src, tmp, reports, _ = env
    rep = report_fields("reddit")
    for it in rep["items"]:
        it["spend"] = f"£{it['spend']:,.2f}"           # "£2,312.49" — як у звіті Google
        it["impressions"] = f"{it['impressions']:,.0f}".replace(",", " ")
    rep["fields"]["total_spend"] = "3 499,82"
    llm = FakeLLM({0: [rep]})
    out, _ = process_file(CascadeRoutingSystem(llm, src), reports[2], tmp / "out", doc_type=DocType.PLATFORM_REPORT)
    assert out.decision == Decision.APPROVED, [r.message for r in out.dag.critical_failures]
    assert src.platform_report("reddit", "2026-11")["spend"] == 3499.82


def test_scan_without_text_layer_is_classified_by_tier0(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["meta"]
    llm = FakeLLM({0: [{"doc_type": "act"}, act_fields(spec)],
                   2: [{"fields": {"media_spend": spec.media_spend, "media_spend_orig": spec.media_spend_orig}}]})
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_meta_scan"], tmp / "out")
    assert act.doc_type == DocType.ACT and act.decision == Decision.REJECTED


def test_corrected_invoice_after_rejected_one_is_not_double_payment(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["reddit"]
    llm = FakeLLM({0: [act_fields(spec), invoice_fields(spec, "РАХ-2611-03", iban=d.FAKE_IBAN),
                       invoice_fields(spec, "РАХ-2611-03-1")],
                   2: [{"fields": {"executor_iban": d.FAKE_IBAN}}]})
    cas = CascadeRoutingSystem(llm, src)
    process_file(cas, docs["act_reddit"], tmp / "out")
    bad, _ = process_file(cas, docs["invoice_reddit_fake_iban"], tmp / "out")
    assert bad.decision == Decision.REJECTED
    good, _ = process_file(cas, docs["invoice_reddit_fake_iban"], tmp / "out")
    assert good.decision == Decision.READY_TO_PAY, [r.message for r in good.dag.critical_failures]


def test_foreign_currency_act_without_rate_is_not_silently_accepted(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["reddit"]
    llm = FakeLLM({0: [act_fields(spec, fx_rate=None)], 2: [{"fields": {"fx_rate": None, "media_spend_orig": spec.media_spend_orig, "media_spend": spec.media_spend}}]})
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_reddit"], tmp / "out")
    assert act.decision == Decision.REJECTED
    assert "a9" in [r.rule_id for r in act.dag.critical_failures]


def test_foreign_currency_act_rejected_when_rate_missing_in_registry(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    src.exec("DELETE FROM fx_rates")
    spec = d.ACTS["reddit"]
    llm = FakeLLM({0: [act_fields(spec)], 2: [{"fields": {"fx_rate": spec.fx_rate, "media_spend_orig": spec.media_spend_orig, "media_spend": spec.media_spend}}]})
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_reddit"], tmp / "out")
    assert "a9" in [r.rule_id for r in act.dag.critical_failures]


def test_invoice_with_inflated_agency_fee_is_rejected(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["google"]
    bad = invoice_fields(spec, "РАХ-2611-01")
    bad["fields"]["agency_fee"] = round(spec.media_spend * 0.12, 2)
    llm = FakeLLM({0: [act_fields(spec), bad], 2: [{"fields": {"agency_fee": bad["fields"]["agency_fee"], "media_spend": spec.media_spend}}]})
    cas = CascadeRoutingSystem(llm, src)
    process_file(cas, docs["act_google"], tmp / "out")
    inv, _ = process_file(cas, docs["invoice_google"], tmp / "out")
    assert inv.decision == Decision.REJECTED
    assert "i11" in [r.rule_id for r in inv.dag.critical_failures]


def test_missing_required_field_lowers_confidence_and_is_reread(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["google"]
    llm = FakeLLM({0: [act_fields(spec, executor_name=None)],
                   2: [{"fields": {"executor_name": d.AGENCY["name"]}}]})
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_google"], tmp / "out")
    assert [c[0] for c in llm.calls] == [0, 2]
    assert act.value("executor_name") == d.AGENCY["name"]
    assert act.decision == Decision.APPROVED


def test_seed_rebuilds_database_created_by_older_version(tmp_path):
    import sqlite3
    db = tmp_path / "old.sqlite"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE documents (doc_id TEXT PRIMARY KEY, doc_type TEXT)")   # стара схема
    src = Sources(db)
    d.seed_sources(src)
    llm = FakeLLM({0: [report_fields("google")]})
    rep, _ = process_file(CascadeRoutingSystem(llm, src), d.write_reports(tmp_path / "r")[0], tmp_path / "out",
                          doc_type=DocType.PLATFORM_REPORT)
    assert src.one("SELECT file_sha256 FROM documents WHERE doc_id=?", rep.doc_id)["file_sha256"]


def test_latin_lookalike_letters_in_document_numbers_are_normalised(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["google"]
    llm = FakeLLM({0: [act_fields(spec, act_number="AKT-2611-01", contract_number="ДОГ-2026/017-MK"),
                       invoice_fields(spec, "PAX-2611-01")]})
    for f in llm.script[0][1:]:
        f["fields"]["act_number"] = "AKT-2611-01"          # латиниця в номері акта-підстави
    cas = CascadeRoutingSystem(llm, src)
    act, _ = process_file(cas, docs["act_google"], tmp / "out")
    inv, _ = process_file(cas, docs["invoice_google"], tmp / "out")
    assert act.value("act_number") == "АКТ-2611-01"
    assert act.decision == Decision.APPROVED and inv.decision == Decision.READY_TO_PAY


def hryvnia_platform(src, spec):
    """Майданчик, що звітує в гривні (як Google до переходу на фунти): звіт і медіаплан у UAH."""
    src.exec("UPDATE platform_reports SET currency='UAH', spend=? WHERE platform=?", spec.media_spend, spec.platform)
    src.exec("UPDATE mediaplan SET currency='UAH', budget=? WHERE platform=?", spec.media_spend * 1.02, spec.platform)


def test_spurious_foreign_amount_on_hryvnia_act_does_not_trigger_escalation(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["google"]
    hryvnia_platform(src, spec)
    llm = FakeLLM({0: [act_fields(spec, media_spend_orig=spec.media_spend, orig_currency=None,
                                  fx_rate=None)]})   # модель вписала зайве поле
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_google"], tmp / "out")
    assert act.decision == Decision.APPROVED
    assert [c[0] for c in llm.calls] == [0]


def test_reread_that_does_not_change_the_violation_stops_after_one_iteration(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["meta"]
    llm = FakeLLM({0: [act_fields(spec, executor_name=None)],          # Tier 0 ще й пропустив назву агенції
                   2: [{"fields": {"executor_name": d.AGENCY["name"], "media_spend": spec.media_spend}},
                       {"fields": {"executor_name": d.AGENCY["name"], "media_spend": spec.media_spend}}]})
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_meta_scan"], tmp / "out", doc_type=DocType.ACT)
    assert act.decision == Decision.REJECTED and act.error_origin == "document"
    assert [c[0] for c in llm.calls] == [0, 2]


def test_contract_number_read_together_with_its_date_is_understood(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["google"]
    llm = FakeLLM({0: [act_fields(spec, contract_number="ДОГ-2026/017-МК від 15.01.2026")]})
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_google"], tmp / "out")
    assert act.value("contract_number") == d.CONTRACT["number"]
    assert act.decision == Decision.APPROVED and [c[0] for c in llm.calls] == [0]


def test_media_plan_limit_uses_hryvnia_amount_for_hryvnia_platform(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["google"]
    hryvnia_platform(src, spec)
    llm = FakeLLM({0: [act_fields(spec, media_spend_orig=999999.0, orig_currency=None,
                                  fx_rate=None)]})   # вигадана «сума у валюті»
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_google"], tmp / "out")
    assert act.decision == Decision.APPROVED, [r.message for r in act.dag.warnings]


def test_every_external_source_is_named_and_mapped_to_its_rules():
    from verifier.rules import EXTERNAL_SOURCES, rules_using
    assert "a10" in rules_using("ext:contracts") and "i7" in rules_using("ext:contracts")
    assert "r5" in rules_using("ext:crm")
    from verifier.rules import RULESETS
    used = {i for make in RULESETS.values() for r in make() for i in r.inputs if i.startswith("ext:")}
    assert used == set(EXTERNAL_SOURCES)  # кожне джерело в графі має назву для дашборда, і навпаки
    assert "a11" in rules_using("ext:platform_reports")  # валюту для медіаплану визначає звіт майданчика
