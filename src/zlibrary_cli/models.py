"""Value objects shared by the API, download and CLI layers.

These are deliberately plain and JSON-serialisable so the CLI can emit them
verbatim with ``--json``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

# Languages accepted by the site, plus the ISO codes users actually type.
LANGUAGE_ALIASES: dict[str, str] = {
    "zh": "chinese",
    "cn": "chinese",
    "zh-cn": "chinese",
    "zh-hans": "chinese",
    "chinese": "chinese",
    "中文": "chinese",
    "汉语": "chinese",
    "en": "english",
    "eng": "english",
    "english": "english",
    "英文": "english",
    "ja": "japanese",
    "jp": "japanese",
    "japanese": "japanese",
    "日语": "japanese",
    "ko": "korean",
    "korean": "korean",
    "de": "german",
    "german": "german",
    "fr": "french",
    "french": "french",
    "es": "spanish",
    "spanish": "spanish",
    "ru": "russian",
    "russian": "russian",
    "it": "italian",
    "italian": "italian",
    "pt": "portuguese",
    "portuguese": "portuguese",
}

ORDER_ALIASES: dict[str, str] = {
    "popular": "popular",
    "relevance": "popular",
    "newest": "date_created",
    "date_created": "date_created",
    "recent": "date_updated",
    "updated": "date_updated",
    "date_updated": "date_updated",
}

_BOOK_PATH_RE = re.compile(r"/book/([^/?#]+)(?:/([^/?#]+))?")
_DL_PATH_RE = re.compile(r"/dl/(\d+)/([0-9a-zA-Z]+)")
_HASH_RE = re.compile(r"^[0-9a-fA-F]{5,12}$")
_BARE_REF_RE = re.compile(r"^\s*([0-9A-Za-z_-]+)(?:/([0-9A-Za-z]+))?\s*$")


def normalize_language(value: str) -> str:
    key = value.strip().lower()
    return LANGUAGE_ALIASES.get(key, key)


def normalize_order(value: str) -> str:
    key = value.strip().lower()
    return ORDER_ALIASES.get(key, key)


def _split_hash(second: str | None) -> str | None:
    """A second URL segment is a hash only if it looks like one (not a slug)."""
    if second and _HASH_RE.match(second) and not second.lower().endswith(".html"):
        return second
    return None


def parse_book_ref(ref: str) -> tuple[str, str | None]:
    """Turn a URL, ``id/hash`` pair, numeric id or page token into ``(ident, hash|None)``.

    ``ident`` is either the numeric book id or the short page token used in
    ``/book/<token>/<slug>.html`` URLs; both are accepted by the detail API.
    """
    ref = ref.strip()
    match = _BOOK_PATH_RE.search(ref)
    if match:
        return match.group(1), _split_hash(match.group(2))
    match = _DL_PATH_RE.search(ref)
    if match:
        return match.group(1), match.group(2)
    match = _BARE_REF_RE.match(ref)
    if match:
        return match.group(1), _split_hash(match.group(2))
    raise ValueError(f"Cannot parse a Z-Library book reference from: {ref!r}")


@dataclass
class Book:
    id: str
    title: str
    hash: str | None = None
    authors: list[str] = field(default_factory=list)
    year: str | None = None
    language: str | None = None
    publisher: str | None = None
    isbn: str | None = None
    pages: str | None = None
    extension: str | None = None
    filesize: str | None = None
    rating: str | None = None
    cover: str | None = None
    url: str | None = None
    description: str | None = None
    categories: str | None = None

    @property
    def author(self) -> str:
        return ", ".join(self.authors) if self.authors else ""

    @property
    def ref(self) -> str:
        """Compact reference accepted by every command."""
        return f"{self.id}/{self.hash}" if self.hash else self.id

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["author"] = self.author
        data["ref"] = self.ref
        return data

    def merge(self, other: Book) -> Book:
        """Fill empty fields of ``self`` from ``other`` (detail over search)."""
        for key, value in other.__dict__.items():
            if value not in (None, "", []) and self.__dict__.get(key) in (None, "", []):
                setattr(self, key, value)
        return self


@dataclass
class SearchPage:
    query: str
    page: int
    total: int
    per_page: int
    books: list[Book] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "page": self.page,
            "total": self.total,
            "per_page": self.per_page,
            "books": [b.to_dict() for b in self.books],
        }


@dataclass
class Variant:
    """One downloadable file. ``id``/``hash`` identify that exact upload."""

    extension: str
    size: str | None = None
    size_bytes: int | None = None
    id: str | None = None
    hash: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FileLink:
    url: str
    extension: str
    filename: str | None = None


@dataclass
class DownloadResult:
    path: str
    bytes: int
    extension: str
    book: Book
    skipped: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "bytes": self.bytes,
            "extension": self.extension,
            "skipped": self.skipped,
            "book": self.book.to_dict(),
        }


def rank_variants(variants: Iterable[Variant], prefer: Iterable[str]) -> list[Variant]:
    """Order variants by the user's format preference list (unknown formats last)."""
    order = [p.strip().lower().lstrip(".") for p in prefer if p.strip()]
    indexed = {ext: i for i, ext in enumerate(order)}

    def key(variant: Variant) -> tuple[int, int]:
        return indexed.get(variant.extension.lower(), len(indexed)), len(variant.extension)

    return sorted(variants, key=key)
