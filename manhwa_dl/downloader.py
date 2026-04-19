from __future__ import annotations

import logging
import os
import random
import time
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from rich.console import Console
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TaskID,
    TextColumn,
    TimeRemainingColumn,
)
from rich.table import Column

from manhwa_dl.config import CONFIG_DIR
from manhwa_dl.sources.base import BaseSource, ChapterInfo, PageInfo
from manhwa_dl.utils import cbz_path, image_filename, is_client_error, retry_delay, sanitize_filename

console = Console()

# Responses smaller than this are almost certainly CDN error pages, not images.
_MIN_IMAGE_BYTES = 512


# ── Logging ───────────────────────────────────────────────────────────────────

_log: logging.Logger | None = None


def _get_log() -> logging.Logger:
    global _log
    if _log is not None:
        return _log
    logger = logging.getLogger("manhwa_dl")
    if logger.handlers:
        _log = logger
        return logger
    logger.setLevel(logging.DEBUG)
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(CONFIG_DIR / "download.log", encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(
            logging.Formatter(
                "%(asctime)s  %(levelname)-8s  %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        logger.addHandler(fh)
    except OSError:
        logger.addHandler(logging.NullHandler())
    _log = logger
    return logger


# ── Lockfile ──────────────────────────────────────────────────────────────────

# A lock older than this is assumed stale (process crashed / machine rebooted).
_LOCK_STALE_MINUTES = 120


class _SeriesLock:
    """Advisory per-series lockfile.

    Prevents two concurrent manhwa-dl instances from racing on the same series
    directory.  Uses mtime as the staleness signal — no platform-specific PID
    checks required.
    """

    def __init__(self, series_dir: Path) -> None:
        self._path = series_dir / ".lock"

    def __enter__(self) -> _SeriesLock:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            if self._path.exists():
                age_min = (time.time() - self._path.stat().st_mtime) / 60
                if age_min < _LOCK_STALE_MINUTES:
                    raise RuntimeError(
                        f"Another download session appears active "
                        f"(lock is {age_min:.0f} min old).\n"
                        f"If that session crashed, delete: {self._path}"
                    )
                _get_log().warning(
                    "Removing stale lock (%.0f min old): %s", age_min, self._path
                )
                self._path.unlink(missing_ok=True)
            self._path.write_text(str(os.getpid()), encoding="utf-8")
        except RuntimeError:
            raise
        except OSError as exc:
            # Filesystem issue — log and proceed without the lock rather than
            # blocking the entire download.
            _get_log().warning("Cannot acquire lock file, proceeding unlocked: %s", exc)
        return self

    def __exit__(self, *_: object) -> None:
        try:
            self._path.unlink(missing_ok=True)
        except OSError:
            pass


# ── Chapter stats ─────────────────────────────────────────────────────────────


@dataclass
class _ChapterStats:
    pages: int = 0
    bytes_total: int = 0
    t0: float = field(default_factory=time.monotonic)

    def record(self, n_bytes: int) -> None:
        self.pages += 1
        self.bytes_total += n_bytes

    @property
    def speed_str(self) -> str:
        elapsed = time.monotonic() - self.t0
        if elapsed < 0.3 or self.bytes_total == 0:
            return ""
        bps = self.bytes_total / elapsed
        if bps >= 1_048_576:
            return f"{bps / 1_048_576:.1f} MB/s"
        if bps >= 1024:
            return f"{bps / 1024:.0f} KB/s"
        return f"{bps:.0f} B/s"

    @property
    def size_str(self) -> str:
        b = self.bytes_total
        return f"{b / 1_048_576:.1f} MB" if b >= 1_048_576 else f"{b / 1024:.0f} KB"

    @property
    def elapsed_str(self) -> str:
        s = time.monotonic() - self.t0
        return f"{s:.1f}s" if s < 60 else f"{int(s // 60)}m {int(s % 60)}s"


# ── Progress helpers ──────────────────────────────────────────────────────────


def _make_comic_info(series_title: str, chapter: ChapterInfo) -> str:
    root = ET.Element("ComicInfo")
    ET.SubElement(root, "Series").text = series_title
    ET.SubElement(root, "Number").text = f"{chapter.number:g}"
    if chapter.title:
        ET.SubElement(root, "Title").text = chapter.title
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode")


def _make_progress(c: Console) -> Progress:
    return Progress(
        SpinnerColumn("dots"),
        TextColumn("{task.description}", table_column=Column(min_width=22, no_wrap=True)),
        BarColumn(bar_width=28, complete_style="cyan bold", finished_style="green"),
        MofNCompleteColumn(),
        TextColumn("[dim]{task.fields[unit]}[/dim]", table_column=Column(min_width=10)),
        TextColumn("{task.fields[extra]}", table_column=Column(min_width=16, no_wrap=True)),
        TimeRemainingColumn(compact=True, elapsed_when_finished=True),
        console=c,
        refresh_per_second=12,
    )


def _overall_extra(n_skipped: int, n_failed: int) -> str:
    parts: list[str] = []
    if n_skipped:
        parts.append(f"[dim]{n_skipped} skipped[/dim]")
    if n_failed:
        parts.append(f"[red]{n_failed} failed[/red]")
    return "  ·  ".join(parts)


# ── Downloader ────────────────────────────────────────────────────────────────


class Downloader:
    def __init__(self, source: BaseSource, output_dir: str, workers: int = 4) -> None:
        self.source = source
        self.output_dir = Path(output_dir)
        self.workers = workers
        self._log = _get_log()

    def run(
        self,
        series_url: str,
        chapter_start: Optional[float] = None,
        chapter_end: Optional[float] = None,
    ) -> None:
        # ── Fetch chapter list ────────────────────────────────────────────────
        try:
            with console.status("[bold]Fetching chapter list…[/bold]"):
                series_title = self.source.get_series_title(series_url)
                all_chapters = self.source.get_chapter_list(series_url)
        except Exception as exc:
            console.print(f"  [red]Failed to fetch chapter list:[/red] {exc}")
            self._log.error("Chapter list fetch failed for %s: %s", series_url, exc, exc_info=True)
            return

        chapters = self._filter_chapters(all_chapters, chapter_start, chapter_end)
        self._run_download(series_title, chapters)

    def run_selected(self, series_title: str, chapters: list[ChapterInfo]) -> None:
        """Download a pre-selected list of chapters (skips fetch + filter steps)."""
        self._run_download(series_title, chapters)

    def _run_download(self, series_title: str, chapters: list[ChapterInfo]) -> None:
        series_dir = self.output_dir / sanitize_filename(series_title)
        exists = {
            ch.number: cbz_path(self.output_dir, series_title, ch.number).exists()
            for ch in chapters
        }
        pending = [ch for ch in chapters if not exists[ch.number]]
        n_skipped = sum(1 for v in exists.values() if v)

        # ── Header ────────────────────────────────────────────────────────────
        parts: list[str] = [f"[bold cyan]{series_title}[/bold cyan]"]
        if pending:
            parts.append(f"[green]{len(pending)} to download[/green]")
        if n_skipped:
            parts.append(f"[dim]{n_skipped} already exist[/dim]")
        console.print("  " + "  ·  ".join(parts))

        if not pending:
            console.print("  [dim]Nothing to do.[/dim]")
            return

        for ch in chapters:
            if exists[ch.number]:
                console.print(f"  [dim]─  Ch {ch.number}[/dim]")
        if n_skipped:
            console.print()

        # ── Lock + download loop ──────────────────────────────────────────────
        downloaded = failed = 0
        try:
            with _SeriesLock(series_dir):
                with _make_progress(console) as progress:
                    overall_id = progress.add_task(
                        "[bold]Overall[/bold]",
                        total=len(pending),
                        unit="chapters",
                        extra=_overall_extra(n_skipped, 0),
                    )
                    chapter_id = progress.add_task(
                        "", total=1, unit="pages", extra="", visible=False
                    )

                    for ch in pending:
                        try:
                            stats = self._download_chapter(
                                ch, series_title, progress, chapter_id
                            )
                            downloaded += 1
                            self._log.info(
                                "Ch %.1f complete — %d pages, %s, %s",
                                ch.number, stats.pages, stats.size_str, stats.elapsed_str,
                            )
                            progress.console.print(
                                f"  [green]✓[/green]  [bold]Ch {ch.number}[/bold]"
                                f"  [dim]{stats.pages} pages · {stats.size_str}"
                                f" · {stats.elapsed_str}[/dim]"
                            )
                        except Exception as exc:
                            failed += 1
                            self._log.error(
                                "Ch %.1f failed: %s", ch.number, exc, exc_info=True
                            )
                            progress.console.print(
                                f"  [red]✗[/red]  [bold]Ch {ch.number}[/bold]"
                                f"  [red]{type(exc).__name__}: {exc}[/red]"
                            )
                        finally:
                            progress.update(
                                overall_id,
                                advance=1,
                                extra=_overall_extra(n_skipped, failed),
                            )
                            progress.update(chapter_id, visible=False)

        except RuntimeError as exc:
            console.print(f"\n  [red]Cannot start download:[/red] {exc}")
            return

        # ── Summary ───────────────────────────────────────────────────────────
        console.print()
        summary: list[str] = [f"[bold cyan]{series_title}[/bold cyan]"]
        if downloaded:
            summary.append(f"[green]{downloaded} downloaded[/green]")
        if n_skipped:
            summary.append(f"[dim]{n_skipped} skipped[/dim]")
        if failed:
            summary.append(f"[bold red]{failed} failed[/bold red]")
        console.print("  " + "  ·  ".join(summary))
        self._log.info(
            "Run complete for %r — %d downloaded, %d skipped, %d failed",
            series_title, downloaded, n_skipped, failed,
        )

    def _download_chapter(
        self,
        chapter: ChapterInfo,
        series_title: str,
        progress: Progress,
        chapter_id: TaskID,
    ) -> _ChapterStats:
        dest = cbz_path(self.output_dir, series_title, chapter.number)
        tmp = dest.with_suffix(".tmp.cbz")
        dest.parent.mkdir(parents=True, exist_ok=True)

        # Explicitly remove any stale .tmp.cbz from a previously interrupted run
        # so we start clean rather than silently overwriting a partial archive.
        if tmp.exists():
            self._log.warning("Removing stale %s from previous interrupted run", tmp.name)
            tmp.unlink()

        pages = self._fetch_page_list(chapter)

        stats = _ChapterStats()
        progress.update(
            chapter_id,
            description=f"  [cyan]Ch {chapter.number}[/cyan]",
            total=len(pages),
            completed=0,
            extra="",
            visible=True,
        )

        results: dict[str, bytes] = {}
        try:
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                futures = {
                    pool.submit(self._fetch_with_retry, page): page for page in pages
                }
                for future in as_completed(futures):
                    page = futures[future]
                    data = future.result()
                    results[image_filename(page.index, page.url)] = data
                    stats.record(len(data))
                    progress.update(chapter_id, advance=1, extra=stats.speed_str)

            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as zf:
                zf.writestr("ComicInfo.xml", _make_comic_info(series_title, chapter))
                for name in sorted(results):
                    zf.writestr(name, results[name])

            # replace() is atomic on POSIX and handles pre-existing dest on Windows;
            # rename() would raise FileExistsError on Windows if dest already exists.
            tmp.replace(dest)

        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise

        return stats

    def _fetch_page_list(self, chapter: ChapterInfo) -> list[PageInfo]:
        """Fetch the page manifest with the same retry policy as image downloads."""
        retries = self.source.config.retries
        for attempt in range(retries + 1):
            try:
                return self.source.get_page_list(chapter)
            except Exception as exc:
                if is_client_error(exc) or attempt >= retries:
                    raise
                delay = retry_delay(exc, attempt)
                self._log.warning(
                    "Page manifest fetch failed (attempt %d/%d), retry in %.1fs: %s",
                    attempt + 1, retries + 1, delay, exc,
                )
                time.sleep(delay)
        raise RuntimeError("unreachable")  # pragma: no cover

    def _fetch_with_retry(self, page: PageInfo) -> bytes:
        from curl_cffi import requests as cffi_requests

        extra: dict = {}
        if self.source.IMAGE_REFERER:
            extra["headers"] = {"Referer": self.source.IMAGE_REFERER}

        retries = self.source.config.retries
        for attempt in range(retries + 1):
            try:
                resp = cffi_requests.get(
                    page.url,
                    impersonate="chrome",
                    timeout=self.source.config.timeout,
                    **extra,
                )
                resp.raise_for_status()
                data = resp.content
                if len(data) < _MIN_IMAGE_BYTES:
                    raise ValueError(
                        f"Response too small ({len(data)} B) — likely a CDN error page"
                    )
                return data
            except Exception as exc:
                if is_client_error(exc) or attempt >= retries:
                    self._log.error(
                        "Image download failed (page %d): %s", page.index, exc
                    )
                    raise
                delay = retry_delay(exc, attempt)
                self._log.warning(
                    "Retrying page %d (attempt %d/%d) in %.1fs: %s",
                    page.index, attempt + 1, retries + 1, delay, exc,
                )
                time.sleep(delay)

        raise RuntimeError("unreachable")  # pragma: no cover

    @staticmethod
    def _filter_chapters(
        chapters: list[ChapterInfo],
        start: Optional[float],
        end: Optional[float],
    ) -> list[ChapterInfo]:
        result = chapters
        if start is not None:
            result = [c for c in result if c.number >= start]
        if end is not None:
            result = [c for c in result if c.number <= end]
        return result
