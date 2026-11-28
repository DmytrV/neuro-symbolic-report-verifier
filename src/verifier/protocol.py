"""Протокол перевірки: зрозумілий людині HTML (для відповіді на лист і папки output)."""
from __future__ import annotations

import html

from .fmt import money
from .llm import TIERS
from .models import DOC_TYPE_UA, ERROR_ORIGIN_UA, Decision, ReportEntity, decision_label

COLORS = {
    Decision.APPROVED: ("#0f7a3d", "#e6f4ea"),
    Decision.READY_TO_PAY: ("#0f7a3d", "#e6f4ea"),
    Decision.NEEDS_REVIEW: ("#8a5a00", "#fff4e0"),
    Decision.REJECTED: ("#b3261e", "#fce8e6"),
}


def _fmt(v: object) -> str:
    if isinstance(v, float):
        return money(v)
    return html.escape("—" if v is None else str(v))


def summary_line(e: ReportEntity) -> str:
    dec = decision_label(e.decision, e.doc_type)
    probs = [r.message for r in e.dag.critical_failures] or [r.message for r in e.dag.warnings]
    return f"{DOC_TYPE_UA[e.doc_type]} {e.value('act_number') or e.value('invoice_number') or e.value('platform') or ''}: " \
           f"{dec}" + (f" — {probs[0]}" if probs else "")


def render_protocol(e: ReportEntity) -> str:
    fg, bg = COLORS[e.decision] if e.decision else ("#333", "#eee")
    label = decision_label(e.decision, e.doc_type)
    title = f"{DOC_TYPE_UA[e.doc_type]} — {label}"
    problems = e.dag.critical_failures + e.dag.warnings
    rows_rules = "".join(
        f"<tr><td>{r.rule_id}</td><td>{html.escape(r.name)}</td><td>{r.category}</td>"
        f"<td style='color:{'#0f7a3d' if r.passed else ('#b3261e' if r.severity.value == 'critical' else '#8a5a00')}'>"
        f"{'—' if r.skipped else ('✓' if r.passed else ('✗' if r.severity.value == 'critical' else '!'))}</td>"
        f"<td>{html.escape(r.message or ('пропущено' if r.skipped else ''))}</td></tr>"
        for r in e.dag.results)
    rows_fields = "".join(
        f"<tr><td>{html.escape(f.label)}</td><td><b>{_fmt(f.value)}</b></td>"
        f"<td>{f.confidence:.3f}</td><td>Tier {f.tier} · {html.escape(TIERS[f.tier].title)}</td></tr>"
        for f in e.fields.values() if f.value is not None)
    rows_calls = "".join(
        f"<tr><td>Tier {c.tier}</td><td>{html.escape(c.model)}</td><td>{html.escape(c.purpose)}</td>"
        f"<td>{c.seconds:.1f} с</td><td>${c.cost_usd:.5f}</td></tr>" for c in e.confidence.calls)
    prob_html = "".join(f"<li>{html.escape(r.message)}</li>" for r in problems) or "<li>Розбіжностей не виявлено.</li>"
    if e.error_origin:
        prob_html += f"<li><b>Висновок самокорекції:</b> {html.escape(ERROR_ORIGIN_UA[e.error_origin])}</li>"
    last_hash = e.audit[-1].hash if e.audit else ""
    return f"""<!doctype html><html lang="uk"><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>body{{font-family:-apple-system,Segoe UI,Arial,sans-serif;color:#1d1d1f;max-width:860px;margin:24px auto;padding:0 16px;line-height:1.45}}
h1{{font-size:22px;margin:0 0 6px}} .badge{{display:inline-block;padding:6px 12px;border-radius:8px;font-weight:700;color:{fg};background:{bg}}}
table{{border-collapse:collapse;width:100%;margin:8px 0 18px;font-size:14px}} th,td{{border-bottom:1px solid #e5e5ea;padding:6px 8px;text-align:left;vertical-align:top}}
th{{color:#6e6e73;font-weight:600}} .muted{{color:#6e6e73;font-size:13px}} code{{font-size:12px}}</style></head><body>
<p class="muted">Протокол автоматичної верифікації · документ {html.escape(e.source_file)} · отримано {e.received_at}</p>
<h1>{html.escape(DOC_TYPE_UA[e.doc_type])}</h1>
<p><span class="badge">{label}</span>
&nbsp; Індекс довіри Score = <b>{e.trust_score:.1f}</b> · найвищий рівень каскаду: Tier {e.confidence.max_tier}
· вартість моделей ${e.confidence.cost_usd:.4f} · час {e.total_seconds:.1f} с</p>
<h2>Висновок</h2><ul>{prob_html}</ul>
<h2>Перевірені правила</h2><table><tr><th>ID</th><th>Правило</th><th>Тип</th><th></th><th>Деталі</th></tr>{rows_rules}</table>
<h2>Зчитані поля</h2><table><tr><th>Поле</th><th>Значення</th><th>Впевненість</th><th>Ким зчитано</th></tr>{rows_fields}</table>
<h2>Виклики моделей</h2><table><tr><th>Рівень</th><th>Модель</th><th>Мета</th><th>Час</th><th>Вартість</th></tr>{rows_calls}</table>
<p class="muted">Журнал аудиту: {len(e.audit)} записів, ланцюжок SHA-256, останній хеш <code>{last_hash[:32]}…</code></p>
</body></html>"""
