"""Вивід у термінал: кожен крок конвеєра в реальному часі (для демо)."""
from __future__ import annotations

import time
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .models import DOC_TYPE_UA, Decision, ReportEntity, decision_label

console = Console(highlight=False)

STAGE_STYLE = {
    "mail": ("✉", "bold cyan"), "parse": ("▦", "white"), "classify": ("◆", "white"),
    "tier0": ("T0", "bold green"), "tier1": ("T1", "bold yellow"), "tier2": ("T2", "bold magenta"),
    "dag": ("G", "bold blue"), "rule": ("", "red"), "route": ("→", "bold white"), "decision": ("■", "bold"),
}


def reporter(stage: str, msg: str, data: dict[str, Any]) -> None:  # noqa: ARG001
    icon, style = STAGE_STYLE.get(stage, ("·", "white"))
    if stage == "rule" and "УВАГА" in msg:
        style = "yellow"
    console.print(f"[dim]{time.strftime('%H:%M:%S')}[/dim] [{style}]{icon:>2}[/] [{style}]{msg}[/]")


def show_result(e: ReportEntity, out_dir: str) -> None:
    color = {"APPROVED": "green", "READY_TO_PAY": "green", "NEEDS_REVIEW": "yellow", "REJECTED": "red"}
    c = color.get(e.decision.value if e.decision else "", "white")
    t = Table(show_header=True, header_style="bold", box=None, padding=(0, 1))
    t.add_column("Рівень")
    t.add_column("Модель")
    t.add_column("Мета")
    t.add_column("с", justify="right")
    t.add_column("$", justify="right")
    for call in e.confidence.calls:
        t.add_row(f"Tier {call.tier}", call.model, call.purpose, f"{call.seconds:.1f}", f"{call.cost_usd:.5f}")
    problems = [r.message for r in e.dag.critical_failures + e.dag.warnings]
    body = (f"[bold {c}]{decision_label(e.decision, e.doc_type)}[/] · {DOC_TYPE_UA[e.doc_type]} · "
            f"Score {e.trust_score:.1f} · ${e.confidence.cost_usd:.4f} · {e.total_seconds:.1f} с\n"
            + ("\n".join(f"• {p}" for p in problems) + "\n" if problems else "")
            + f"[dim]Протокол: {out_dir}/protocol.html[/dim]")
    console.print(Panel(body, border_style=c, title=e.source_file))
    console.print(t)


def is_ok(e: ReportEntity) -> bool:
    return e.decision in {Decision.APPROVED, Decision.READY_TO_PAY}
