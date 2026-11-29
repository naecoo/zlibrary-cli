"""Download orchestration: pick a format, build a sane filename, fetch, verify."""

from __future__ import annotations

import re
import sys
import time
import unicodedata
from pathlib import Path

from .api import ZlibAPI
from .errors import DownloadFailed, Transient, ZlibError
from .models import Book, DownloadResult, Variant, rank_variants
from .transport import Transport

_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_SPACES = re.compile(r"\s+")
MAX_STEM = 150


def sanitize(name: str) -> str:
    """Make a cross-platform safe filename stem."""
    name = unicodedata.normalize("NFC", name)
    name = _ILLEGAL.sub(" ", name)
    name = _SPACES.sub(" ", name).strip(" .")
    if len(name) > MAX_STEM:
        name = name[:MAX_STEM].rstrip(" .")
    return name or "untitled"


def build_stem(book: Book) -> str:
    parts = [book.title]
    if book.author:
        parts.append(f"({book.author})")
    if book.year:
        parts.append(f"[{book.year}]")
    return sanitize(" ".join(parts))


def choose_variant(variants: list[Variant], wanted: str | None, prefer: list[str]) -> Variant:
    if not variants:
        raise DownloadFailed("No downloadable formats were reported for this book.")
    if wanted:
        wanted = wanted.lower().lstrip(".")
        for variant in variants:
            if variant.extension == wanted:
                return variant
        available = ", ".join(v.extension for v in variants)
        raise DownloadFailed(f"Format {wanted!r} is not available (have: {available}).")
    return rank_variants(variants, prefer)[0]


def sniff_extension(path: Path) -> str | None:
    """Detect the real container type so uploads never get the wrong suffix."""
    try:
        with path.open("rb") as handle:
            head = handle.read(72)
    except OSError:
        return None
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "epub"
    if head.startswith((b"AT&TFORM", b"FORM")):
        return "djvu"
    if head[60:68] == b"BOOKMOBI":
        return "mobi"
    if head.startswith((b"<?xml", b"<")):
        return "fb2" if b"<FictionBook" in head else None
    return None


def download_book(
    api: ZlibAPI,
    transport: Transport,
    book: Book,
    fmt: str | None,
    out_dir: Path,
    name: str | None = None,
    force: bool = False,
) -> DownloadResult:
    variants = api.formats(book)
    variant = choose_variant(variants, fmt, api.config.formats)

    stem = sanitize(name) if name else build_stem(book)
    dest = out_dir / f"{stem}.{variant.extension}"
    if dest.exists() and not force:
        return DownloadResult(
            path=str(dest),
            bytes=dest.stat().st_size,
            extension=variant.extension,
            book=book,
            skipped=True,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    _fetch(api, transport, book, variant, dest)

    real_ext = sniff_extension(dest)
    extension = variant.extension
    if (
        real_ext
        and real_ext != variant.extension
        and real_ext in {"pdf", "epub", "djvu", "mobi", "fb2"}
    ):
        corrected = dest.with_suffix(f".{real_ext}")
        if corrected != dest:
            dest.replace(corrected)
            dest = corrected
        extension = real_ext

    return DownloadResult(path=str(dest), bytes=dest.stat().st_size, extension=extension, book=book)


def _backoff(attempt: int) -> float:
    return min(0.8 * (2**attempt), 8.0)


def _fetch(api: ZlibAPI, transport: Transport, book: Book, variant: Variant, dest: Path) -> None:
    """Download ``dest``, retrying interrupted transfers with a fresh link.

    The ``/file`` link is one-shot and short lived, so every retry asks the API
    for a new one; the bytes already on disk are resumed with a Range request
    when the server allows it.
    """
    attempts = max(1, int(getattr(api.config, "retries", 3) or 1))
    last: Exception | None = None

    for attempt in range(attempts):
        try:
            link = api.file_link(book, variant)
            written = transport.download(link.url, dest, resume=attempt > 0)
            if written == 0 or not dest.exists():
                raise DownloadFailed("The site returned an empty file.")
            return
        except Transient as exc:
            last = exc
            if attempt + 1 >= attempts:
                break
            delay = _backoff(attempt)
            print(
                f"[zlib] transfer interrupted ({exc}); retry {attempt + 1}/{attempts - 1} "
                f"in {delay:.1f}s",
                file=sys.stderr,
            )
            time.sleep(delay)

    raise DownloadFailed(
        f"download failed after {attempts} attempt(s): {last}",
        hint="Check the connection, or retry with: zlib download <ref> --retries 5",
    )


def pick_best(candidates: list[Book], query: str, prefer_ext: str | None) -> Book:
    """Rank search hits against the query: title similarity, author, format."""
    from difflib import SequenceMatcher

    def score(book: Book) -> float:
        haystack = f"{book.title} {book.author}".lower()
        needle = query.lower().strip()
        value = SequenceMatcher(None, book.title.lower(), needle).ratio()
        if needle and needle in haystack:
            value += 0.25
        tokens = [t for t in re.split(r"\W+", needle) if len(t) > 1]
        if tokens:
            hit = sum(1 for t in tokens if t in haystack)
            value += 0.35 * hit / len(tokens)
        if prefer_ext and (book.extension or "").lower() == prefer_ext.lower().lstrip("."):
            value += 0.1
        if book.rating:
            try:
                value += min(float(book.rating), 5) / 100
            except ValueError:
                pass
        return value

    if not candidates:
        raise ZlibError("No candidates to choose from.")
    return max(candidates, key=score)
