"""Граф правил G = (F, D, C, W) і теоретико-множинна перевірка (диплом, п. 2.1, 2.5).

  F — вершини-поля документа (і зовнішні вершини ext:* — дані з ERP/CRM);
  D — ребра залежностей «вхід -> правило»;
  C — предикати c_j (правила), кожен повертає 1/0 і нев'язку Δr_j;
  W — ваги критичності w_j (CRITICAL відхиляє документ, WARNING ставить прапорець).

Порядок обчислення визначається топологічним сортуванням (алгоритм Кана) за O(|F| + |D|).
"""
from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .fmt import money
from .models import Decision, DocType, ReportEntity, RuleCategory, RuleResult, Severity
from .sources import Sources

MONEY_EPS = 0.01
VAT_RATE = 0.20


@dataclass
class Outcome:
    passed: bool
    expected: Any = None
    actual: Any = None
    delta: float | None = None
    message: str = ""
    skipped: bool = False


@dataclass
class Rule:
    rule_id: str
    name: str
    category: RuleCategory
    severity: Severity
    weight: float
    inputs: list[str]
    formula: str
    check: Callable[[Ctx], Outcome]
    after: list[str] = field(default_factory=list)  # правила, результат яких потрібен раніше


@dataclass
class Ctx:
    e: ReportEntity
    src: Sources
    crm_threshold: float = 0.25

    def num(self, fid: str) -> float | None:
        v = self.e.value(fid)
        if v is None or v == "":
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def s(self, fid: str) -> str:
        v = self.e.value(fid)
        return "" if v is None else str(v).strip()

    @property
    def period(self) -> str:
        return self.s("period_start")[:7]

    @property
    def platform(self) -> str:
        return self.s("platform").lower()


def _money_eq(name: str, expected: float | None, actual: float | None, eps: float = MONEY_EPS) -> Outcome:
    if expected is None or actual is None:
        return Outcome(False, expected, actual, None, f"{name}: значення не зчитано", skipped=False)
    d = round(actual - expected, 2)
    ok = abs(d) <= eps
    return Outcome(ok, round(expected, 2), round(actual, 2), d,
                   "" if ok else f"{name}: очікується {money(expected)}, у документі {money(actual)} (Δ = {'+' if d > 0 else '−'}{money(abs(d))})")


def skip(msg: str) -> Outcome:
    return Outcome(True, message=msg, skipped=True)


