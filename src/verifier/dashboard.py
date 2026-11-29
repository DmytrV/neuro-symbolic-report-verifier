"""Живий дашборд модуля: `uv run verifier dashboard` (Streamlit, оновлюється сам кожні 3 с).

Читає ту саму базу, у яку пише конвеєр: зведення по майданчиках, документи з рішеннями,
деталі документа (поля, граф правил, журнал аудиту) і витрати на моделі по рівнях каскаду.
"""
from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from verifier.audit import EVENT_UA
from verifier.cascade import TAU_HIGH, TAU_LOW
from verifier.extraction import confidence_fields
from verifier.fmt import money
from verifier.llm import TIERS
from verifier.models import (
    DOC_TYPE_UA,
    Decision,
    DocType,
    ReportEntity,
    Severity,
    decision_label,
)
from verifier.rules import rules_using, sources_of
from verifier.sources import Sources

DB = Path(os.getenv("VERIFIER_DB", "data/db/verifier.sqlite"))
REFRESH = os.getenv("DASHBOARD_REFRESH", "3s")
GREEN, RED, AMBER, GREY = "#10B981", "#EF4444", "#F59E0B", "#94A3B8"
TIER_COLORS = {0: "#10B981", 1: "#F59E0B", 2: "#8B5CF6"}
PLATFORMS = {"google": "Google Ads", "meta": "Meta Ads", "reddit": "Reddit Ads"}

st.set_page_config(page_title="Верифікація звітності", page_icon="✅", layout="wide")


def load() -> tuple[Sources, list[dict], list[ReportEntity]]:
    src = Sources(DB)
    rows = src.all("SELECT * FROM documents ORDER BY received_at DESC, doc_id DESC")
    entities = [ReportEntity.model_validate_json(r["entity_json"]) for r in rows if r["entity_json"]]
    return src, rows, entities


def decision_badge(row: dict) -> str:
    if not row["decision"]:
        return "⚠️ ЗБІЙ"
    icon = {"APPROVED": "✅", "READY_TO_PAY": "💳", "NEEDS_REVIEW": "🟡", "REJECTED": "⛔"}[row["decision"]]
    return f"{icon} {decision_label(Decision(row['decision']), DocType(row['doc_type']))}"


def pct(rate: float | None) -> str:
    return "—" if rate is None else f"{rate * 100:g} %".replace(".", ",")


# ----------------------------------------------------------------------------- огляд
def overview(src: Sources, rows: list[dict]) -> None:
    reports = {r["platform"]: r for r in src.all(
        "SELECT p.*, d.decision FROM platform_reports p LEFT JOIN documents d ON d.doc_id = p.doc_id")}
    # останній за часом акт по кожному майданчику
    acts = {r["platform"]: r for r in src.all("SELECT * FROM registry WHERE doc_type='act' ORDER BY updated_at")}
    c = st.columns(4)
    c[0].metric("Документів перевірено", len(rows))
    c[1].metric("Відхилено", sum(r["decision"] == "REJECTED" for r in rows))
    c[2].metric("Витрати на моделі ШІ", f"${sum(r['cost_usd'] or 0 for r in rows):.4f}")
    c[3].metric("Ескалацій на Tier 2", sum((r["max_tier"] or 0) == 2 for r in rows))

    k = src.one("SELECT c.*, p.name AS agency FROM contracts c LEFT JOIN counterparties p "
                "ON p.edrpou = c.counterparty_edrpou ORDER BY valid_to DESC LIMIT 1")
    if k:
        st.info(f"**З чим звіряємо:** договір **{k['number']}** з {k['agency']} — винагорода агенції "
                f"**{pct(k['agency_fee_rate'])}** від витрат на рекламу, IBAN {k['iban']} · "
                "медіаплан · реєстрації в CRM · курс НБУ · реєстр актів і рахунків. "
                "Усе це — у розділі «Зовнішні джерела».")

    st.subheader("Зведення по майданчиках — лише перевірені цифри")
    table = []
    for p, title in PLATFORMS.items():
        rep = reports.get(p)
        crm = src.crm_count(p, rep["period"]) if rep else 0
        act = acts.get(p)
        table.append({
            "Майданчик": title,
            "Звіт майданчика": (decision_label(Decision(rep["decision"]), DocType.PLATFORM_REPORT)
                                if rep and rep["decision"] else "ще не надходив"),
            "Витрати (звіт)": f"{money(rep['spend'])} {rep['currency']}" if rep else "—",
            "Кліки": rep["clicks"] if rep else None,
            "Реєстрації (майданчик)": rep["conversions"] if rep else None,
            "Реєстрації (CRM)": crm if rep else None,
            "Розбіжність з CRM": f"{abs(rep['conversions'] - crm) / max(rep['conversions'], 1):.0%}" if rep else "—",
            "Акт агенції": (f"{act['doc_number']} · {decision_label(Decision(act['status']), DocType.ACT)}"
                            if act else "ще не надходив"),
        })
    st.dataframe(pd.DataFrame(table), hide_index=True, use_container_width=True)


