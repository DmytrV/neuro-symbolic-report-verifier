"""Фабрики відповідей вигаданої моделі для демо-документів (спільні для всіх тестів)."""
from __future__ import annotations

from fake_llm import FakeLLM

from verifier import demo_data as d
from verifier.cascade import CascadeRoutingSystem
from verifier.models import DocType
from verifier.pipeline import process_file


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


def scripted_prepare_demo() -> FakeLLM:
    r, v = d.ACTS["reddit"], d.ACTS["reddit_fee12"]
    return FakeLLM({
        0: [report_fields("google"), report_fields("meta"), report_fields("reddit"),
            act_fields(v), act_fields(r), invoice_fields(r, "РАХ-2611-03", iban=d.FAKE_IBAN)],
        2: [{"fields": {"agency_fee": v.fee, "media_spend": v.media_spend}},
            {"fields": {"executor_iban": d.FAKE_IBAN}}],
    })
