"""Дані для демо: зовнішні джерела (ERP/CRM), звіти майданчиків і документи агенції.

Сценарій: онлайн-сервіс за підпискою ТОВ «Стрімлайф Україна» купує рекламу через агенцію
ТОВ «Діджитал Хвиля» на Google, Meta і Reddit. Листопад 2026 (звіти — за 01–29.11.2026).
Звіти майданчиків лежать у `demo_reports/` у рідному форматі вивантаження, у фунтах (GBP):
Google — знеособлене справжнє вивантаження, Meta і Reddit — синтетичні у форматі справжнього експорту.
Акти й рахунки генеруються з підсумків звітів у гривні за курсом НБУ (в акт Meta навмисно додано 3 000 грн).
"""
from __future__ import annotations

import csv
import random
import shutil
from dataclasses import dataclass
from pathlib import Path

from .extraction import to_number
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
CURRENCY = "GBP"            # усі три майданчики звітують у фунтах
GBP_RATE = 55.62            # курс НБУ для демо, грн за 1 GBP
MEDIAPLAN = [(PERIOD, "google", 24000.0, CURRENCY), (PERIOD, "meta", 4500.0, CURRENCY),
             (PERIOD, "reddit", 3500.0, CURRENCY)]
# CRM за зразком HubSpot: канал (Original source) + майданчик (drill-down = utm_source).
# Правило r5 звіряє кожен майданчик окремо за utm_source; канал лише групує їх у CRM.
CRM_CHANNEL = {"google": "paid search", "meta": "paid social", "reddit": "paid social"}
CRM_COUNTS = {"google": 410, "meta": 212, "reddit": 45}   # Meta звітує 332 -> розбіжність 36 %

REPORTS_DIR = Path(__file__).parent / "demo_reports"
REPORT_FILES = {
    "google": "google_ads_campaigns_2026-11-01_2026-11-29.csv",
    "meta": "meta_ads_synthetic_2026-11-01_2026-11-29.csv",
    "reddit": "reddit_ads_synthetic_2026-11-01_2026-11-29.csv",
}
# стовпці рідного формату: назва кампанії, покази, кліки, конверсії, витрати (None — стовпця немає у файлі)
REPORT_COLUMNS: dict[str, tuple[str, str | None, str | None, str, str]] = {
    "google": ("Campaign Name", None, "Clicks", "Conversions", "Cost"),
    "meta": ("Campaign name", "Impressions", None, "Results", "Amount spent (GBP)"),
    "reddit": ("Campaign Name", "Impressions", "Clicks", "Total Results", "Amount Spent (GBP)"),
}

ReportRow = tuple[str, float | None, float | None, float, float]   # кампанія, покази, кліки, конверсії, витрати


def r2(x: float) -> float:
    return round(x + 1e-9, 2)


def report_rows(platform: str) -> list[ReportRow]:
    """Рядки кампаній зі звіту майданчика в рідному форматі (те, що має зчитати модель)."""
    name, impr, clicks, conv, spend = REPORT_COLUMNS[platform]
    text = (REPORTS_DIR / REPORT_FILES[platform]).read_text(encoding="utf-8-sig")
    rows: list[ReportRow] = []
    for r in csv.DictReader(text.splitlines()):
        rows.append((r[name], to_number(r[impr]) if impr else None, to_number(r[clicks]) if clicks else None,
                     to_number(r[conv]) or 0.0, to_number(r[spend]) or 0.0))
    return rows


def report_spend(platform: str) -> float:
    """Разом витрати за звітом майданчика, GBP (округлено до пенні — як зберігає конвеєр)."""
    return r2(sum(r[4] for r in report_rows(platform)))


# --------------------------------------------------------------------------- зовнішні джерела
def seed_sources(src: Sources, seed: int = 42) -> None:
    src.reset()  # таблиці перестворюються за поточною схемою (база могла лишитися від старішої версії)
    with src.conn() as c:
        c.execute("INSERT INTO company VALUES (?,?)", (COMPANY["edrpou"], COMPANY["name"]))
        for cp in [AGENCY, *OTHER_COUNTERPARTIES]:
            c.execute("INSERT INTO counterparties VALUES (?,?,?)", (cp["edrpou"], cp["name"], cp["vat_payer"]))
        c.execute("INSERT INTO contracts VALUES (?,?,?,?,?,?,?)", tuple(CONTRACT.values()))
        c.executemany("INSERT INTO mediaplan VALUES (?,?,?,?)", MEDIAPLAN)
        days = [f"2026-11-{d:02d}" for d in range(1, 31)] + [f"2026-12-{d:02d}" for d in range(1, 11)]
        c.executemany("INSERT INTO fx_rates VALUES (?,?,?)", [(day, CURRENCY, GBP_RATE) for day in days])
        rng = random.Random(seed)
        campaigns = {p: [r[0] for r in report_rows(p)] for p in CRM_COUNTS}
        rows = []
        for platform, n in CRM_COUNTS.items():
            for _ in range(n):
                day = rng.randint(1, 29)
                rows.append((f"2026-11-{day:02d}T{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}",
                             CRM_CHANNEL[platform], platform, rng.choice(campaigns[platform]),
                             int(rng.random() < 0.18)))
        c.executemany("INSERT INTO crm_registrations (registered_at, channel, utm_source, utm_campaign, paid) "
                      "VALUES (?,?,?,?,?)", rows)