# ----------------------------------------------------------------------------- зовнішні джерела
def used_by(ext: str) -> str:
    return "Використовують правила: " + ", ".join(rules_using(ext))


def external_sources(src: Sources) -> None:
    st.caption("Незалежні дані, з якими граф правил звіряє кожен документ. Модель ШІ лише зчитує документ — "
               "рішення ухвалюють правила на основі цих джерел.")

    st.subheader("ERP · договір з агенцією")
    contracts = src.all("SELECT c.*, p.name AS agency FROM contracts c "
                        "LEFT JOIN counterparties p ON p.edrpou = c.counterparty_edrpou")
    st.dataframe(pd.DataFrame([{
        "Договір": k["number"], "Агенція": k["agency"], "ЄДРПОУ": k["counterparty_edrpou"], "Предмет": k["subject"],
        "Діє": f"{k['valid_from']} — {k['valid_to']}", "Винагорода агенції": pct(k["agency_fee_rate"]),
        "IBAN агенції": k["iban"]} for k in contracts]), hide_index=True, use_container_width=True)
    st.caption(used_by("ext:contracts") + " — чинність договору, винагорода = ставка × витрати (a10), "
               "IBAN рахунку = IBAN договору (i7).")

    c = st.columns(2)
    with c[0]:
        st.subheader("ERP · медіаплан")
        st.dataframe(pd.DataFrame([{"Період": m["period"], "Майданчик": PLATFORMS.get(m["platform"], m["platform"]),
                                    "Бюджет": f"{money(m['budget'])} {m['currency']}"}
                                   for m in src.all("SELECT * FROM mediaplan ORDER BY platform")]),
                     hide_index=True, use_container_width=True)
        st.caption(used_by("ext:mediaplan") + " — витрати ≤ бюджет + 5 %.")
    with c[1]:
        st.subheader("CRM · реєстрації клієнтів")
        st.dataframe(pd.DataFrame([{"Канал CRM": r["channel"], "Майданчик (utm_source)": r["utm_source"],
                                    "Період": r["period"], "Реєстрацій": r["n"]} for r in src.all(
            "SELECT channel, utm_source, substr(registered_at,1,7) AS period, COUNT(*) AS n "
            "FROM crm_registrations GROUP BY 1, 2, 3 ORDER BY 1, 2")]), hide_index=True, use_container_width=True)
        st.caption(used_by("ext:crm") + " — реєстрації майданчика ≈ CRM, допустима розбіжність 25 %.")

    c = st.columns(2)
    with c[0]:
        st.subheader("НБУ · офіційний курс")
        st.dataframe(pd.DataFrame([{"Валюта": r["currency"], "Курс, грн": money(r["rate"]),
                                    "Період": f"{r['first']} — {r['last']}"} for r in src.all(
            "SELECT currency, rate, MIN(date) AS first, MAX(date) AS last FROM fx_rates GROUP BY 1, 2")]),
            hide_index=True, use_container_width=True)
        st.caption(used_by("ext:fx") + " — перерахунок валюти звіту в гривні акта.")
    with c[1]:
        st.subheader("ERP · довідник контрагентів")
        company = src.one("SELECT * FROM company LIMIT 1")
        st.dataframe(pd.DataFrame(
            ([{"Хто": "замовник (ми)", "Назва": company["name"], "ЄДРПОУ": company["edrpou"]}] if company else [])
            + [{"Хто": "контрагент", "Назва": p["name"], "ЄДРПОУ": p["edrpou"]}
               for p in src.all("SELECT * FROM counterparties")]), hide_index=True, use_container_width=True)
        st.caption(used_by("ext:counterparties") + ", " + ", ".join(rules_using("ext:company"))
                   + " — виконавець відомий, замовник — саме ми.")

    st.subheader("ERP · реєстр актів і рахунків")
    reg = src.all("SELECT * FROM registry ORDER BY updated_at")
    if reg:
        st.dataframe(pd.DataFrame([{"Документ": r["doc_number"], "Тип": DOC_TYPE_UA[DocType(r["doc_type"])],
                                    "Майданчик": PLATFORMS.get(r["platform"] or "", r["platform"] or "—"),
                                    "Сума з ПДВ": money(r["total_with_vat"]) if r["total_with_vat"] else "—",
                                    "Підстава": r["basis_act"] or "", "Статус": decision_label(
                                        Decision(r["status"]), DocType(r["doc_type"])) if r["status"] else "—"}
                                   for r in reg]), hide_index=True, use_container_width=True)
    else:
        st.info("Реєстр поки порожній — він наповнюється перевіреними актами й рахунками.")
    st.caption(used_by("ext:registry") + " — акт не подано двічі, рахунок відповідає затвердженому акту, не оплачено двічі.")