# ---------------------------------------------------------------- правила звіту майданчика
def _report_rules() -> list[Rule]:
    def items(c: Ctx) -> list[dict[str, Any]]:
        return c.e.items

    def not_greater(small: str, big: str, text: str, missing: str) -> Callable[[Ctx], Outcome]:
        """small_i ≤ big_i по кампаніях; стовпця, якого немає у вивантаженні (None), не вигадуємо."""
        def chk(c: Ctx) -> Outcome:
            pairs = [i for i in items(c) if i.get(small) is not None and i.get(big) is not None]
            if not pairs:
                return skip(missing)
            bad = [i["campaign_name"] for i in pairs if float(i[small]) > float(i[big])]
            return Outcome(not bad, message="" if not bad else f"{text}: {', '.join(bad)}")
        return chk

    clicks_le_impr = not_greater("clicks", "impressions", "кліків більше, ніж показів",
                                 "у звіті немає показів або кліків — правило не застосовне")
    conv_le_clicks = not_greater("conversions", "clicks", "конверсій більше, ніж кліків",
                                 "у звіті немає кліків — правило не застосовне")

    def sum_metric(key: str, total: str, label: str) -> Callable[[Ctx], Outcome]:
        def chk(c: Ctx) -> Outcome:
            t = c.num(total)
            if t is None:
                return skip("у звіті майданчика немає рядка «Разом» — підсумок обчислено із рядків")
            s = sum(float(i.get(key) or 0) for i in items(c))
            eps = MONEY_EPS * max(1, len(items(c))) if key == "spend" else 0.5
            return _money_eq(label, s, t, eps)
        return chk

    def crm_match(c: Ctx) -> Outcome:
        reported = c.num("total_conversions")
        if reported is None:
            reported = sum(float(i.get("conversions") or 0) for i in items(c))
        crm = c.src.crm_count(c.platform, c.period)
        if reported == 0 and crm == 0:
            return skip("немає конверсій")
        diff = abs(reported - crm) / max(reported, 1)
        ok = diff <= c.crm_threshold
        channel = c.src.crm_channel(c.platform)
        where = f"у CRM ({channel} · {c.platform})" if channel else "у CRM"
        return Outcome(ok, crm, reported, round(diff * 100, 1),
                       "" if ok else f"майданчик звітує {reported:.0f} реєстрацій, {where} {crm} "
                                     f"(розбіжність {diff:.0%} > {c.crm_threshold:.0%}) — перевірити атрибуцію")

    def within_budget(c: Ctx) -> Outcome:
        b = c.src.budget(c.period, c.platform)
        spend = c.num("total_spend")
        if spend is None:
            spend = sum(float(i.get("spend") or 0) for i in items(c))
        if not b:
            return Outcome(False, None, spend, None, "у медіаплані немає ліміту на цей майданчик/місяць")
        ok = spend <= b["budget"] * 1.05
        return Outcome(ok, b["budget"], round(spend, 2), round(spend - b["budget"], 2),
                       "" if ok else f"витрати {money(spend)} перевищують ліміт медіаплану {money(b['budget'])} понад 5 %")

    return [
        Rule("r1", "Кліків не більше, ніж показів", "логіка", Severity.CRITICAL, 1.5,
             ["items.clicks", "items.impressions"], "clicks_i ≤ impressions_i", clicks_le_impr),
        Rule("r2", "Конверсій не більше, ніж кліків", "логіка", Severity.CRITICAL, 1.5,
             ["items.conversions", "items.clicks"], "conversions_i ≤ clicks_i", conv_le_clicks),
        Rule("r3", "Сума витрат кампаній = «Разом»", "арифметика", Severity.CRITICAL, 2.0,
             ["items.spend", "total_spend"], "Σ spend_i = total_spend", sum_metric("spend", "total_spend", "Витрати")),
        Rule("r4", "Сума кліків кампаній = «Разом»", "арифметика", Severity.CRITICAL, 1.0,
             ["items.clicks", "total_clicks"], "Σ clicks_i = total_clicks", sum_metric("clicks", "total_clicks", "Кліки")),
        Rule("r5", "Реєстрації майданчика ≈ реєстрації в CRM", "зовнішнє джерело", Severity.WARNING, 1.0,
             ["total_conversions", "ext:crm"], "|conv − CRM| / conv ≤ поріг (25 %)", crm_match),
        Rule("r6", "Витрати в межах медіаплану", "зовнішнє джерело", Severity.WARNING, 1.0,
             ["total_spend", "ext:mediaplan"], "spend ≤ 1.05 × budget", within_budget),
    ]


