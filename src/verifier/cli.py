"""Команди терміналу: `uv run verifier <команда>`.

  seed                    — наповнити базу ERP/CRM демо-даними (обнуляє її)
  gen                     — згенерувати звіти-заглушки, акти й рахунки агенції
  verify ФАЙЛ [--type T]  — перевірити один документ і записати протокол
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from dotenv import load_dotenv

from . import demo_data
from .cascade import CascadeRoutingSystem
from .console import console, reporter, show_result
from .llm import TIERS, LLMClient, ModelCallError, OpenRouterClient
from .models import DocType
from .pipeline import process_file
from .sources import Sources

DATA = Path("data")
DB = DATA / "db" / "verifier.sqlite"
OUT = Path("output")


def _sources() -> Sources:
    return Sources(DB)


def cmd_seed(_: argparse.Namespace) -> int:
    src = _sources()
    demo_data.seed_sources(src)
    console.print(f"[green]База ERP/CRM наповнена:[/] {demo_data.COMPANY['name']} · агенція {demo_data.AGENCY['name']} · "
                  f"договір {demo_data.CONTRACT['number']} · медіаплан {len(demo_data.MEDIAPLAN)} майданчики · "
                  f"CRM {sum(demo_data.CRM_COUNTS.values())} реєстрацій → {DB}")
    return 0


def cmd_gen(_: argparse.Namespace) -> int:
    reports = demo_data.write_reports(DATA / "reports")
    docs = demo_data.write_documents(DATA / "mail_attachments")
    for p in [*reports, *docs.values()]:
        console.print(f"  [dim]створено[/] {p}")
    return 0


def cmd_verify(args: argparse.Namespace, llm: LLMClient | None) -> int:
    path = Path(args.file)
    if not path.exists():
        console.print(f"[red]Файл не знайдено:[/] {path}")
        return 2
    try:
        client = llm or OpenRouterClient()
    except ModelCallError as exc:
        console.print(f"[red]{exc}[/]")
        return 2
    cascade = CascadeRoutingSystem(client, _sources(), report=reporter,
                                   crm_threshold=float(os.getenv("CRM_THRESHOLD", "0.25")))
    console.rule(f"[bold]{path.name}")
    console.print("[dim]Каскад: " + " → ".join(f"Tier {t.tier} {t.title}" for t in TIERS.values()) + "[/]")
    try:
        entity, out = process_file(cascade, path, OUT, doc_type=DocType(args.type) if args.type else None)
    except ModelCallError as exc:
        console.print(f"[bold red]Збій моделі або мережі:[/] {exc}")
        console.print("[dim]Документ не перевірено; подію записано в журнал аудиту в папці output/.[/]")
        return 1
    show_result(entity, str(out))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="verifier", description="Нейро-символьна верифікація звітності")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed", help="наповнити базу ERP/CRM демо-даними")
    sub.add_parser("gen", help="згенерувати демо-документи")
    v = sub.add_parser("verify", help="перевірити один документ")
    v.add_argument("file")
    v.add_argument("--type", choices=[t.value for t in DocType], help="примусовий тип документа")
    return p


def main(argv: list[str] | None = None, llm: LLMClient | None = None) -> int:
    load_dotenv(Path.cwd() / ".env")
    args = build_parser().parse_args(argv)
    if args.cmd == "seed":
        return cmd_seed(args)
    if args.cmd == "gen":
        return cmd_gen(args)
    return cmd_verify(args, llm)


def entrypoint() -> None:
    raise SystemExit(main())