# ----------------------------------------------------------------------------- документи
def documents(rows: list[dict]) -> None:
    if not rows:
        st.info("Документів ще немає. Поставте мітку «На перевірку» на лист або запустіть `verifier verify`.")
        return
    df = pd.DataFrame([{
        "Отримано": r["received_at"].replace("T", " "),
        "Документ": r["source_file"],
        "Тип": DOC_TYPE_UA[DocType(r["doc_type"])],
        "Рішення": decision_badge(r),
        "Tier": f"Tier {r['max_tier']}",
        "Score": r["trust_score"],
        "Вартість, $": r["cost_usd"],
        "Час, с": r["seconds"],
        "Підсумок": r["summary"],
    } for r in rows])
    st.dataframe(df, hide_index=True, use_container_width=True,
                 column_config={"Score": st.column_config.ProgressColumn("Score", min_value=0, max_value=100,
                                                                         format="%.1f"),
                                "Вартість, $": st.column_config.NumberColumn(format="%.5f")})


# ----------------------------------------------------------------------------- деталі
def rule_graph_dot(e: ReportEntity) -> str:
    lines = ['digraph G { rankdir=LR; bgcolor="transparent"; node [fontname="Arial", fontsize=10];']
    inputs: set[str] = set()
    for r in e.dag.results:
        color = GREY if r.skipped else GREEN if r.passed else (RED if r.severity == Severity.CRITICAL else AMBER)
        label = f"{r.rule_id}\\n{r.name[:34]}"
        lines.append(f'"{r.rule_id}" [shape=box, style="rounded,filled", fillcolor="{color}", fontcolor="white", '
                     f'label="{label}"];')
        for i in r.inputs:
            src = i.replace("items.", "рядки.")
            if src not in inputs:
                shape = "cylinder" if src.startswith("ext:") else "ellipse"
                lines.append(f'"{src}" [shape={shape}, style=filled, fillcolor="#E2E8F0"];')
                inputs.add(src)
            lines.append(f'"{src}" -> "{r.rule_id}";')
    lines.append("}")
    return "\n".join(lines)


def show(v: object) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return money(v)
    return str(v)


