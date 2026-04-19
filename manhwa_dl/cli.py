from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from manhwa_dl import __version__
from manhwa_dl.config import CONFIG_FILE, Config, DEFAULT_OUTPUT_DIR
from manhwa_dl.downloader import Downloader
from manhwa_dl.sources import SOURCES, get_source_for_url
from manhwa_dl.sources.base import BaseSource, ChapterInfo, SeriesInfo

app = typer.Typer(
    name="manhwa-dl",
    help="Download manhwa chapters from supported sources.",
    no_args_is_help=False,
)
config_app = typer.Typer(help="Manage configuration.", invoke_without_command=True)
app.add_typer(config_app, name="config")

console = Console()

# ── Chapter selection ─────────────────────────────────────────────────────────

_RANGE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)$")


def _parse_chapter_selection(
    chapters: list[ChapterInfo], selection: str
) -> list[ChapterInfo]:
    """Parse a selection string into a filtered chapter list.

    Accepted formats: "all", "5", "1,3,5", "1-10", "1-10,50,100-206".
    """
    selection = selection.strip()
    if not selection or selection.lower() == "all":
        return list(chapters)

    available = {ch.number: ch for ch in chapters}
    selected: set[float] = set()

    for part in selection.split(","):
        part = part.strip()
        if not part:
            continue
        m = _RANGE_RE.match(part)
        if m:
            lo, hi = float(m.group(1)), float(m.group(2))
            selected.update(n for n in available if lo <= n <= hi)
        else:
            try:
                selected.add(float(part))
            except ValueError:
                raise ValueError(f"Invalid chapter number or range: {part!r}")

    missing = selected - set(available)
    if missing:
        console.print(
            f"  [yellow]Warning: {len(missing)} chapter(s) not available: "
            + ", ".join(f"{n:g}" for n in sorted(missing))
            + "[/yellow]"
        )

    return [ch for ch in chapters if ch.number in selected]


def _display_chapters_grid(chapters: list[ChapterInfo]) -> None:
    """Show chapter numbers in a compact grid — 15 per row."""
    console.print(f"  [dim]{len(chapters)} chapters available:[/dim]\n")
    per_row = 15
    for i in range(0, len(chapters), per_row):
        row = chapters[i : i + per_row]
        console.print(
            "  " + "  ".join(f"[cyan]{ch.number:g}[/cyan]" for ch in row)
        )
    console.print()


# ── Interactive mode ──────────────────────────────────────────────────────────


def _interactive_mode() -> None:
    console.print(
        f"\n[bold cyan]manhwa-dl[/bold cyan] [dim]{__version__}  —  interactive mode  "
        "(Ctrl+C to exit)[/dim]\n"
    )
    cfg = Config.load()

    while True:
        url = typer.prompt("  Series URL").strip()
        if not url:
            continue

        source_cls = get_source_for_url(url)
        if source_cls is None:
            console.print("  [red]No supported source for this URL.[/red]")
            console.print(
                "  Supported domains: "
                + ", ".join(cls.DOMAIN for cls in SOURCES.values())
            )
            continue

        source = source_cls(cfg)
        try:
            with console.status("  Fetching series info…"):
                series_title = source.get_series_title(url)
                chapters = source.get_chapter_list(url)
        except Exception as exc:
            console.print(f"  [red]Error fetching series:[/red] {exc}")
            continue

        console.print(
            f"\n  [bold cyan]{series_title}[/bold cyan]  "
            f"[dim]{len(chapters)} chapters[/dim]\n"
        )
        _display_chapters_grid(chapters)

        raw = typer.prompt(
            '  Select chapters  (e.g. "all" / "1-10" / "1,5,10,50-100")'
        ).strip()

        try:
            selected = _parse_chapter_selection(chapters, raw)
        except ValueError as exc:
            console.print(f"  [red]Invalid selection:[/red] {exc}")
            continue

        if not selected:
            console.print("  [yellow]No chapters matched.[/yellow]")
            continue

        console.print()
        downloader = Downloader(source=source, output_dir=cfg.output_dir, workers=4)
        downloader.run_selected(series_title, selected)

        console.print()
        again = typer.confirm("  Download another series?", default=False)
        if not again:
            break
        console.print()


# ── Setup helpers ─────────────────────────────────────────────────────────────


