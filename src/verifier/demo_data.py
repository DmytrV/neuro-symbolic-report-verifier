"""Вигадані, але реалістичні дані для демо: зовнішні джерела (ERP/CRM) і документи агенції.

Сценарій: онлайн-сервіс за підпискою ТОВ «Стрімлайф Україна» купує рекламу через агенцію
ТОВ «Діджитал Хвиля» на Google, Meta і Reddit. Листопад 2026.
Звіти майданчиків тут — заглушки у форматі справжніх звітів; їх замінять знеособлені реальні.
Акти й рахунки генеруються з підсумків звітів (у акт Meta навмисно додано 3 000 грн).
"""
from __future__ import annotations

import csv
import random
from dataclasses import dataclass
from pathlib import Path

from .fmt import money
from .sources import Sources

COMPANY = {"edrpou": "45102938", "name": "ТОВ «Стрімлайф Україна»"}
AGENCY = {"edrpou": "44617285", "name": "ТОВ «Діджитал Хвиля»", "vat_payer": 1}
OTHER_COUNTERPARTIES = [
    {"edrpou": "43390871", "name": "ТОВ «Хмарні Сервери»", "vat_payer": 1},
    {"edrpou": "41877520", "name": "ФОП Коваль О. М.", "vat_payer": 0},
]
CONTRACT_IBAN = "UA213220010000026007233566001"
CONTRACT = {"number": "ДОГ-2026/017-МК", "counterparty_edrpou": AGENCY["edrpou"],
            "subject": "Ведення рекламних кампаній", "valid_from": "2026-01-15", "valid_to": "2026-12-31",
            "agency_fee_rate": 0.10, "iban": CONTRACT_IBAN}
FAKE_IBAN = "UA903052990000026004011922845"
PERIOD = "2026-11"
USD_RATE = 41.85
MEDIAPLAN = [(PERIOD, "google", 160000.0, "UAH"), (PERIOD, "meta", 150000.0, "UAH"), (PERIOD, "reddit", 2000.0, "USD")]
CRM_COUNTS = {"google": 1455, "meta": 960, "reddit": 158}   # Meta звітує 1494 -> розбіжність 36 %

GOOGLE: list[tuple[str, int, int, int, float]] = [  # Campaign, Impr., Clicks, Conversions, Cost (UAH)
    ("Brand_UA_Search", 48210, 6120, 612, 25214.40),
    ("Generic_Subscription_Search", 132540, 7952, 398, 61230.40),
    ("PMax_Subscriptions", 410330, 9024, 451, 54144.00),
    ("YouTube_Awareness", 905120, 2715, 27, 18461.20),
]
META: list[tuple[str, int, int, int, int, float]] = [  # Campaign name, Reach, Impressions, Link clicks, Results, Amount spent (UAH)
    ("Prospecting_Broad_UA", 611200, 1204560, 14455, 723, 72275.00),
    ("Retargeting_30d", 98400, 286120, 5150, 412, 30900.00),
    ("Lookalike_Payers_3pct", 240310, 512900, 7181, 359, 43086.00),
]
REDDIT: list[tuple[str, int, int, int, float]] = [  # Campaign Name, Impressions, Clicks, Conversions (Sign Up), Spend (USD)
    ("r_saas_interest_targeting", 380400, 2283, 91, 1141.50),
    ("r_productivity_conversions", 214700, 1503, 75, 826.65),
]


def r2(x: float) -> float:
    return round(x + 1e-9, 2)