# --------------------------------------------------------------------------- звіти майданчиків
def write_reports(folder: Path) -> list[Path]:
    """Кладе звіти Google, Meta, Reddit у рідному форматі вивантаження (байт у байт)."""
    folder.mkdir(parents=True, exist_ok=True)
    return [Path(shutil.copyfile(REPORTS_DIR / REPORT_FILES[p], folder / REPORT_FILES[p]))
            for p in ("google", "meta", "reddit")]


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
        first, *rest = name.split("\n")      # другий рядок найменування — дрібніше (перерахунок валюти)
        extra = 13 * len(rest)
        cv.rect(50, y - 6 - extra, 495, 20 + extra)
        cv.drawString(56, y, str(i))
        cv.drawString(80, y, first)
        cv.drawRightString(538, y, amount)
        for k, line in enumerate(rest, 1):
            cv.setFont(font, 9)
            cv.drawString(80, y - 13 * k, line)
            cv.setFont(font, 10)
        y -= 20 + extra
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
    _w, h = A4
    cv = canvas.Canvas(str(path), pagesize=A4)
    y = _draw_header(cv, "АКТ ВИКОНАНИХ РОБІТ", spec.number, spec.date, font, bold, h)
    y = _party_block(cv, y, font, bold, "Виконавець:", "Замовник:")
    cv.setFont(font, 10)
    cv.drawString(50, y, f"Звітний період: 01.11.2026 – 29.11.2026. Майданчик: {spec.platform_title}.")
    y -= 24
    media_name = f"Розміщення реклами {spec.platform_title} (витрати на рекламу)"
    if spec.media_spend_orig:
        media_name += f"\n{spec.media_spend_orig:,.2f} {spec.orig_currency} × {spec.fx_rate} грн/{spec.orig_currency} (курс НБУ)"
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
    _w, h = A4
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
    img.paste(img.crop(box).filter(ImageFilter.GaussianBlur(1.8)), box)
    px = img.load()
    for _ in range(int(w * h * 0.004)):
        x, yy = rng.randrange(w), rng.randrange(h)
        px[x, yy] = rng.choice((90, 140, 200))
    img = img.rotate(0.7, expand=False, fillcolor=255).filter(ImageFilter.GaussianBlur(0.4))
    img = Image.eval(img, lambda v: int(v * 0.92 + 12))
    img.convert("RGB").save(pdf_out, "PDF", resolution=144)
    return pdf_out


def _act(number: str, platform: str, title: str, extra_uah: float = 0.0, fee_rate: float = 0.10) -> ActSpec:
    """Акт у гривні: витрати зі звіту майданчика (GBP) × курс НБУ; extra_uah — навмисна завищена сума."""
    orig = report_spend(platform)
    return ActSpec(number, "2026-12-01", platform, title, r2(r2(orig * GBP_RATE) + extra_uah), orig, CURRENCY,
                   GBP_RATE, fee_rate=fee_rate)


ACTS = {
    "google": _act("АКТ-2611-01", "google", "Google Ads"),
    "meta": _act("АКТ-2611-02", "meta", "Meta Ads (Facebook, Instagram)", extra_uah=3000.00),  # +3 000 грн
    "reddit": _act("АКТ-2611-03", "reddit", "Reddit Ads"),
    # варіант для підготовки демо: агенція порахувала винагороду 12 % замість 10 % за договором
    "reddit_fee12": _act("АКТ-2611-04", "reddit", "Reddit Ads", fee_rate=0.12),
}


def write_documents(folder: Path) -> dict[str, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out = {
        "act_google": write_act_pdf(ACTS["google"], folder / "Акт_АКТ-2611-01_Google.pdf"),
        "invoice_google": write_invoice_pdf(ACTS["google"], "РАХ-2611-01", "2026-12-02",
                                            folder / "Рахунок_РАХ-2611-01_Google.pdf"),
        "act_reddit": write_act_pdf(ACTS["reddit"], folder / "Акт_АКТ-2611-03_Reddit.pdf"),
        "invoice_reddit_fake_iban": write_invoice_pdf(ACTS["reddit"], "РАХ-2611-03", "2026-12-02",
                                                      folder / "Рахунок_РАХ-2611-03_Reddit.pdf", iban=FAKE_IBAN),
        "act_reddit_fee12": write_act_pdf(ACTS["reddit_fee12"], folder / "Акт_АКТ-2611-04_Reddit_винагорода12.pdf"),
    }
    clean = write_act_pdf(ACTS["meta"], folder / "_meta_clean.pdf")
    out["act_meta_scan"] = scanify(clean, folder / "Акт_АКТ-2611-02_Meta_скан.pdf")
    clean.unlink()
    return out
