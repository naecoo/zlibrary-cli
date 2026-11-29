"""Rich rendering for humans. ``--json`` output never goes through here."""

from __future__ import annotations

import json
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .models import Book, DownloadResult, SearchPage, Variant

console = Console()
err_console = Console(stderr=True)


def emit_json(payload: Any) -> None:
    console.print_json(json.dumps(payload, ensure_ascii=False))


def human_bytes(num: float) -> str:
    num = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} GB"


def warn(message: str) -> None:
    err_console.print(f"[yellow]![/yellow] {message}")


def fail(message: str) -> None:
    err_console.print(f"[red]✗[/red] {message}")


def ok(message: str) -> None:
    console.print(f"[green]✓[/green] {message}")


def render_search(page: SearchPage) -> None:
    if not page.books:
        warn(f"No results for {page.query!r}.")
        return

    table = Table(
        title=f"{page.total:,} matches for [bold]{page.query}[/bold] — page {page.page}",
        title_justify="left",
        header_style="bold cyan",
        expand=False,
        pad_edge=False,
    )
    table.add_column("#", justify="right", style="dim", width=3)
    table.add_column("Title", overflow="fold", max_width=52)
    table.add_column("Author", overflow="fold", max_width=26, style="magenta")
    table.add_column("Year", width=4, style="dim")
    table.add_column("Lang", width=8, style="dim")
    table.add_column("Fmt", width=5, style="green")
    table.add_column("Size", width=8, justify="right", style="dim")
    table.add_column("Ref", style="bright_black", overflow="fold")

    for index, book in enumerate(page.books, 1):
        table.add_row(
            str(index),
            book.title or "—",
            book.author or "—",
            book.year or "",
            (book.language or "")[:8],
            (book.extension or "").upper(),
            book.filesize or "",
            book.ref,
        )
    console.print(table)
    console.print("[dim]Download: zlib download <ref|url> [--format epub][/dim]")


def render_book(book: Book, variants: list[Variant] | None = None) -> None:
    lines = [
        f"[bold]{book.title}[/bold]",
        f"[magenta]{book.author or 'unknown author'}[/magenta]",
        "",
    ]
    meta = [
        ("Year", book.year),
        ("Language", book.language),
        ("Publisher", book.publisher),
        ("Pages", book.pages),
        ("ISBN", book.isbn),
        (
            "Formats",
            ", ".join(v.extension.upper() for v in variants) if variants else book.extension,
        ),
        ("Size", book.filesize),
        ("Rating", book.rating),
        ("Categories", book.categories),
        ("Ref", book.ref),
        ("URL", book.url),
    ]
    lines += [f"[dim]{label:<11}[/dim]{value}" for label, value in meta if value]
    if book.description:
        description = book.description.replace("\n", " ")
        if len(description) > 900:
            description = description[:900] + "…"
        lines += ["", description]
    console.print(Panel("\n".join(lines), border_style="cyan", expand=False))


def render_variants(book: Book, variants: list[Variant]) -> None:
    title = book.title if len(book.title) <= 48 else book.title[:47] + "…"
    table = Table(title=f"Formats — {title}", title_justify="left", header_style="bold cyan")
    table.add_column("Format", style="green")
    table.add_column("Size", justify="right", style="dim")
    for variant in variants:
        table.add_row(variant.extension.upper(), variant.size or "—")
    console.print(table)


def render_download(result: DownloadResult) -> None:
    if result.skipped:
        ok(f"Already downloaded: {result.path}")
        return
    size = human_bytes(result.bytes)
    ok(f"Downloaded [bold]{result.book.title}[/bold] ({result.extension.upper()}, {size})")
    console.print(f"  [dim]→[/dim] {result.path}")


def render_profile(user: dict[str, Any]) -> None:
    left = user.get("downloads_limit")
    used = user.get("downloads_today")
    quota = "—"
    if isinstance(left, (int, str)) and isinstance(used, (int, str)):
        try:
            quota = f"{int(left) - int(used)} / {left} left today"
        except ValueError:
            pass
    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_row("[dim]Name[/dim]", str(user.get("name") or "—"))
    table.add_row("[dim]Email[/dim]", str(user.get("email") or "—"))
    table.add_row("[dim]Downloads[/dim]", quota)
    table.add_row("[dim]Kindle[/dim]", str(user.get("kindle_email") or "—"))
    console.print(Panel(table, title="Z-Library account", border_style="green", expand=False))


def render_report(title: str, rows: list[tuple[str, str, bool]]) -> None:
    table = Table(title=title, title_justify="left", show_header=False, box=None)
    table.add_column("Check")
    table.add_column("Detail")
    for name, detail, good in rows:
        marker = Text("✓", style="green") if good else Text("✗", style="red")
        table.add_row(f"{marker} {name}", detail)
    console.print(table)