# ---------------------------------------------------------------- спільні правила актів і рахунків
def _money_doc_rules(prefix: str) -> list[Rule]:
    def lines_sum(c: Ctx) -> Outcome:
        s = sum(float(i.get("amount") or 0) for i in c.e.items)
        return _money_eq("Сума рядків", s, c.num("total_net"))

    def vat(c: Ctx) -> Outcome:
        net = c.num("total_net")
        return _money_eq("ПДВ 20 %", None if net is None else round(net * VAT_RATE, 2), c.num("vat"))

    def grand(c: Ctx) -> Outcome:
        net, v = c.num("total_net"), c.num("vat")
        return _money_eq("Разом з ПДВ", None if net is None or v is None else net + v, c.num("total_with_vat"))

    def executor_known(c: Ctx) -> Outcome:
        e = c.s("executor_edrpou")
        known = c.src.counterparty_set()
        ok = e in known  # S_doc ∩ S_counterparties
        return Outcome(ok, "ЄДРПОУ ∈ реєстр контрагентів", e,
                       message="" if ok else f"ЄДРПОУ {e or '—'} відсутній у реєстрі контрагентів компанії")

    def customer_is_us(c: Ctx) -> Outcome:
        ours = c.src.company_edrpou()
        got = c.s("customer_edrpou")
        ok = got == ours
        return Outcome(ok, ours, got, message="" if ok else f"замовник {got} — не наша компанія ({ours})")

    def contract_ok(c: Ctx) -> Outcome:
        num = c.s("contract_number")
        k = c.src.contract(num)
        if not k:
            return Outcome(False, "договір у реєстрі ERP", num, message=f"договору {num or '—'} немає в ERP")
        if k["counterparty_edrpou"] != c.s("executor_edrpou"):
            return Outcome(False, k["counterparty_edrpou"], c.s("executor_edrpou"),
                           message=f"договір {num} укладено з іншим контрагентом")
        d = c.s(f"{prefix}_date")
        ok = k["valid_from"] <= d <= k["valid_to"]
        return Outcome(ok, f"{k['valid_from']} … {k['valid_to']}", d,
                       message="" if ok else f"дата документа {d} поза строком дії договору")

    return [
        Rule(f"{prefix[0]}1", "Сума рядків = «Разом без ПДВ»", "арифметика", Severity.CRITICAL, 2.0,
             ["items.amount", "total_net"], "Σ amount_i = total_net", lines_sum),
        Rule(f"{prefix[0]}2", "ПДВ = 20 % від суми без ПДВ", "арифметика", Severity.CRITICAL, 2.0,
             ["total_net", "vat"], "vat = 0.2 × total_net", vat),
        Rule(f"{prefix[0]}3", "Разом з ПДВ = сума + ПДВ", "арифметика", Severity.CRITICAL, 2.0,
             ["total_net", "vat", "total_with_vat"], "total_with_vat = total_net + vat", grand),
        Rule(f"{prefix[0]}4", "Виконавець є в реєстрі контрагентів", "зовнішнє джерело", Severity.CRITICAL, 2.5,
             ["executor_edrpou", "ext:counterparties"], "ЄДРПОУ ∈ S_контрагенти", executor_known),
        Rule(f"{prefix[0]}5", "Замовник — наша компанія", "зовнішнє джерело", Severity.CRITICAL, 1.5,
             ["customer_edrpou", "ext:company"], "ЄДРПОУ_замовника = ЄДРПОУ_компанії", customer_is_us),
        Rule(f"{prefix[0]}6", "Договір чинний і укладений з виконавцем", "зовнішнє джерело", Severity.CRITICAL, 2.0,
             ["contract_number", "executor_edrpou", f"{prefix}_date", "ext:contracts"],
             "договір ∈ S_договори ∧ дата ∈ строк дії", contract_ok),
    ]


def _fee_rule(rule_id: str, after: list[str]) -> Rule:
    """Винагорода агенції = ставка з договору × витрати на рекламу (спільне для акта й рахунку)."""
    def fee_ok(c: Ctx) -> Outcome:
        k = c.src.contract(c.s("contract_number"))
        spend = c.num("media_spend")
        if not k or spend is None:
            return Outcome(False, "договір і сума витрат", None, message="немає договору або суми витрат на рекламу")
        return _money_eq(f"Винагорода агенції {k['agency_fee_rate']:.0%} за договором",
                         round(spend * k["agency_fee_rate"], 2), c.num("agency_fee"))

    return Rule(rule_id, "Винагорода агенції = ставка договору × витрати", "зовнішнє джерело", Severity.CRITICAL,
                2.0, ["agency_fee", "media_spend", "ext:contracts"], "fee = rate × media_spend", fee_ok, after=after)


