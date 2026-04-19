from __future__ import annotations

from typing import TYPE_CHECKING

from manhwa_dl.sources.asura import AsuraSource
from manhwa_dl.sources.comick import ComickSource

if TYPE_CHECKING:
    from manhwa_dl.sources.base import BaseSource

SOURCES: dict[str, type[BaseSource]] = {
    "comick": ComickSource,
    "asura": AsuraSource,
}


def get_source_for_url(url: str) -> type[BaseSource] | None:
    """Return the first source class whose domain matches the URL, or None."""
    for cls in SOURCES.values():
        if cls.supports(url):
            return cls
    return None
