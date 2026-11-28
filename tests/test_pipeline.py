from __future__ import annotations

from pathlib import Path

import pytest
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


def act_fields(spec: d.ActSpec, **over):
    f = {"act_number": spec.number, "act_date": spec.date, "period_start": "2026-11-01", "period_end": "2026-11-30",
         "platform": spec.platform, "executor_name": d.AGENCY["name"], "executor_edrpou": d.AGENCY["edrpou"],
         "customer_name": d.COMPANY["name"], "customer_edrpou": d.COMPANY["edrpou"],
         "contract_number": d.CONTRACT["number"], "media_spend_orig": spec.media_spend_orig,
         "orig_currency": spec.orig_currency, "fx_rate": spec.fx_rate, "media_spend": spec.media_spend,
         "agency_fee": spec.fee, "total_net": spec.net, "vat": spec.vat, "total_with_vat": spec.total}
    f.update(over)
    return {"fields": f, "items": [{"description": "Розміщення реклами", "amount": spec.media_spend},
                                   {"description": "Агентська винагорода", "amount": spec.fee}]}


def invoice_fields(spec: d.ActSpec, number: str, iban: str = d.CONTRACT["iban"]):
    return {"fields": {"invoice_number": number, "invoice_date": "2026-12-02", "executor_name": d.AGENCY["name"],
                       "executor_edrpou": d.AGENCY["edrpou"], "executor_iban": iban,
                       "customer_name": d.COMPANY["name"], "customer_edrpou": d.COMPANY["edrpou"],
                       "contract_number": d.CONTRACT["number"], "act_number": spec.number,
                       "media_spend": spec.media_spend, "agency_fee": spec.fee, "total_net": spec.net,
                       "vat": spec.vat, "total_with_vat": spec.total},
            "items": [{"description": "Витрати на рекламу", "amount": spec.media_spend},
                      {"description": "Винагорода", "amount": spec.fee}]}


def report_fields(platform: str):
    if platform == "google":
        rows, cur = [(g[0], g[1], g[2], g[3], g[4]) for g in d.GOOGLE], "UAH"
        totals = True
    elif platform == "meta":
        rows, cur, totals = [(m[0], m[2], m[3], m[4], m[5]) for m in d.META], "UAH", False
    else:
        rows, cur, totals = [(r[0], r[1], r[2], r[3], r[4]) for r in d.REDDIT], "USD", True
    items = [{"campaign_name": n, "impressions": i, "clicks": c, "conversions": v, "spend": s} for n, i, c, v, s in rows]
    f = {"platform": platform, "account_name": "acc", "period_start": "2026-11-01", "period_end": "2026-11-30",
         "currency": cur, "total_impressions": None, "total_clicks": None, "total_conversions": None,
         "total_spend": None}
    if totals:
        f.update(total_impressions=sum(r[1] for r in rows), total_clicks=sum(r[2] for r in rows),
                 total_conversions=sum(r[3] for r in rows), total_spend=round(sum(r[4] for r in rows), 2))
    return {"fields": f, "items": items}


def ingest_reports(src, tmp, reports):
    llm = FakeLLM({0: [report_fields("google"), report_fields("meta"), report_fields("reddit")]})
    cas = CascadeRoutingSystem(llm, src)
    return [process_file(cas, p, tmp / "out", doc_type=DocType.PLATFORM_REPORT)[0] for p in reports]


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
    assert src.platform_report("meta", "2026-11")["spend"] == 146261.0