def _first_run_setup() -> None:
    console.print("[bold]Welcome to manhwa-dl![/bold] No config found — let's set one up.\n")
    raw = typer.prompt("Default download folder", default=str(DEFAULT_OUTPUT_DIR))
    output_dir = Path(raw).expanduser().resolve()
    cfg = Config(output_dir=str(output_dir))
    cfg.save()
    console.print(f"\n[green]Config saved[/green] → {CONFIG_FILE}")
    console.print(f"[dim]Downloads will go to:[/dim] {output_dir}\n")


def _resolve_source(url: str) -> BaseSource:
    source_cls = get_source_for_url(url)
    if source_cls is None:
        console.print(f"[red]No supported source found for:[/red] {url}")
        raise typer.Exit(1)
    return source_cls(Config.load())


def _print_info(info: SeriesInfo) -> None:
    console.print(f"\n[bold cyan]{info.title}[/bold cyan]")
    console.print(f"Status: [yellow]{info.status}[/yellow]  |  Chapters: [cyan]{info.chapter_count}[/cyan]")
    if info.genres:
        console.print(f"Genres: {', '.join(info.genres)}")
    if info.cover_url:
        console.print(f"Cover:  [dim]{info.cover_url}[/dim]")
    if info.description:
        desc = (
            info.description[:500].rsplit(" ", 1)[0] + "…"
            if len(info.description) > 500
            else info.description
        )
        console.print(f"\n{desc}")
    console.print()


# ── App callbacks ─────────────────────────────────────────────────────────────


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: bool = typer.Option(False, "--version", "-v", is_eager=True, help="Show version and exit."),
) -> None:
    if version:
        console.print(f"manhwa-dl {__version__}")
        raise typer.Exit()
    if not Config.is_configured():
        _first_run_setup()
    if ctx.invoked_subcommand is None:
        _interactive_mode()


# ── Commands ──────────────────────────────────────────────────────────────────


@app.command()
def download(
    url: str = typer.Argument(..., help="Series URL to download."),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Output directory (overrides config)."),
    chapter: Optional[float] = typer.Option(None, "--chapter", "-c", help="Download a single chapter by number."),
    start: Optional[float] = typer.Option(None, "--start", "-s", help="First chapter number to download."),
    end: Optional[float] = typer.Option(None, "--end", "-e", help="Last chapter number to download."),
    workers: int = typer.Option(4, "--workers", "-w", help="Concurrent image download workers."),
    info: bool = typer.Option(False, "--info", help="Print series info and exit without downloading."),
) -> None:
    """Download chapters from a manhwa series URL."""
    if chapter is not None:
        if start is not None or end is not None:
            console.print("[red]--chapter cannot be combined with --start or --end.[/red]")
            raise typer.Exit(1)
        start = end = chapter

    source = _resolve_source(url)

    if info:
        with console.status("Fetching series info…"):
            series_info = source.get_series_info(url)
        _print_info(series_info)
        raise typer.Exit()

    cfg = Config.load()
    out_dir = str(Path(output).expanduser().resolve()) if output else cfg.output_dir
    downloader = Downloader(source=source, output_dir=out_dir, workers=workers)
    downloader.run(url, chapter_start=start, chapter_end=end)


@app.command()
def chapters(
    url: str = typer.Argument(..., help="Series URL to list chapters for."),
) -> None:
    """List all available chapters for a series."""
    source = _resolve_source(url)

    with console.status("Fetching chapter list…"):
        chapter_list = source.get_chapter_list(url)

    table = Table(title="Available Chapters", show_lines=False)
    table.add_column("#", style="cyan", width=8)
    table.add_column("Title", style="white")

    for ch in chapter_list:
        table.add_row(f"{ch.number:g}", ch.title or "")

    console.print(table)


@app.command(name="sources")
def list_sources() -> None:
    """List all supported download sources."""
    table = Table(title="Supported Sources", show_lines=False)
    table.add_column("Name", style="cyan")
    table.add_column("Domain", style="white")

    for name, cls in SOURCES.items():
        table.add_row(name, cls.DOMAIN)

    console.print(table)


@config_app.callback()
def _config_default(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        cfg = Config.load()
        console.print(cfg)


@config_app.command("show")
def config_show() -> None:
    """Show the current configuration."""
    cfg = Config.load()
    console.print(cfg)


@config_app.command("set")
def config_set(
    key: str = typer.Argument(..., help="Config key (e.g. output-dir)."),
    value: str = typer.Argument(..., help="Value to set."),
) -> None:
    """Set a configuration value."""
    cfg = Config.load()
    cfg.set(key, value)
    cfg.save()
    console.print(f"[green]Set[/green] {key} = {value}")
