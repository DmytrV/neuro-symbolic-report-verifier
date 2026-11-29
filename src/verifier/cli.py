"""Команди терміналу: `uv run verifier <команда>`.

  seed                    — наповнити зовнішні джерела ERP/CRM демо-даними (обнуляє їх)
  gen                     — згенерувати звіти-заглушки, акти виконаних робіт і рахунки агенції
  verify ФАЙЛ [--type T]  — перевірити один документ і записати протокол
  stage-mail              — покласти 3 демо-листи у «Вхідні» (без надсилання)
  watch [--once]          — стежити за міткою «На перевірку» в Gmail
  prepare-demo            — обнулити базу й підготувати стартовий стан демо
  dashboard               — живий дашборд у браузері
  doctor                  — самоперевірка перед демо
"""
from __future__ import annotations

import argparse
import imaplib
import os
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

from . import demo_data
from .cascade import CascadeRoutingSystem
from .console import console, reporter, show_result
from .llm import TIERS, LLMClient, ModelCallError, OpenRouterClient
from .models import DOC_TYPE_UA, DocType
from .pipeline import process_file
from .sources import Sources

DATA = Path("data")
DB = DATA / "db" / "verifier.sqlite"
OUT = Path("output")


def cmd_seed(_: argparse.Namespace) -> int:
    src = Sources(DB)
    demo_data.seed_sources(src)
    console.print(f"[green]Зовнішні джерела (ERP-система, CRM-система) наповнено:[/] {demo_data.COMPANY['name']} · агенція {demo_data.AGENCY['name']} · "
                  f"договір {demo_data.CONTRACT['number']} · медіаплан {len(demo_data.MEDIAPLAN)} майданчики · "
                  f"CRM {sum(demo_data.CRM_COUNTS.values())} реєстрацій → {DB}")
    return 0


def cmd_gen(_: argparse.Namespace) -> int:
    reports = demo_data.write_reports(DATA / "reports")
    docs = demo_data.write_documents(DATA / "mail_attachments")
    for p in [*reports, *docs.values()]:
        console.print(f"  [dim]створено[/] {p}")
    return 0


def _cascade(llm: LLMClient | None) -> CascadeRoutingSystem | None:
    """Каскад зі справжніми моделями (або підставленою моделлю в тестах); None — якщо немає ключа."""
    try:
        client = llm or OpenRouterClient()
    except ModelCallError as exc:
        console.print(f"[red]{exc}[/]")
        return None
    return CascadeRoutingSystem(client, Sources(DB), report=reporter,
                                crm_threshold=float(os.getenv("CRM_THRESHOLD", "0.25")))


def cmd_verify(args: argparse.Namespace, llm: LLMClient | None) -> int:
    path = Path(args.file)
    if not path.exists():
        console.print(f"[red]Файл не знайдено:[/] {path}")
        return 2
    cascade = _cascade(llm)
    if cascade is None:
        return 2
    console.rule(f"[bold]{path.name}")
    console.print("[dim]Каскад: " + " → ".join(f"Tier {t.tier} {t.title}" for t in TIERS.values()) + "[/]")
    try:
        entity, out = process_file(cascade, path, OUT, doc_type=DocType(args.type) if args.type else None)
    except ModelCallError as exc:
        console.print(f"[bold red]Збій моделі або мережі:[/] {exc}")
        console.print(f"[dim]Документ не перевірено; подію записано в журнал аудиту в папці {OUT}/.[/]")
        return 1
    except ValueError as exc:
        console.print(f"[bold red]Документ не вдалося перевірити:[/] {exc}")
        return 2
    show_result(entity, str(out))
    return 0


def cmd_watch(args: argparse.Namespace, llm: LLMClient | None) -> int:
    from .mail import GmailMailbox, Labels, MailWatcher
    address, password = os.getenv("GMAIL_ADDRESS", ""), os.getenv("GMAIL_APP_PASSWORD", "")
    if not address or not password:
        console.print("[red]GMAIL_ADDRESS і GMAIL_APP_PASSWORD не задано (див. .env.example)[/]")
        return 2
    cascade = _cascade(llm)
    if cascade is None:
        return 2
    watcher = MailWatcher(GmailMailbox(address, password), cascade, Labels.from_env(), out_root=OUT,
                          inbox_dir=DATA / "inbox")
    try:
        if args.once:
            watcher.poll_once()
        else:
            watcher.watch(float(args.every or os.getenv("GMAIL_POLL_SECONDS", "15")))
    except KeyboardInterrupt:
        console.print("[dim]Стеження зупинено.[/]")
    except (OSError, RuntimeError, imaplib.IMAP4.error) as exc:  # мережа, логін IMAP, мітку не знайдено
        console.print(f"[bold red]Пошта недоступна:[/] {exc}")
        return 1
    return 0