# --------------------------------------------------------------------------- зовнішні джерела
def seed_sources(src: Sources, seed: int = 42) -> None:
    with src.conn() as c:
        for t in ("company", "counterparties", "contracts", "mediaplan", "crm_registrations", "fx_rates",
                  "registry", "platform_reports", "documents", "events"):
            c.execute(f"DELETE FROM {t}")
        c.execute("INSERT INTO company VALUES (?,?)", (COMPANY["edrpou"], COMPANY["name"]))
        for cp in [AGENCY, *OTHER_COUNTERPARTIES]:
            c.execute("INSERT INTO counterparties VALUES (?,?,?)", (cp["edrpou"], cp["name"], cp["vat_payer"]))
        c.execute("INSERT INTO contracts VALUES (?,?,?,?,?,?,?)", tuple(CONTRACT.values()))
        c.executemany("INSERT INTO mediaplan VALUES (?,?,?,?)", MEDIAPLAN)
        for d in range(20, 32):
            c.execute("INSERT INTO fx_rates VALUES (?,?,?)", (f"2026-11-{d:02d}" if d <= 30 else "2026-12-01",
                                                             "USD", USD_RATE))
        for d in range(2, 8):
            c.execute("INSERT OR REPLACE INTO fx_rates VALUES (?,?,?)", (f"2026-12-{d:02d}", "USD", USD_RATE))
        rng = random.Random(seed)
        campaigns = {"google": [g[0] for g in GOOGLE], "meta": [m[0] for m in META], "reddit": [r[0] for r in REDDIT]}
        rows = []
        for platform, n in CRM_COUNTS.items():
            for _ in range(n):
                day = rng.randint(1, 30)
                rows.append((f"2026-11-{day:02d}T{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}",
                             platform, rng.choice(campaigns[platform]), int(rng.random() < 0.18)))
        c.executemany("INSERT INTO crm_registrations (registered_at, utm_source, utm_campaign, paid) "
                      "VALUES (?,?,?,?)", rows)