# ---------------------------------------------------------------- правила акта
def _act_rules() -> list[Rule]:
    def report_exists(c: Ctx) -> Outcome:
        r = c.src.platform_report(c.platform, c.period)
        ok = r is not None
        return Outcome(ok, f"звіт {c.platform} за {c.period}", "є" if ok else "немає",
                       message="" if ok else f"у базі немає звіту майданчика {c.platform} за {c.period} — нема з чим звірити")

    def spend_matches(c: Ctx) -> Outcome:
        r = c.src.platform_report(c.platform, c.period)
        if not r:
            return skip("звіт майданчика відсутній")
        if r["currency"] == "UAH":
            return _money_eq("Витрати на рекламу (акт ↔ звіт майданчика)", r["spend"], c.num("media_spend"))
        # валютний майданчик: звіряємо гривні акта з незалежними джерелами — звітом і курсом НБУ
        nbu = c.src.fx_rate(c.s("act_date"), r["currency"])
        if nbu is None:   # курсу немає (це ловить a9) — звіряємо хоча б суму у валюті
            return _money_eq(f"Витрати {r['currency']} (акт ↔ звіт майданчика)", r["spend"], c.num("media_spend_orig"))
        return _money_eq(f"Витрати на рекламу (акт ↔ звіт майданчика {money(r['spend'])} {r['currency']} × "
                         f"курс НБУ {nbu})", round(r["spend"] * nbu, 2), c.num("media_spend"))

    def fx_ok(c: Ctx) -> Outcome:
        r = c.src.platform_report(c.platform, c.period)
        orig, rate = c.num("media_spend_orig"), c.num("fx_rate")
        # валютність визначає незалежне джерело — звіт майданчика; без звіту — сам акт
        foreign = r["currency"] != "UAH" if r is not None else orig is not None
        if not foreign:
            return skip("майданчик звітує в гривні — перерахунок не потрібен")
        currency = c.s("orig_currency") or (r["currency"] if r else "USD")
        if orig is None or rate is None:
            return Outcome(False, "сума у валюті і курс НБУ", f"{orig} × {rate}",
                           message=f"майданчик звітує в {currency}, а в акті не вказано суму у валюті або курс")
        nbu = c.src.fx_rate(c.s("act_date"), currency)
        if nbu is None:
            return Outcome(False, "курс НБУ в базі", "немає",
                           message=f"немає курсу НБУ {currency} на {c.s('act_date')} — перерахунок не перевірити")
        if abs(nbu - rate) > 0.05:
            return Outcome(False, nbu, rate, round(rate - nbu, 4), f"курс в акті {rate} ≠ курс НБУ {nbu}")
        return _money_eq("Перерахунок за курсом НБУ", round(orig * rate, 2), c.num("media_spend"), eps=0.05)

    def budget_ok(c: Ctx) -> Outcome:
        b = c.src.budget(c.period, c.platform)
        r = c.src.platform_report(c.platform, c.period)
        foreign = r is not None and r["currency"] != "UAH"   # валюту визначає звіт майданчика, як і в a9
        spend = c.num("media_spend_orig") if foreign else c.num("media_spend")
        if not b or spend is None:
            return Outcome(False, None, spend, message="у медіаплані немає ліміту на цей майданчик/місяць")
        ok = spend <= b["budget"] * 1.05
        return Outcome(ok, b["budget"], spend, round(spend - b["budget"], 2),
                       "" if ok else f"витрати {money(spend)} понад ліміт медіаплану {money(b['budget'])}")

    def not_duplicate(c: Ctx) -> Outcome:
        r = c.src.registry_doc("act", c.s("act_number"))
        if r is None or r.get("doc_id") == c.e.doc_id:
            return Outcome(True, "новий акт", "новий")
        return Outcome(False, "новий акт", r["status"],
                       message=f"акт {c.s('act_number')} уже є в реєстрі зі статусом {r['status']}")

    return _money_doc_rules("act") + [
        Rule("a7", "Є звіт майданчика за цей місяць", "крос-документ", Severity.CRITICAL, 1.0,
             ["platform", "period_start", "ext:platform_reports"], "звіт(platform, period) ∈ БД", report_exists),
        Rule("a8", "Витрати в акті = витрати у звіті майданчика", "крос-документ", Severity.CRITICAL, 3.0,
             ["media_spend", "media_spend_orig", "ext:platform_reports", "ext:fx"],
             "media_spend = spend_звіту (× курс НБУ для валютного майданчика)",
             spend_matches, after=["a7"]),
        Rule("a9", "Перерахунок у гривню за курсом НБУ", "зовнішнє джерело", Severity.CRITICAL, 1.0,
             ["media_spend_orig", "fx_rate", "media_spend", "ext:fx", "ext:platform_reports"],
             "media_spend = orig × курс_НБУ", fx_ok, after=["a7"]),
        _fee_rule("a10", after=["a6"]),
        Rule("a11", "Витрати в межах медіаплану", "зовнішнє джерело", Severity.WARNING, 1.0,
             ["media_spend", "media_spend_orig", "ext:mediaplan", "ext:platform_reports"], "spend ≤ 1.05 × budget", budget_ok),
        Rule("a12", "Акт не дублює вже отриманий", "зовнішнє джерело", Severity.CRITICAL, 2.0,
             ["act_number", "ext:registry"], "act_number ∉ реєстр", not_duplicate),
    ]