def test_google_act_then_invoice(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    llm = FakeLLM({0: [act_fields(d.ACTS["google"]), invoice_fields(d.ACTS["google"], "РАХ-1124-G")]})
    cas = CascadeRoutingSystem(llm, src)
    act, out = process_file(cas, docs["act_google"], tmp / "out")
    assert act.decision == Decision.APPROVED, [r.message for r in act.dag.critical_failures]
    assert act.confidence.max_tier == 0
    assert (out / "protocol.html").exists() and (out / "audit.jsonl").exists()
    inv, _ = process_file(cas, docs["invoice_google"], tmp / "out")
    assert inv.doc_type == DocType.INVOICE
    assert inv.decision == Decision.READY_TO_PAY, [r.message for r in inv.dag.critical_failures]
    # той самий рахунок ще раз під іншим номером — подвійна оплата
    llm.script[0].append(invoice_fields(d.ACTS["google"], "РАХ-1124-G-2"))
    llm.script[2] = [{"fields": {"act_number": d.ACTS["google"].number}}]   # Tier 2 підтверджує номер акта
    dup, _ = process_file(cas, docs["invoice_google"], tmp / "out")
    assert dup.decision == Decision.REJECTED
    assert "i10" in [r.rule_id for r in dup.dag.critical_failures]


def test_meta_act_overbilled_is_rejected_after_tier2_confirms(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["meta"]
    confirm = {"fields": {"media_spend": spec.media_spend, "media_spend_orig": None}}
    llm = FakeLLM({0: [act_fields(spec)], 2: [confirm]})
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_meta_scan"], tmp / "out", doc_type=DocType.ACT)
    assert act.decision == Decision.REJECTED
    assert [c[0] for c in llm.calls] == [0, 2]
    a8 = next(r for r in act.dag.results if r.rule_id == "a8")
    assert not a8.passed and a8.delta == 3000.0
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
    llm = FakeLLM({0: [act_fields(spec), invoice_fields(spec, "РАХ-1124-R", iban=d.FAKE_IBAN)],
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
    llm = FakeLLM({0: [act_fields(spec), invoice_fields(spec, "РАХ-1124-M")],
                   2: [{"fields": {"media_spend": spec.media_spend, "media_spend_orig": None}},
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
    rep, out = process_file(CascadeRoutingSystem(llm, src), reports[0], tmp / "out",
                            doc_type=DocType.PLATFORM_REPORT)
    html = (out / "protocol.html").read_text()
    assert "ПРИЙНЯТО" in html and "ЗАТВЕРДЖЕНО" not in html


def test_numbers_written_as_text_are_understood(env):
    src, tmp, reports, _ = env
    rep = report_fields("reddit")
    for it in rep["items"]:
        it["spend"] = f"${it['spend']:,.2f}"           # "$1,141.50" — як у звіті Reddit
        it["clicks"] = f"{it['clicks']:,}".replace(",", " ")
    rep["fields"]["total_spend"] = "1 968,15"
    llm = FakeLLM({0: [rep]})
    out, _ = process_file(CascadeRoutingSystem(llm, src), reports[2], tmp / "out", doc_type=DocType.PLATFORM_REPORT)
    assert out.decision == Decision.APPROVED, [r.message for r in out.dag.critical_failures]
    assert src.platform_report("reddit", "2026-11")["spend"] == 1968.15


def test_scan_without_text_layer_is_classified_by_tier0(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["meta"]
    llm = FakeLLM({0: [{"doc_type": "act"}, act_fields(spec)],
                   2: [{"fields": {"media_spend": spec.media_spend, "media_spend_orig": None}}]})
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_meta_scan"], tmp / "out")
    assert act.doc_type == DocType.ACT and act.decision == Decision.REJECTED


def test_corrected_invoice_after_rejected_one_is_not_double_payment(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["reddit"]
    llm = FakeLLM({0: [act_fields(spec), invoice_fields(spec, "РАХ-1124-R", iban=d.FAKE_IBAN),
                       invoice_fields(spec, "РАХ-1124-R-1")],
                   2: [{"fields": {"executor_iban": d.FAKE_IBAN}}]})
    cas = CascadeRoutingSystem(llm, src)
    process_file(cas, docs["act_reddit"], tmp / "out")
    bad, _ = process_file(cas, docs["invoice_reddit_fake_iban"], tmp / "out")
    assert bad.decision == Decision.REJECTED
    good, _ = process_file(cas, docs["invoice_reddit_fake_iban"], tmp / "out")
    assert good.decision == Decision.READY_TO_PAY, [r.message for r in good.dag.critical_failures]


def test_usd_act_without_rate_is_not_silently_accepted(env):
    src, tmp, reports, docs = env
    ingest_reports(src, tmp, reports)
    spec = d.ACTS["reddit"]
    llm = FakeLLM({0: [act_fields(spec, fx_rate=None)], 2: [{"fields": {"fx_rate": None, "media_spend_orig": spec.media_spend_orig, "media_spend": spec.media_spend}}]})
    act, _ = process_file(CascadeRoutingSystem(llm, src), docs["act_reddit"], tmp / "out")
    assert act.decision == Decision.REJECTED
    assert "a9" in [r.rule_id for r in act.dag.critical_failures]


def test_usd_act_rejected_when_rate_missing_in_registry(env):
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
    bad = invoice_fields(spec, "РАХ-1124-G")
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
