from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from manhwa_dl.config import Config


@dataclass
class SeriesInfo:
    title: str
    description: str
    status: str
    genres: list[str]
    cover_url: str
    chapter_count: int


@dataclass
class ChapterInfo:
    number: float
    title: str | None
    url: str
    series: str = ""
    hid: str = ""


@dataclass
class PageInfo:
    index: int
    url: str
    chapter: ChapterInfo


class BaseSource(ABC):
    DOMAIN: str = ""
    # Set to a non-empty string in subclasses whose CDN rejects requests
    # that lack a Referer header (hotlink protection).
    IMAGE_REFERER: str = ""

    def __init__(self, config: Config) -> None:
        self.config = config

    @classmethod
    def supports(cls, url: str) -> bool:
        return cls.DOMAIN in url

    def get_series_info(self, series_url: str) -> SeriesInfo:
        raise NotImplementedError(f"{type(self).__name__} does not implement get_series_info")

    @abstractmethod
    def get_series_title(self, series_url: str) -> str:
        """Return the canonical series title."""

    @abstractmethod
    def get_chapter_list(self, series_url: str) -> list[ChapterInfo]:
        """Fetch the full chapter list for a series."""

    @abstractmethod
    def get_page_list(self, chapter: ChapterInfo) -> list[PageInfo]:
        """Fetch all image page URLs for a single chapter."""
