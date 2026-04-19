from __future__ import annotations

import random
import re
from pathlib import Path


_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_SPACES = re.compile(r"\s+")


def sanitize_filename(name: str) -> str:
    """Remove filesystem-unsafe characters and collapse whitespace."""
    name = _UNSAFE.sub("", name)
    name = _SPACES.sub(" ", name).strip()
    return name or "untitled"


def _chapter_stem(chapter: float) -> str:
    return f"ch{chapter:06.1f}".rstrip("0").rstrip(".")


def chapter_dir(base: Path, series: str, chapter: float) -> Path:
    return base / sanitize_filename(series) / _chapter_stem(chapter)


def cbz_path(base: Path, series: str, chapter: float) -> Path:
    return base / sanitize_filename(series) / f"{_chapter_stem(chapter)}.cbz"


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def image_filename(index: int, url: str) -> str:
    """Zero-padded image filename derived from index + URL extension."""
    ext = Path(url.split("?")[0]).suffix or ".jpg"
    return f"{index:04d}{ext}"


def is_client_error(exc: BaseException) -> bool:
    """Return True for HTTP 4xx errors that must not be retried.

    429 Too Many Requests is excluded — use retry_delay() which applies a
    longer backoff for rate-limit responses.
    """
    resp = getattr(exc, "response", None)
    if resp is None:
        return False
    try:
        code = int(resp.status_code)
        return 400 <= code < 500 and code != 429
    except (AttributeError, TypeError, ValueError):
        return False


def retry_delay(exc: BaseException, attempt: int) -> float:
    """Seconds to wait before the next retry attempt.

    Respects Retry-After for 429 responses; falls back to exponential backoff.
    """
    resp = getattr(exc, "response", None)
    if resp is not None:
        try:
            if int(resp.status_code) == 429:
                ra = (getattr(resp, "headers", {}) or {}).get("Retry-After")
                return float(ra) if ra else 60.0
        except (TypeError, ValueError):
            pass
    return 2 ** attempt + random.uniform(0, 1)