# --------------------------------------------------------------------------- звіти майданчиків (заглушки)
def write_reports(folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    g = folder / "google_ads_campaigns_2026-11.csv"
    with g.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Campaign performance report"])
        w.writerow(["November 1, 2026 - November 30, 2026"])
        w.writerow(["Campaign", "Campaign status", "Impr.", "Clicks", "CTR", "Avg. CPC", "Cost", "Conversions",
                    "Currency code"])
        for name, imp, cl, conv, cost in GOOGLE:
            w.writerow([name, "Enabled", imp, cl, f"{cl / imp:.2%}", f"{cost / cl:.2f}", f"{cost:.2f}", conv, "UAH"])
        ti, tc, tv = sum(x[1] for x in GOOGLE), sum(x[2] for x in GOOGLE), sum(x[3] for x in GOOGLE)
        ts = sum(x[4] for x in GOOGLE)
        w.writerow(["Total: Account", "", ti, tc, f"{tc / ti:.2%}", f"{ts / tc:.2f}", f"{ts:.2f}", tv, "UAH"])

    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Raw Data Report"
    ws.append(["Campaign name", "Reporting starts", "Reporting ends", "Reach", "Impressions", "Link clicks",
               "Results", "Result indicator", "Amount spent (UAH)"])
    for name, reach, imp, cl, res, spent in META:
        ws.append([name, "2026-11-01", "2026-11-30", reach, imp, cl, res, "actions:complete_registration", spent])
    m = folder / "meta_ads_raw_2026-11.xlsx"
    wb.save(m)

    rd = folder / "reddit_ads_report_2026-11.csv"
    with rd.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Reddit Ads - Campaign Report", "Date range: 11/01/2026 - 11/30/2026", "Account: stream_life_ua"])
        w.writerow(["Campaign Name", "Impressions", "Clicks", "CTR", "Conversions (Sign Up)", "eCPA", "Spend (USD)"])
        for name, imp, cl, conv, sp in REDDIT:
            w.writerow([name, imp, cl, f"{cl / imp * 100:.2f}%", conv, f"${sp / conv:.2f}", f"${sp:,.2f}"])
        ti, tc, tv = sum(x[1] for x in REDDIT), sum(x[2] for x in REDDIT), sum(x[3] for x in REDDIT)
        ts = sum(x[4] for x in REDDIT)
        w.writerow(["Total", ti, tc, f"{tc / ti * 100:.2f}%", tv, f"${ts / tv:.2f}", f"${ts:,.2f}"])
    return [g, m, rd]


# --------------------------------------------------------------------------- акти й рахунки (PDF)
@dataclass
class ActSpec:
    number: str
    date: str
    platform: str
    platform_title: str
    media_spend: float              # грн
    media_spend_orig: float | None = None
    orig_currency: str | None = None
    fx_rate: float | None = None
    fee_rate: float = 0.10

    @property
    def fee(self) -> float:
        return r2(self.media_spend * self.fee_rate)

    @property
    def net(self) -> float:
        return r2(self.media_spend + self.fee)

    @property
    def vat(self) -> float:
        return r2(self.net * 0.2)

    @property
    def total(self) -> float:
        return r2(self.net + self.vat)


def _fonts() -> tuple[str, str]:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    base = Path("/System/Library/Fonts/Supplemental")
    pdfmetrics.registerFont(TTFont("Arial", str(base / "Arial.ttf")))
    pdfmetrics.registerFont(TTFont("Arial-Bold", str(base / "Arial Bold.ttf")))
    return "Arial", "Arial-Bold"


def _draw_header(cv, title: str, number: str, date: str, font: str, bold: str, h: float) -> float:
    cv.setFont(bold, 15)
    cv.drawCentredString(297, h - 70, f"{title} № {number}")
    cv.setFont(font, 10.5)
    cv.drawCentredString(297, h - 88, f"від {date[8:10]}.{date[5:7]}.{date[:4]} р.")
    return h - 120


def _party_block(cv, y: float, font: str, bold: str, executor_label: str, customer_label: str,
                 iban: str | None = None) -> float:
    lines = [
        (executor_label, f"{AGENCY['name']}, код ЄДРПОУ {AGENCY['edrpou']}, платник ПДВ"),
        ("", f"IBAN {iban}, АТ «Універсал Банк»" if iban else "м. Київ, вул. Антоновича, 52"),
        (customer_label, f"{COMPANY['name']}, код ЄДРПОУ {COMPANY['edrpou']}"),
        ("Договір:", f"{CONTRACT['number']} від 15.01.2026"),
    ]
    for label, text in lines:
        cv.setFont(bold, 10)
        cv.drawString(50, y, label)
        cv.setFont(font, 10)
        cv.drawString(140, y, text)
        y -= 16
    return y - 8


def _table(cv, y: float, rows: list[tuple[str, str]], font: str, bold: str) -> float:
    cv.setFont(bold, 10)
    cv.rect(50, y - 6, 495, 20)
    cv.drawString(56, y, "№")
    cv.drawString(80, y, "Найменування робіт (послуг)")
    cv.drawRightString(538, y, "Сума без ПДВ, грн")
    y -= 20
    cv.setFont(font, 10)
    for i, (name, amount) in enumerate(rows, 1):
        cv.rect(50, y - 6, 495, 20)
        cv.drawString(56, y, str(i))
        cv.drawString(80, y, name)
        cv.drawRightString(538, y, amount)
        y -= 20
    return y - 6


def _totals(cv, y: float, items: list[tuple[str, str]], font: str, bold: str) -> float:
    for label, val in items:
        cv.setFont(bold, 10.5)
        cv.drawRightString(430, y, label)
        cv.drawRightString(538, y, val)
        y -= 17
    return y


def write_act_pdf(spec: ActSpec, path: Path) -> Path:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    font, bold = _fonts()
    w, h = A4
    cv = canvas.Canvas(str(path), pagesize=A4)
    y = _draw_header(cv, "АКТ ВИКОНАНИХ РОБІТ", spec.number, spec.date, font, bold, h)
    y = _party_block(cv, y, font, bold, "Виконавець:", "Замовник:")
    cv.setFont(font, 10)
    cv.drawString(50, y, f"Звітний період: 01.11.2026 – 30.11.2026. Майданчик: {spec.platform_title}.")
    y -= 24
    media_name = f"Розміщення реклами {spec.platform_title} (витрати на рекламу)"
    if spec.media_spend_orig:
        media_name += f": {spec.media_spend_orig:,.2f} {spec.orig_currency} × {spec.fx_rate} (курс НБУ)"
    y = _table(cv, y, [(media_name, money(spec.media_spend)),
                       (f"Агентська винагорода {spec.fee_rate:.0%} від витрат на рекламу", money(spec.fee))], font, bold)
    y = _totals(cv, y, [("Разом без ПДВ:", money(spec.net)), ("ПДВ 20%:", money(spec.vat)),
                        ("Разом з ПДВ:", money(spec.total))], font, bold)
    cv.setFont(font, 9.5)
    cv.drawString(50, y - 14, "Послуги надано в повному обсязі. Сторони претензій одна до одної не мають.")
    y -= 70
    cv.setFont(bold, 10)
    cv.drawString(50, y, "Від Виконавця: ____________ О. Гнатюк")
    cv.drawString(320, y, "Від Замовника: ____________")
    cv.showPage()
    cv.save()
    return path


def write_invoice_pdf(spec: ActSpec, number: str, date: str, path: Path, iban: str = CONTRACT_IBAN) -> Path:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    font, bold = _fonts()
    w, h = A4
    cv = canvas.Canvas(str(path), pagesize=A4)
    y = _draw_header(cv, "РАХУНОК НА ОПЛАТУ", number, date, font, bold, h)
    y = _party_block(cv, y, font, bold, "Виконавець:", "Платник:", iban=iban)
    cv.setFont(font, 10)
    cv.drawString(50, y, f"Підстава: акт виконаних робіт № {spec.number} від {spec.date[8:10]}.{spec.date[5:7]}.{spec.date[:4]}")
    y -= 24
    y = _table(cv, y, [(f"Розміщення реклами {spec.platform_title} (витрати на рекламу), листопад 2026", money(spec.media_spend)),
                       (f"Агентська винагорода {spec.fee_rate:.0%}", money(spec.fee))], font, bold)
    y = _totals(cv, y, [("Разом без ПДВ:", money(spec.net)), ("ПДВ 20%:", money(spec.vat)),
                        ("Всього до сплати:", money(spec.total))], font, bold)
    cv.setFont(font, 9.5)
    cv.drawString(50, y - 14, "Оплатити до 20.12.2026.")
    cv.showPage()
    cv.save()
    return path


def scanify(pdf_in: Path, pdf_out: Path, seed: int = 7) -> Path:
    """Робить «скан»: растр без текстового шару, легкий нахил, шум і розмитий фрагмент."""
    import pypdfium2 as pdfium
    from PIL import Image, ImageFilter
    rng = random.Random(seed)
    page = pdfium.PdfDocument(str(pdf_in))[0]
    img = page.render(scale=1.6).to_pil().convert("L")
    w, h = img.size
    # розмиваємо зону таблиці, де стоять суми (права частина рядків)
    box = (int(w * 0.70), int(h * 0.30), int(w * 0.93), int(h * 0.40))
    img.paste(img.crop(box).filter(ImageFilter.GaussianBlur(1.6)), box)
    px = img.load()
    for _ in range(int(w * h * 0.004)):
        x, yy = rng.randrange(w), rng.randrange(h)
        px[x, yy] = rng.choice((90, 140, 200))
    img = img.rotate(0.7, expand=False, fillcolor=255).filter(ImageFilter.GaussianBlur(0.4))
    img = Image.eval(img, lambda v: int(v * 0.92 + 12))
    img.convert("RGB").save(pdf_out, "PDF", resolution=144)
    return pdf_out


ACTS = {
    "google": ActSpec("АКТ-1124-G", "2026-12-01", "google", "Google Ads", r2(sum(g[4] for g in GOOGLE))),
    "meta": ActSpec("АКТ-1124-M", "2026-12-01", "meta", "Meta Ads (Facebook, Instagram)",
                    r2(sum(m[5] for m in META) + 3000.00)),          # +3 000 грн проти звіту Meta
    "reddit": ActSpec("АКТ-1124-R", "2026-12-01", "reddit", "Reddit Ads",
                      r2(sum(r[4] for r in REDDIT) * USD_RATE), r2(sum(r[4] for r in REDDIT)), "USD", USD_RATE),
    # варіант для підготовки демо: агенція порахувала винагороду 12 % замість 10 % за договором
    "reddit_fee12": ActSpec("АКТ-1124-R-К", "2026-12-01", "reddit", "Reddit Ads",
                            r2(sum(r[4] for r in REDDIT) * USD_RATE), r2(sum(r[4] for r in REDDIT)), "USD", USD_RATE,
                            fee_rate=0.12),
}


def write_documents(folder: Path) -> dict[str, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out = {
        "act_google": write_act_pdf(ACTS["google"], folder / "Акт_АКТ-1124-G_Google.pdf"),
        "invoice_google": write_invoice_pdf(ACTS["google"], "РАХ-1124-G", "2026-12-02",
                                            folder / "Рахунок_РАХ-1124-G_Google.pdf"),
        "act_reddit": write_act_pdf(ACTS["reddit"], folder / "Акт_АКТ-1124-R_Reddit.pdf"),
        "invoice_reddit_fake_iban": write_invoice_pdf(ACTS["reddit"], "РАХ-1124-R", "2026-12-02",
                                                      folder / "Рахунок_РАХ-1124-R_Reddit.pdf", iban=FAKE_IBAN),
        "act_reddit_fee12": write_act_pdf(ACTS["reddit_fee12"], folder / "Акт_АКТ-1124-R-К_Reddit_комісія12.pdf"),
    }
    clean = write_act_pdf(ACTS["meta"], folder / "_meta_clean.pdf")
    out["act_meta_scan"] = scanify(clean, folder / "Акт_АКТ-1124-M_Meta_скан.pdf")
    clean.unlink()
    return out