def cmd_stage_mail(_: argparse.Namespace, __: LLMClient | None) -> int:
    from .mail import DEMO_LETTERS, GmailMailbox, agency_alias, demo_letters
    address, password = os.getenv("GMAIL_ADDRESS", ""), os.getenv("GMAIL_APP_PASSWORD", "")
    if not address or not password:
        console.print("[red]GMAIL_ADDRESS і GMAIL_APP_PASSWORD не задано (див. .env.example)[/]")
        return 2
    missing = [f for _, f in DEMO_LETTERS if not (DATA / "mail_attachments" / f).exists()]
    if missing:
        console.print(f"[red]Немає вкладень {', '.join(missing)} — спершу `uv run verifier prepare-demo`[/]")
        return 2
    try:
        GmailMailbox(address, password).stage(demo_letters(address, DATA / "mail_attachments"))
    except (OSError, RuntimeError, imaplib.IMAP4.error) as exc:
        console.print(f"[bold red]Пошта недоступна:[/] {exc}")
        return 1
    for subject, _file in DEMO_LETTERS:
        console.print(f"  ✉ {subject}")
    console.print(f"[green]Готово.[/] {len(DEMO_LETTERS)} листи лежать у «Вхідних» без мітки. Пошук у Gmail: "
                  f"[bold]from:{agency_alias(address)}[/]")
    return 0


def cmd_prepare_demo(_: argparse.Namespace, llm: LLMClient | None) -> int:
    from rich.table import Table

    from .demo import prepare_demo
    from .models import decision_label
    cascade = _cascade(llm)
    if cascade is None:
        return 2
    console.rule("[bold]Підготовка демо")
    try:
        done = prepare_demo(cascade, DATA, OUT)
    except ModelCallError as exc:
        console.print(f"[bold red]Збій моделі або мережі:[/] {exc}")
        return 1
    t = Table(title="Стартовий стан демо", header_style="bold")
    for col in ("Документ", "Тип", "Рішення", "Tier", "$", "с"):
        t.add_column(col)
    for e in done:
        t.add_row(e.source_file, DOC_TYPE_UA[e.doc_type], decision_label(e.decision, e.doc_type),
                  str(e.confidence.max_tier), f"{e.confidence.cost_usd:.4f}", f"{e.total_seconds:.1f}")
    console.print(t)
    console.print("[green]Готово.[/] Живі листи: акт Google, рахунок Google, акт Meta — у data/mail_attachments/")
    return 0


