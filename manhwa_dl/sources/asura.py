from __future__ import annotations

import re
import time
from typing import Any

from curl_cffi import requests as cffi_requests

from manhwa_dl.sources.base import BaseSource, ChapterInfo, PageInfo, SeriesInfo
from manhwa_dl.utils import is_client_error, retry_delay

API_BASE = "https://api.asurascans.com/api"

# Matches the 8-character hex UUID appended to series slugs in web URLs,
# e.g. "solo-leveling-d75ad672" → "solo-leveling".
# The chapters/pages API endpoint uses the base slug without this suffix.
_UUID_SUFFIX = re.compile(r"-[0-9a-f]{8}$")
_SLUG_RE = re.compile(r"/(?:series|comics)/([^/?#]+)")


class AsuraSource(BaseSource):
    """Source handler for asurascans.com / asuracomic.net."""

    DOMAIN = "asurascans.com"
    IMAGE_REFERER = "https://asurascans.com/"

    def __init__(self, config: Any) -> None:
        super().__init__(config)
        self._session = cffi_requests.Session()
        self._series_cache: dict[str, dict] = {}

    def __del__(self) -> None:
        try:
            self._session.close()
        except Exception:
            pass

    @classmethod
    def supports(cls, url: str) -> bool:
        return any(d in url for d in ("asurascans.com", "asuracomic.net"))

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _slug(self, url: str) -> str:
        """Extract the full series slug (including UUID suffix) from a URL."""
        m = _SLUG_RE.search(url)
        if not m:
            raise ValueError(f"Cannot extract series slug from URL: {url!r}")
        return m.group(1)

    def _base_slug(self, slug: str) -> str:
        """Strip the trailing 8-char hex UUID suffix used in chapter-pages URLs.

        Series/chapter-list endpoints accept the full slug; the chapter-pages
        endpoint requires the base slug without the suffix.
        """
        return _UUID_SUFFIX.sub("", slug)

    def _get(self, path: str, **kwargs: Any) -> Any:
        url = f"{API_BASE}/{path}"
        retries = self.config.retries
        for attempt in range(retries + 1):
            try:
                resp = self._session.get(
                    url, impersonate="chrome", timeout=self.config.timeout, **kwargs
                )
                resp.raise_for_status()
                return resp.json()
            except Exception as exc:
                if is_client_error(exc) or attempt >= retries:
                    raise
                time.sleep(retry_delay(exc, attempt))

    def _series(self, series_url: str) -> dict:
        """Fetch and cache the series metadata dict, keyed by full slug."""
        slug = self._slug(series_url)
        if slug not in self._series_cache:
            data = self._get(f"series/{slug}")
            if not isinstance(data, dict):
                raise ValueError(f"Unexpected non-dict response for slug {slug!r}")

            # The API alternates between {"series": {...}} and {"data": {...}}.
            # When the outer key is "data", the value may itself be a wrapper
            # containing a nested "series" dict.
            candidate = data.get("series") or data.get("data")
            if isinstance(candidate, dict) and "title" not in candidate:
                candidate = candidate.get("series") or candidate

            if not isinstance(candidate, dict) or "title" not in candidate:
                raise ValueError(
                    f"Cannot locate series data for slug {slug!r}. "
                    f"Top-level keys: {list(data.keys())}"
                )
            self._series_cache[slug] = candidate
        return self._series_cache[slug]

    # ------------------------------------------------------------------
    # BaseSource implementation
    # ------------------------------------------------------------------

    def get_series_title(self, series_url: str) -> str:
        return self._series(series_url)["title"]

    def get_series_info(self, series_url: str) -> SeriesInfo:
        s = self._series(series_url)
        genres = [g["name"] for g in (s.get("genres") or []) if g.get("name")]
        return SeriesInfo(
            title=s.get("title", ""),
            description=s.get("description", "") or "",
            status=s.get("status", "") or "",
            genres=genres,
            cover_url=s.get("cover", "") or "",
            chapter_count=s.get("chapter_count") or 0,
        )

    def get_chapter_list(self, series_url: str) -> list[ChapterInfo]:
        slug = self._slug(series_url)
        data = self._get(f"series/{slug}/chapters")

        chapters: list[ChapterInfo] = []
        for item in data.get("data") or []:
            raw_num = item.get("number")
            chapter_slug = item.get("slug")
            if raw_num is None or not chapter_slug:
                continue
            try:
                number = float(raw_num)
            except (ValueError, TypeError):
                continue
            chapters.append(
                ChapterInfo(
                    number=number,
                    title=item.get("title") or None,
                    url=f"https://asurascans.com/series/{slug}/chapter/{number}",
                    series=slug,
                    hid=chapter_slug,
                )
            )

        return sorted(chapters, key=lambda c: c.number)

    def get_page_list(self, chapter: ChapterInfo) -> list[PageInfo]:
        # The chapter-pages endpoint uses the base slug (UUID suffix stripped).
        base_slug = self._base_slug(chapter.series)
        data = self._get(f"series/{base_slug}/chapters/{chapter.hid}")
        pages = (data.get("data") or {}).get("chapter", {}).get("pages") or []
        return [
            PageInfo(index=i, url=p["url"], chapter=chapter)
            for i, p in enumerate(pages)
            if p.get("url")
        ]