# ---------------------------------------------------------------- правила рахунку
def _invoice_rules() -> list[Rule]:
    def iban_ok(c: Ctx) -> Outcome:
        k = c.src.contract(c.s("contract_number"))
        if not k:
            return skip("договір не знайдено")
        got = c.s("executor_iban").replace(" ", "")
        ok = got == k["iban"]
        return Outcome(ok, k["iban"], got,
                       message="" if ok else "IBAN у рахунку не збігається з договором — можлива підміна реквізитів")

    def act_approved(c: Ctx) -> Outcome:
        r = c.src.registry_doc("act", c.s("act_number"))
        if not r:
            return Outcome(False, "APPROVED", "немає", message=f"акт {c.s('act_number')} не надходив")
        ok = r["status"] == "APPROVED"
        return Outcome(ok, "APPROVED", r["status"],
                       message="" if ok else f"акт {c.s('act_number')} має статус {r['status']} — оплачувати не можна")

    def amount_eq_act(c: Ctx) -> Outcome:
        r = c.src.registry_doc("act", c.s("act_number"))
        if not r:
            return skip("акт не знайдено")
        return _money_eq("Сума рахунку = сумі затвердженого акта", r["total_with_vat"], c.num("total_with_vat"))

    def not_paid(c: Ctx) -> Outcome:
        others = [r for r in c.src.invoices_for_act(c.s("act_number"))
                  if r["doc_number"] != c.s("invoice_number") and r["status"] != Decision.REJECTED.value]
        ok = not others
        return Outcome(ok, "рахунків за акт ще немає", f"{len(others)} інших",
                       message="" if ok else f"за акт уже виставлено рахунок {others[0]['doc_number']} "
                                             f"({others[0]['status']}) — загроза подвійної оплати")

    return _money_doc_rules("invoice") + [
        Rule("i7", "IBAN збігається з договором", "зовнішнє джерело", Severity.CRITICAL, 3.0,
             ["executor_iban", "contract_number", "ext:contracts"], "IBAN = IBAN_договору", iban_ok),
        Rule("i8", "Акт-підстава затверджений", "зовнішнє джерело", Severity.CRITICAL, 3.0,
             ["act_number", "ext:registry"], "status(акт) = APPROVED", act_approved),
        Rule("i9", "Сума рахунку = сумі акта", "крос-документ", Severity.CRITICAL, 3.0,
             ["total_with_vat", "act_number", "ext:registry"], "total = total_акта", amount_eq_act, after=["i8"]),
        Rule("i10", "Акт ще не оплачено іншим рахунком", "зовнішнє джерело", Severity.CRITICAL, 2.0,
             ["act_number", "ext:registry"], "рахунки(акт) = ∅", not_paid),
        _fee_rule("i11", after=["i6"]),
    ]


RULESETS: dict[DocType, Callable[[], list[Rule]]] = {
    DocType.PLATFORM_REPORT: _report_rules,
    DocType.ACT: _act_rules,
    DocType.INVOICE: _invoice_rules,
}