def details(entities: list[ReportEntity]) -> None:
    if not entities:
        st.info("Документів ще немає.")
        return
    names = {f"{e.received_at[11:19]} · {e.source_file} · {e.doc_id[-6:]}": e for e in entities}
    if st.session_state.get("doc") not in names:  # перший показ або документ зник — беремо найновіший
        st.session_state["doc"] = next(iter(names))
    e = names[st.selectbox("Документ", list(names), key="doc")]
    c = st.columns(4)
    c[0].metric("Рішення", decision_label(e.decision, e.doc_type) if e.decision else "збій")
    c[1].metric("Score", f"{e.trust_score:.1f}")
    c[2].metric("S_doc (мін. впевненість)", f"{e.confidence.s_doc:.3f}")
    c[3].metric("Найвищий рівень", f"Tier {e.confidence.max_tier}")

    st.markdown("**Зчитані поля** — впевненість S_conf і модель, що дала остаточне значення")
    # зчитані поля + обов'язкові незчитані (S_conf = 0): саме через них документ міг піти на Tier 2
    fields = confidence_fields(e.fields, e.doc_type)
    fig = go.Figure(go.Bar(
        x=[f.confidence for f in fields], y=[f.label for f in fields], orientation="h",
        marker_color=[GREEN if f.confidence >= TAU_HIGH else AMBER if f.confidence >= TAU_LOW else RED
                      for f in fields],
        text=[f"{'не зчитано' if f.value is None else f.value} · {TIERS[f.tier].title}" for f in fields],
        textposition="auto",
        hovertemplate="%{y}<br>S_conf = %{x:.3f}<extra></extra>"))
    fig.add_vline(x=TAU_HIGH, line_dash="dash", line_color=GREEN)
    fig.add_vline(x=TAU_LOW, line_dash="dash", line_color=RED)
    fig.update_layout(height=max(260, 24 * len(fields)), margin={"l": 10, "r": 10, "t": 10, "b": 10},
                      xaxis={"range": [0, 1.01], "title": "S_conf"}, yaxis={"autorange": "reversed"})
    st.plotly_chart(fig, use_container_width=True)

    st.markdown("**Граф правил G = (F, D, C, W)** — 🟩 виконано · 🟥 критичне порушення · 🟨 попередження · ⬜ пропущено")
    st.graphviz_chart(rule_graph_dot(e), use_container_width=True)
    st.dataframe(pd.DataFrame([{"ID": r.rule_id, "Правило": r.name,
                                "Результат": "—" if r.skipped else ("✓" if r.passed else "✗"),
                                "У документі": show(r.actual), "Очікується": show(r.expected),
                                "Джерело": sources_of(r.inputs), "Формула": r.formula,
                                "Деталі": r.message} for r in e.dag.results]),
                 hide_index=True, use_container_width=True)

    st.markdown(f"**Журнал аудиту** — {len(e.audit)} записів, кожен зчеплений з попереднім через SHA-256")
    st.dataframe(pd.DataFrame([{"#": a.seq, "Час": a.ts[11:23], "Подія": EVENT_UA.get(a.event, a.event), "Хто": a.actor,
                                "prev_hash": a.prev_hash[:16] + "…", "hash": a.hash[:16] + "…"} for a in e.audit]),
                 hide_index=True, use_container_width=True, height=280)


# ----------------------------------------------------------------------------- витрати
def costs(entities: list[ReportEntity]) -> None:
    calls = [c for e in entities for c in e.confidence.calls]
    if not calls:
        st.info("Викликів моделей ще не було.")
        return
    df = pd.DataFrame([{"Tier": f"Tier {c.tier} · {TIERS[c.tier].title}", "tier": c.tier, "$": c.cost_usd,
                        "с": c.seconds} for c in calls])
    agg = df.groupby(["tier", "Tier"]).agg(викликів=("$", "size"), вартість=("$", "sum"), час=("с", "sum")).reset_index()
    c = st.columns(2)
    fig = go.Figure(go.Bar(x=agg["Tier"], y=agg["вартість"], marker_color=[TIER_COLORS[t] for t in agg["tier"]],
                           text=[f"${v:.4f}" for v in agg["вартість"]], textposition="outside"))
    fig.update_layout(title="Вартість по рівнях каскаду, $", height=330, margin={"l": 10, "r": 10, "t": 40, "b": 10})
    c[0].plotly_chart(fig, use_container_width=True)
    fig2 = go.Figure(go.Pie(labels=agg["Tier"], values=agg["викликів"], hole=0.55,
                            marker_colors=[TIER_COLORS[t] for t in agg["tier"]]))
    fig2.update_layout(title="Скільки викликів на кожному рівні", height=330, margin={"l": 10, "r": 10, "t": 40, "b": 10})
    c[1].plotly_chart(fig2, use_container_width=True)
    st.caption("Дорога модель вмикається лише там, де дешева засумнівалася або порушено правило — звідси економія каскаду.")


st.title("Нейро-символьна верифікація звітності")
st.caption("Прототип на реальних моделях · каскад " + " → ".join(t.title for t in TIERS.values()))
view = st.radio("Розділ", ["Огляд", "Зовнішні джерела", "Документи", "Деталі документа", "Витрати на ШІ"], horizontal=True,
                label_visibility="collapsed")


@st.fragment(run_every=REFRESH)
def live() -> None:
    src, rows, entities = load()
    if view == "Огляд":
        overview(src, rows)
        documents(rows[:5])
    elif view == "Зовнішні джерела":
        external_sources(src)
    elif view == "Документи":
        documents(rows)
    elif view == "Деталі документа":
        details(entities)
    else:
        costs(entities)


live()
