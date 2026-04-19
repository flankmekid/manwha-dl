from __future__ import annotations

import json as _json
import re
import time
from typing import Any

from curl_cffi import requests as cffi_requests

from manhwa_dl.sources.base import BaseSource, ChapterInfo, PageInfo, SeriesInfo
from manhwa_dl.utils import is_client_error, retry_delay

_API_BASES = [
    "https://api.comick.fun",
    "https://api.comick.io",
    "https://api.comick.app",
    "https://api.comick.dev",
]
CDN_BASE = "https://meo.comick.pictures"
# Domains to try when falling back to HTML scraping.
_PAGE_DOMAINS = ["comick.io", "comick.dev", "comick.fun", "comick.app"]

_SLUG_RE = re.compile(r"/comic/([^/?#]+)")
_NEXT_DATA_RE = re.compile(r'<script\s+id="__NEXT_DATA__"[^>]*>([^<]+)</script>')
_STATUS_MAP = {1: "Ongoing", 2: "Completed", 3: "Cancelled", 4: "Hiatus"}
_CHAPTER_LIMIT = 300


class ComickSource(BaseSource):
    """Source handler for comick.io / comick.fun / comick.dev."""

    DOMAIN = "comick.io"

    def __init__(self, config: Any) -> None:
        super().__init__(config)
        self._session = cffi_requests.Session()
        self._comic_cache: dict[str, dict] = {}
        self._api_base: str | None = None
        # Set to True after all API base probes fail to avoid re-probing each call.
        self._api_unavailable: bool = False
        # Chapters extracted from __NEXT_DATA__ during HTML scraping, keyed by slug.
        self._html_chapters: dict[str, list[dict]] = {}

    def __del__(self) -> None:
        try:
            self._session.close()
        except Exception:
            pass

    @classmethod
    def supports(cls, url: str) -> bool:
        return any(d in url for d in ("comick.io", "comick.fun", "comick.app", "comick.dev"))

    # ------------------------------------------------------------------
    # API helpers
    # ------------------------------------------------------------------

    def _slug(self, url: str) -> str:
        m = _SLUG_RE.search(url)
        if not m:
            raise ValueError(f"Cannot extract comic slug from URL: {url!r}")
        return m.group(1)

    def _resolve_api_base(self) -> str:
        """Return the first API base that returns valid JSON from /v1.0/genre."""
        if self._api_unavailable:
            raise RuntimeError("Comick JSON API is unavailable (all bases failed)")
        if self._api_base is not None:
            return self._api_base
        last_exc: Exception = RuntimeError("No API bases configured")
        for base in _API_BASES:
            try:
                resp = self._session.get(
                    f"{base}/v1.0/genre",
                    impersonate="chrome",
                    timeout=self.config.timeout,
                )
                if resp.status_code == 200:
                    resp.json()  # reject HTML/empty responses that aren't real API replies
                    self._api_base = base
                    return base
            except Exception as exc:
                last_exc = exc
        self._api_unavailable = True
        raise RuntimeError(
            f"Could not reach any Comick API endpoint {_API_BASES}: {last_exc}"
        )

    def _get(self, path: str, **kwargs: Any) -> Any:
        base = self._resolve_api_base()
        url = f"{base}{path}"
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

    # ------------------------------------------------------------------
    # HTML scraping fallback
    # ------------------------------------------------------------------

    def _fetch_page_props(self, url: str) -> dict:
        """Fetch a comick HTML page and extract its Next.js page props."""
        retries = self.config.retries
        last_exc: Exception = RuntimeError(f"Could not fetch {url}")
        for attempt in range(retries + 1):
            try:
                resp = self._session.get(
                    url, impersonate="chrome", timeout=self.config.timeout
                )
                resp.raise_for_status()
                m = _NEXT_DATA_RE.search(resp.text)
                if not m:
                    raise ValueError(f"No __NEXT_DATA__ found on page: {url}")
                return _json.loads(m.group(1)).get("props", {}).get("pageProps", {})
            except Exception as exc:
                if is_client_error(exc) or attempt >= retries:
                    raise
                last_exc = exc
                time.sleep(retry_delay(exc, attempt))
        raise last_exc

    def _comic_via_html(self, slug: str) -> dict:
        """Scrape the comic page for metadata and chapter list when the API is down.

        The comic index page and chapter pages both embed __NEXT_DATA__ with
        full chapter lists.  We try the comic index page first, then any
        English chapter link found in the HTML as a fallback.
        """
        for domain in _PAGE_DOMAINS:
            try:
                props = self._fetch_page_props(f"https://{domain}/comic/{slug}")

                # Comic metadata can live under different keys depending on page type.
                comic: dict | None = (
                    props.get("comic")
                    or props.get("comicInfo")
                    # Chapter page: comic data is nested under pageProps.chapter.md_comics
                    or (props.get("chapter") or {}).get("md_comics")
                )
                if not isinstance(comic, dict) or not comic.get("hid"):
                    continue

                # Cache chapter list from page props if present; the chapter list
                # in pageProps.chapters is the full series list in both page types.
                chapters = props.get("chapters") or props.get("chapterList") or []
                if chapters:
                    self._html_chapters[slug] = [
                        ch for ch in chapters if ch.get("lang") == "en"
                    ]
                return comic

            except Exception:
                pass

        raise ValueError(
            f"Comick JSON API is unreachable and page scraping also failed for {slug!r}. "
            f"Check your network connection."
        )

    # ------------------------------------------------------------------
    # Comic metadata cache
    # ------------------------------------------------------------------

    def _comic(self, series_url: str) -> dict:
        """Fetch and cache the comic metadata dict keyed by slug."""
        slug = self._slug(series_url)
        if slug not in self._comic_cache:
            try:
                data = self._get(f"/v1.0/comic/{slug}")
                self._comic_cache[slug] = data["comic"]
            except Exception:
                self._comic_cache[slug] = self._comic_via_html(slug)
        return self._comic_cache[slug]

    # ------------------------------------------------------------------
    # BaseSource implementation
    # ------------------------------------------------------------------

    def get_series_title(self, series_url: str) -> str:
        return self._comic(series_url)["title"]

    def get_series_info(self, series_url: str) -> SeriesInfo:
        comic = self._comic(series_url)

        # Genre names are only available via the API; HTML scraping returns IDs.
        genres = [
            entry["md_genres"]["name"]
            for entry in (comic.get("md_comic_md_genres") or [])
            if entry.get("md_genres", {}).get("name")
        ]

        cover_url = ""
        covers = comic.get("md_covers") or []
        if covers and covers[0].get("b2key"):
            cover_url = f"{CDN_BASE}/{covers[0]['b2key']}"

        return SeriesInfo(
            title=comic.get("title", ""),
            description=comic.get("desc", "") or "",
            status=_STATUS_MAP.get(comic.get("status", 0), "Unknown"),
            genres=genres,
            cover_url=cover_url,
            chapter_count=comic.get("chapter_count") or comic.get("last_chapter") or 0,
        )

    def get_chapter_list(self, series_url: str) -> list[ChapterInfo]:
        slug = self._slug(series_url)
        self._comic(series_url)  # populate cache and _html_chapters if needed

        raw: list[dict] = []

        # Try the JSON API first.
        api_ok = False
        if not self._api_unavailable:
            try:
                hid = self._comic_cache[slug]["hid"]
                page = 1
                while True:
                    data = self._get(
                        f"/comic/{hid}/chapters",
                        params={"lang": "en", "limit": _CHAPTER_LIMIT, "page": page},
                    )
                    batch = data.get("chapters") or []
                    raw.extend(batch)
                    if not batch or len(raw) >= (data.get("total") or 0):
                        break
                    page += 1
                api_ok = True
            except Exception:
                pass

        # Fall back to chapters scraped from __NEXT_DATA__ during _comic() call.
        if not api_ok:
            raw = self._html_chapters.get(slug, [])
            if not raw:
                raise RuntimeError(
                    f"Could not retrieve chapter list for {slug!r}: "
                    f"API unavailable and no chapters found in page HTML."
                )

        chapters: list[ChapterInfo] = []
        seen: set[float] = set()
        for ch in raw:
            raw_chap = ch.get("chap")
            if not raw_chap:
                continue
            try:
                number = float(raw_chap)
            except ValueError:
                continue
            if number in seen:
                continue
            seen.add(number)
            chapters.append(
                ChapterInfo(
                    number=number,
                    title=ch.get("title") or None,
                    url=f"https://comick.io/comic/{slug}/{ch['hid']}-chapter-{raw_chap}-en",
                    series=slug,
                    hid=ch["hid"],
                )
            )

        return sorted(chapters, key=lambda c: c.number)

    def get_page_list(self, chapter: ChapterInfo) -> list[PageInfo]:
        data = self._get(f"/chapter/{chapter.hid}")
        images = data.get("chapter", {}).get("images") or []
        return [
            PageInfo(index=i, url=f"{CDN_BASE}/{img['b2key']}", chapter=chapter)
            for i, img in enumerate(images)
            if img.get("b2key")
        ]