def topo_sort(rules: list[Rule]) -> list[str]:
    """Алгоритм Кана на графі: вершини = входи + правила, ребра = залежності D."""
    nodes: dict[str, set[str]] = {}
    indeg: dict[str, int] = {}

    def add(n: str) -> None:
        nodes.setdefault(n, set())
        indeg.setdefault(n, 0)

    for r in rules:
        add(r.rule_id)
        for i in r.inputs + r.after:
            add(i)
            if r.rule_id not in nodes[i]:
                nodes[i].add(r.rule_id)
                indeg[r.rule_id] += 1
    q = deque(sorted(n for n, d in indeg.items() if d == 0))
    order = []
    while q:
        n = q.popleft()
        order.append(n)
        for m in sorted(nodes[n]):
            indeg[m] -= 1
            if indeg[m] == 0:
                q.append(m)
    if len(order) != len(nodes):
        raise ValueError("граф правил містить цикл")
    return order


class GraphVerificationSystem:
    def __init__(self, sources: Sources, crm_threshold: float = 0.25):
        self.sources = sources
        self.crm_threshold = crm_threshold

    def evaluate(self, entity: ReportEntity) -> list[RuleResult]:
        rules = {r.rule_id: r for r in RULESETS[entity.doc_type]()}
        order = topo_sort(list(rules.values()))
        ctx = Ctx(entity, self.sources, self.crm_threshold)
        results: list[RuleResult] = []
        for node in order:
            r = rules.get(node)
            if r is None:
                continue
            try:
                o = r.check(ctx)
            except Exception as exc:  # noqa: BLE001 — некоректні дані поля не повинні валити конвеєр
                o = Outcome(False, message=f"не вдалося перевірити: {exc}")
            results.append(RuleResult(
                rule_id=r.rule_id, name=r.name, category=r.category, severity=r.severity, weight=r.weight,
                inputs=r.inputs, formula=r.formula, expected=o.expected, actual=o.actual, delta=o.delta,
                passed=o.passed, skipped=o.skipped, message=o.message))
        entity.dag.topo_order = order
        entity.dag.results = results
        return results

    @staticmethod
    def conflict_fields(entity: ReportEntity) -> list[str]:
        """Мінімальний конфліктний підграф G_err: поля документа, що входять у порушені критичні правила."""
        out: list[str] = []
        for r in entity.dag.critical_failures:
            for i in r.inputs:
                if i.startswith(("ext:", "items.")):
                    continue
                if i in entity.fields and i not in out:
                    out.append(i)
            if any(i.startswith("items.") for i in r.inputs) and "items" not in out:
                out.append("items")
        return out

    @staticmethod
    def trust_score(entity: ReportEntity) -> float:
        """Score = 100 % × S̄_conf × (1 − Σ w_j (1 − c_j) / Σ w_j)  (диплом, п. 2.3)."""
        confs = [f.confidence for f in entity.fields.values()]
        s_mean = sum(confs) / len(confs) if confs else 1.0
        active = [r for r in entity.dag.results if not r.skipped]
        tw = sum(r.weight for r in active) or 1.0
        fw = sum(r.weight for r in active if not r.passed)
        return round(100.0 * s_mean * max(0.0, 1 - fw / tw), 2)


# ---------------------------------------------------------------- зовнішні джерела (вершини ext:* графа)
EXTERNAL_SOURCES: dict[str, str] = {
    "ext:contracts": "ERP · договір з агенцією",
    "ext:counterparties": "ERP · довідник контрагентів",
    "ext:company": "ERP · реквізити компанії",
    "ext:mediaplan": "ERP · медіаплан",
    "ext:registry": "ERP · реєстр актів і рахунків",
    "ext:fx": "НБУ · офіційний курс",
    "ext:crm": "CRM · реєстрації",
    "ext:platform_reports": "звіт майданчика (уже перевірений)",
}


def rules_using(ext: str) -> list[str]:
    """ID правил усіх типів документів, які беруть дані з цього зовнішнього джерела."""
    return [r.rule_id for make in RULESETS.values() for r in make() if ext in r.inputs]


def sources_of(inputs: list[str]) -> str:
    return ", ".join(EXTERNAL_SOURCES[i] for i in inputs if i in EXTERNAL_SOURCES) or "сам документ"