def cmd_doctor(_: argparse.Namespace, __: LLMClient | None) -> int:
    """Самоперевірка перед демо: ключ, пошта, мітки, база, документи, шрифти."""
    import httpx

    from .mail import Labels, imap_utf7
    results: list[tuple[bool, str, str]] = []

    def check(name: str, fn) -> None:  # type: ignore[no-untyped-def]
        try:
            ok, detail = fn()
        except Exception as exc:  # noqa: BLE001 — будь-яка помилка — це «не пройдено» з поясненням
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        results.append((ok, name, detail))

    def openrouter() -> tuple[bool, str]:
        key = os.getenv("OPENROUTER_API_KEY", "")
        if not key or key.startswith("sk-or-v1-..."):
            return False, "OPENROUTER_API_KEY не задано в .env"
        r = httpx.get("https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {key}"}, timeout=20)
        if r.status_code != 200:
            return False, f"OpenRouter відповів {r.status_code}"
        d = r.json().get("data", {})
        return True, f"ліміт ${d.get('limit')}, залишок ${d.get('limit_remaining')}"

    def gmail() -> tuple[bool, str]:
        a, p = os.getenv("GMAIL_ADDRESS", ""), os.getenv("GMAIL_APP_PASSWORD", "")
        if not a or not p:
            return False, "GMAIL_ADDRESS / GMAIL_APP_PASSWORD не задано в .env"
        m = imaplib.IMAP4_SSL("imap.gmail.com")
        m.login(a, p)
        labels = Labels.from_env()
        missing = [lb for lb in (labels.inbox, labels.ok, labels.bad) if m.select(f'"{imap_utf7(lb)}"')[0] != "OK"]
        m.logout()
        return (not missing), ("вхід і мітки — гаразд" if not missing else f"немає міток: {', '.join(missing)}")

    def database() -> tuple[bool, str]:
        if not DB.exists():
            return False, "бази немає — виконайте `verifier prepare-demo`"
        src = Sources(DB)
        n = src.one("SELECT COUNT(*) AS n FROM contracts")
        return bool(n and n["n"]), f"{DB} · звітів майданчиків: {len(src.all('SELECT * FROM platform_reports'))}"

    def documents() -> tuple[bool, str]:
        need = ["Акт_АКТ-2611-01_Google.pdf", "Рахунок_РАХ-2611-01_Google.pdf", "Акт_АКТ-2611-02_Meta_скан.pdf"]
        missing = [f for f in need if not (DATA / "mail_attachments" / f).exists()]
        return (not missing), ("3 документи для листів на місці" if not missing else f"немає: {', '.join(missing)}")

    def fonts() -> tuple[bool, str]:
        f = Path("/System/Library/Fonts/Supplemental/Arial.ttf")
        return f.exists(), "Arial для генерації PDF" if f.exists() else "немає Arial.ttf (потрібен для `verifier gen`)"

    check("OpenRouter", openrouter)
    check("Gmail", gmail)
    check("База ERP/CRM", database)
    check("Документи демо", documents)
    check("Шрифти", fonts)
    for ok, name, detail in results:
        console.print(f"  {'[green]✓[/]' if ok else '[red]✗[/]'} [bold]{name}[/] — {detail}")
    bad = [r for r in results if not r[0]]
    console.print("[green]Усе готово до демо.[/]" if not bad else f"[red]Не готово: {len(bad)}[/]")
    return 0 if not bad else 1


def cmd_dashboard(_: argparse.Namespace, __: LLMClient | None) -> int:
    app = Path(__file__).with_name("dashboard.py")
    env = {**os.environ, "VERIFIER_DB": str(DB.resolve())}
    return subprocess.call([sys.executable, "-m", "streamlit", "run", str(app), "--server.headless", "true",
                            "--browser.gatherUsageStats", "false"], env=env)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="verifier", description="Нейро-символьна верифікація звітності")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed", help="наповнити зовнішні джерела (ERP-система, CRM-система) демо-даними"
                   ).set_defaults(func=lambda a, _: cmd_seed(a))
    sub.add_parser("gen", help="згенерувати демо-документи").set_defaults(func=lambda a, _: cmd_gen(a))
    v = sub.add_parser("verify", help="перевірити один документ")
    v.add_argument("file")
    v.add_argument("--type", choices=[t.value for t in DocType],
                   help="примусовий тип: " + "; ".join(f"{t.value} — {DOC_TYPE_UA[t].lower()}" for t in DocType))
    v.set_defaults(func=cmd_verify)
    w = sub.add_parser("watch", help="стежити за міткою в Gmail і перевіряти вкладення")
    w.add_argument("--every", type=float, help="інтервал опитування, с (за замовчуванням 15)")
    w.add_argument("--once", action="store_true", help="один цикл перевірки і вихід")
    w.set_defaults(func=cmd_watch)
    sub.add_parser("prepare-demo", help="обнулити й підготувати стартовий стан демо (звіти, Reddit-пакет)"
                   ).set_defaults(func=cmd_prepare_demo)
    sub.add_parser("stage-mail", help="покласти 3 демо-листи «від агенції» у власні «Вхідні» (без надсилання)"
                   ).set_defaults(func=cmd_stage_mail)
    sub.add_parser("dashboard", help="відкрити живий дашборд у браузері").set_defaults(func=cmd_dashboard)
    sub.add_parser("doctor", help="самоперевірка перед демо: ключ, пошта, мітки, база, документи"
                   ).set_defaults(func=cmd_doctor)
    return p


def main(argv: list[str] | None = None, llm: LLMClient | None = None) -> int:
    load_dotenv(Path.cwd() / ".env")
    args = build_parser().parse_args(argv)
    return int(args.func(args, llm))


def entrypoint() -> None:
    raise SystemExit(main())
