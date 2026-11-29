"""Z-Library JSON API (``/eapi``) with an HTML fallback.

The mobile/web app talks to a small JSON API under ``/eapi``:

    POST /eapi/user/login          {email, password}
    GET  /eapi/user/profile
    POST /eapi/book/search         {message, page, limit, languages[], extensions[], order}
    GET  /eapi/book/{id}/{hash}
    GET  /eapi/book/{id}/{hash}/formats
    GET  /eapi/book/{id}/{hash}/file     -> {"file": {"downloadLink": ...}}

Anything the JSON API refuses is retried against the HTML pages (``/s/<q>``
with ``<z-bookcard>`` elements, ``/book/<id>/<hash>`` with
``a.addDownloadedBook``), so a layout tweak on one side does not break the CLI.
"""

from __future__ import annotations

import ast
import html
import json
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote

from .errors import Blocked, GatewayError, NotFound, NotLoggedIn, QuotaExceeded, ZlibError
from .models import (
    Book,
    FileLink,
    SearchPage,
    Variant,
    normalize_language,
    normalize_order,
    parse_book_ref,
    rank_variants,
)
from .session import Session
from .transport import Transport

_BOOK_LINK_RE = re.compile(r"/book/(\d+)/([0-9a-zA-Z]+)")
_DL_LINK_RE = re.compile(r"/dl/(\d+)/([0-9a-zA-Z]+)")


def choose_mirror(results: list[dict[str, Any]], current: str = "") -> str:
    """Pick the first wall-free mirror, else keep something that answered."""
    for row in results:
        if row.get("usable"):
            return str(row["domain"])
    if any(row.get("domain") == current for row in results):
        return current
    for row in results:
        if row.get("status"):
            return str(row["domain"])
    return current


def _book_web_path(ident: str, hash_id: str | None = None) -> str:
    """``/book/<id-or-token>[/<hash>]`` — the token form needs no hash."""
    return f"/book/{ident}" + (f"/{hash_id}" if hash_id else "")


def _book_api_path(ident: str, hash_id: str | None = None) -> str:
    return "/eapi" + _book_web_path(ident, hash_id)


class ZlibAPI:
    def __init__(self, transport: Transport, config, session: Session | None = None) -> None:
        self.transport = transport
        self.config = config
        self.session = session

    # ---- account -----------------------------------------------------
    def profile(self) -> dict[str, Any]:
        payload = self.transport.get_json("/eapi/user/profile")
        user = payload.get("user") or {}
        if not user:
            raise ZlibError(payload.get("error") or "Could not read account profile.")
        return user

    def quota(self) -> dict[str, int | None]:
        """Downloads used / allowed today, from the account profile."""
        user = self.profile()
        today = _to_int(user.get("downloads_today"))
        limit = _to_int(user.get("downloads_limit"))
        left = limit - today if today is not None and limit is not None else None
        return {"today": today, "limit": limit, "left": left}

    def domains(self) -> list[dict[str, Any]]:
        payload = self.transport.get_json("/eapi/info/domains")
        raw = payload.get("domains") or []
        found: list[dict[str, Any]] = []
        for item in raw if isinstance(raw, list) else []:
            if isinstance(item, str):
                found.append({"domain": item, "available": True, "redirector": False})
            elif isinstance(item, dict) and item.get("domain"):
                found.append(
                    {
                        "domain": str(item["domain"]),
                        "available": bool(item.get("contentAvailable", True)),
                        "redirector": bool(item.get("isRedirector", False)),
                    }
                )
        return found

    def probe_mirrors(self) -> list[dict[str, Any]]:
        """Ask the site for its mirrors, then check each one over plain HTTP.

        A mirror is *usable* when it answers with a real page instead of the
        browser wall — that is what downloads and HTML fallbacks need.
        """
        results: list[dict[str, Any]] = []
        for mirror in self.domains():
            domain = str(mirror.get("domain") or "")
            if not domain or not mirror.get("available", True):
                continue
            status, walled = self.transport.probe(f"https://{domain}/", timeout=6.0)
            results.append(
                {
                    "domain": domain,
                    "status": status,
                    "usable": bool(status and status < 400 and not walled),
                }
            )
        return results

    # ---- search ------------------------------------------------------
    def search(
        self,
        query: str,
        page: int = 1,
        limit: int | None = None,
        languages: Iterable[str] = (),
        extensions: Iterable[str] = (),
        year_from: int | None = None,
        year_to: int | None = None,
        order: str | None = None,
    ) -> SearchPage:
        limit = limit or self.config.search_limit
        langs = [normalize_language(item) for item in languages]
        exts = [e.strip().lower().lstrip(".") for e in extensions if e.strip()]
        order_value = normalize_order(order or self.config.order)

        data: dict[str, Any] = {
            "message": query,
            "page": page,
            "limit": limit,
            "order": order_value,
        }
        if langs:
            data["languages[]"] = langs
        if exts:
            data["extensions[]"] = exts
        if year_from:
            data["yearFrom"] = year_from
        if year_to:
            data["yearTo"] = year_to

        try:
            payload = self.transport.post_json("/eapi/book/search", data)
            books = _extract_books(payload)
            for book in books:
                if not book.url and book.hash:
                    book.url = f"{self.config.content_base}{_book_web_path(book.id, book.hash)}"
            if books:
                return SearchPage(
                    query=query,
                    page=page,
                    total=_extract_total(payload, len(books)),
                    per_page=limit,
                    books=books,
                )
            if payload.get("error"):
                raise ZlibError(str(payload["error"]))
            return SearchPage(query=query, page=page, total=0, per_page=limit, books=[])
        except (ZlibError, ValueError) as exc:
            if isinstance(exc, (NotLoggedIn, Blocked)):
                raise
            return self._search_html(
                query, page, limit, langs, exts, year_from, year_to, order_value
            )

    def _search_html(
        self,
        query: str,
        page: int,
        limit: int,
        languages: list[str],
        extensions: list[str],
        year_from: int | None,
        year_to: int | None,
        order: str | None,
    ) -> SearchPage:
        from urllib.parse import urlencode

        params: dict[str, Any] = {"page": page} if page > 1 else {}
        if languages:
            params["languages[]"] = languages
        if extensions:
            params["extensions[]"] = extensions
        if year_from:
            params["yearFrom"] = year_from
        if year_to:
            params["yearTo"] = year_to
        if order:
            params["order"] = order
        query_string = urlencode(params, doseq=True)
        path = f"/s/{quote(query)}" + (f"?{query_string}" if query_string else "")

        html = self.transport.get_text(self.config.content_base + path)
        books = _parse_search_html(html)
        if not books:
            raise NotFound(
                f"No results for {query!r}.",
                hint="Check the spelling, or adjust --lang / --ext / --year.",
            )
        total = _parse_total_html(html) or len(books)
        return SearchPage(query=query, page=page, total=total, per_page=limit, books=books)

    # ---- book details ------------------------------------------------
    def resolve(self, ref: str) -> Book:
        """Resolve a URL, ``id/hash``, numeric id or page token into a full Book.

        The detail endpoint is public and accepts the page token, so this works
        before login. It also returns the canonical numeric id + hash, which are
        what every later API call needs.
        """
        ident, hash_id = parse_book_ref(ref)
        path = _book_api_path(ident, hash_id)

        book: Book | None = None
        try:
            payload = self.transport.get_json(path)
            raw = payload.get("book") or payload
            if isinstance(raw, dict) and raw:
                book = _book_from_dict(raw)
        except (NotLoggedIn, Blocked, GatewayError):
            raise
        except (ZlibError, ValueError):
            book = None

        if book is None or not book.title:
            book = self._resolve_html(ident, hash_id)

        book.id = book.id or (ident if ident.isdigit() else "")
        book.hash = book.hash or hash_id
        if book.url and book.url.startswith("/"):
            book.url = f"{self.config.content_base}{book.url}"
        book.url = book.url or f"{self.config.content_base}{_book_web_path(book.id, book.hash)}"
        return book

    def _resolve_html(self, ident: str, hash_id: str | None) -> Book:
        html = self.transport.get_text(
            f"{self.config.content_base}{_book_web_path(ident, hash_id)}"
        )
        book = _parse_book_html(html, ident, hash_id or "", self.config.content_base)
        if book is None:
            raise NotFound(f"Book {ident} was not found or is unavailable.")
        return book

    # ---- formats -----------------------------------------------------
    def formats(self, book: Book) -> list[Variant]:
        variants: list[Variant] = []
        answered = False
        try:
            payload = self.transport.get_json(_book_api_path(book.id, book.hash) + "/formats")
            variants = _variants_from_payload(payload)
            answered = True
        except (NotLoggedIn, Blocked, GatewayError):
            raise
        except (ZlibError, ValueError):
            variants = []

        if not variants and book.extension:
            # An empty list is a valid answer: /formats lists *other* uploads, and
            # the book record itself is already a downloadable file.
            variants = [
                Variant(
                    extension=book.extension.lower(),
                    size=book.filesize,
                    size_bytes=_parse_bytes(book.filesize or ""),
                    id=book.id,
                    hash=book.hash,
                )
            ]
        if not variants and not answered:
            # Only when the API failed is the page worth scraping (and it may be walled).
            html = self.transport.get_text(f"{self.config.content_base}/book/{book.id}/{book.hash}")
            variants = _variants_from_html(html)
        return rank_variants(variants, self.config.formats)

    def file_link(self, book: Book, variant: Variant | None = None) -> FileLink:
        ident = (variant.id if variant and variant.id else None) or book.id
        hash_id = (variant.hash if variant and variant.hash else None) or book.hash
        payload = self.transport.get_json(_book_api_path(ident, hash_id) + "/file")
        file_info = payload.get("file") or {}
        if file_info.get("allowDownload") is False:
            reason = _strip_html(file_info.get("disallowDownloadMessage")) or ""
            raise QuotaExceeded(reason or "Daily download limit reached.")
        url = file_info.get("downloadLink") or file_info.get("download_link")
        if not url:
            raise ZlibError(payload.get("error") or "The site did not return a download link.")
        if url.startswith("/"):
            url = f"{self.config.content_base}{url}"
        filename = _file_name(file_info)
        ext = (
            (
                file_info.get("extension")
                or (variant.extension if variant else None)
                or book.extension
                or ""
            )
            .lower()
            .lstrip(".")
        )
        return FileLink(url=url, extension=ext, filename=filename)


# --------------------------------------------------------------------- #
# parsing helpers
# --------------------------------------------------------------------- #
def _first(raw: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = raw.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _authors(raw: dict[str, Any]) -> list[str]:
    value = _first(raw, "authors", "author")
    if isinstance(value, list):
        names: list[str] = []
        for item in value:
            if isinstance(item, dict):
                name = item.get("author") or item.get("name")
                if name:
                    names.append(str(name))
            elif item:
                names.append(str(item))
        return names
    if isinstance(value, str):
        parts = re.split(r"\s*[;,]\s*", value)
        return [p for p in parts if p]
    return []


def _sizes(raw: dict[str, Any]) -> tuple[str | None, int | None]:
    pretty = _first(raw, "filesizeString", "filesize_string", "sizeString")
    value = _first(raw, "filesize", "size", "file_size")
    if isinstance(value, (int, float)):
        number = int(value)
        return str(pretty or _human_bytes(number)), number
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.isdigit():
            return str(pretty or _human_bytes(int(text))), int(text)
        return str(pretty or text), _parse_bytes(text)
    if pretty:
        return str(pretty), _parse_bytes(str(pretty))
    return None, None


def _human_bytes(num: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} GB"


def _parse_bytes(text: str) -> int | None:
    match = re.search(r"([\d.]+)\s*([KMGT]?B)", text.strip(), re.IGNORECASE)
    if not match:
        return None
    value = float(match.group(1))
    factor = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}
    return int(value * factor.get(match.group(2).upper(), 1))


def _book_from_dict(raw: dict[str, Any]) -> Book:
    size_text, _ = _sizes(raw)
    cover = _first(raw, "cover", "image", "cover_url")
    if isinstance(cover, str) and cover.startswith("//"):
        cover = f"https:{cover}"

    pages = _as_str(_first(raw, "pages", "page_count"))
    if pages in {"0", "None"}:
        pages = None

    isbn = _as_str(_first(raw, "isbn", "identifier"))
    if isbn and "," in isbn:
        isbn = isbn.split(",")[0].strip()

    return Book(
        id=str(_first(raw, "id", "book_id") or ""),
        hash=_first(raw, "hash", "hash_id"),
        title=str(_first(raw, "title", "name") or "").strip(),
        authors=_authors(raw),
        year=_as_str(_first(raw, "year")),
        language=_as_str(_first(raw, "language", "lang")),
        publisher=_as_str(_first(raw, "publisher")),
        isbn=isbn,
        pages=pages,
        extension=_as_str(_first(raw, "extension", "format")),
        filesize=size_text,
        rating=_as_str(_first(raw, "qualityScore", "quality", "rating")),
        cover=_as_str(cover),
        description=_strip_html(_first(raw, "description", "desc")),
        categories=_categories(_first(raw, "categories", "category")),
        url=_as_str(_first(raw, "url")),
    )


def _to_int(value: Any) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


_NULL_WORDS = {"none", "null", "n/a", "nan"}
_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


def _strip_html(value: str | None) -> str | None:
    """Book descriptions arrive as HTML soup; expose plain text."""
    if not value:
        return None
    text = _TAG_RE.sub(" ", value)
    text = html.unescape(text)
    text = _SPACE_RE.sub(" ", text).strip()
    return text or None


def _categories(value: Any) -> str | None:
    """The API sends ``"[]"`` or Python reprs such as ``"{'601': 'Self-Help'}"``."""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        items = [str(item) for item in value if str(item).strip()]
        return ", ".join(items) or None
    if isinstance(value, dict):
        items = [str(item) for item in value.values() if str(item).strip()]
        return ", ".join(items) or None

    text = str(value).strip()
    if not text or text in {"[]", "{}", "null", "None"}:
        return None
    for loader in (json.loads, ast.literal_eval):
        try:
            parsed = loader(text)
        except (ValueError, SyntaxError, TypeError):
            continue
        return _categories(parsed)
    return text


def _as_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in _NULL_WORDS:
        return None
    return text


def _extract_books(payload: dict[str, Any]) -> list[Book]:
    raw_books = payload.get("books")
    if raw_books is None and isinstance(payload.get("results"), list):
        raw_books = payload["results"]
    if not isinstance(raw_books, list):
        return []
    books = []
    for raw in raw_books:
        if isinstance(raw, dict) and _first(raw, "title", "name"):
            books.append(_book_from_dict(raw))
    return books


def _extract_total(payload: dict[str, Any], fallback: int) -> int:
    pagination = payload.get("pagination") or {}
    for source in (pagination, payload):
        for key in ("total_items", "total", "total_count", "found"):
            value = source.get(key) if isinstance(source, dict) else None
            if isinstance(value, (int, str)) and str(value).isdigit():
                return int(value)
    return fallback


def _variants_from_payload(payload: dict[str, Any]) -> list[Variant]:
    """The ``/formats`` endpoint returns ``books``: alternative *files*, each with
    its own ``id``/``hash`` that must be used to request the download link."""
    candidates: list[Any] = []
    for key in ("books", "formats", "files", "book"):
        value = payload.get(key)
        if isinstance(value, list):
            candidates.extend(value)
        elif isinstance(value, dict):
            for nested_key in ("books", "formats", "files"):
                nested = value.get(nested_key)
                if isinstance(nested, list):
                    candidates.extend(nested)
            if _first(value, "extension", "format"):
                candidates.append(value)

    variants: list[Variant] = []
    for raw in candidates:
        if not isinstance(raw, dict):
            continue
        ext = _as_str(_first(raw, "extension", "format", "type"))
        if not ext:
            continue
        size_text, size_bytes = _sizes(raw)
        variants.append(
            Variant(
                extension=ext.lower().lstrip("."),
                size=size_text,
                size_bytes=size_bytes,
                id=_as_str(_first(raw, "id", "book_id")),
                hash=_as_str(_first(raw, "hash", "hash_id")),
            )
        )
    return _dedupe(variants)


def _dedupe(variants: list[Variant]) -> list[Variant]:
    seen: dict[tuple[str, str | None], Variant] = {}
    for variant in variants:
        seen.setdefault((variant.extension, variant.id), variant)
    return list(seen.values())


def _variants_from_html(html: str) -> list[Variant]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    variants = []
    for link in soup.select("a[data-convert_to], a[href*='convertedTo=']"):
        ext = link.get("data-convert_to") or link.get("href", "").split("convertedTo=")[-1]
        if ext:
            variants.append(Variant(extension=str(ext).lower().split("&")[0]))
    for button in soup.select("[data-extension]"):
        ext = button.get("data-extension")
        if ext:
            variants.append(Variant(extension=str(ext).lower()))
    return _dedupe(variants)


def _parse_search_html(html: str) -> list[Book]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    books: list[Book] = []

    for card in soup.select("z-bookcard"):
        href = card.get("href") or ""
        match = _BOOK_LINK_RE.search(href)
        if not match:
            continue
        title_el = card.select_one("[slot='title']")
        author_el = card.select_one("[slot='author']")
        cover_el = card.select_one("img")
        size_text, _ = _sizes({"filesize": card.get("filesize")})
        books.append(
            Book(
                id=match.group(1),
                hash=match.group(2),
                title=(
                    title_el.get_text(strip=True) if title_el else card.get("title") or ""
                ).strip(),
                authors=[
                    part.strip()
                    for part in (
                        author_el.get_text(" ", strip=True).split(";") if author_el else []
                    )
                    if part.strip()
                ],
                year=_as_str(card.get("year")),
                language=_as_str(card.get("language")),
                publisher=_as_str(card.get("publisher")),
                isbn=_as_str(card.get("isbn")),
                extension=_as_str(card.get("extension")),
                filesize=size_text,
                rating=_as_str(card.get("rating")),
                cover=_as_str(cover_el.get("data-src") or cover_el.get("src"))
                if cover_el
                else None,
            )
        )

    if books:
        return books

    # Legacy layout: div.resItemBox
    for box in soup.select("div.resItemBox, div.book-item"):
        link = box.select_one("h3 a[href*='/book/'], a[href*='/book/']")
        if not link:
            continue
        match = _BOOK_LINK_RE.search(link.get("href", ""))
        if not match:
            continue
        year_el = box.select_one(".property_year .property_value")
        lang_el = box.select_one(".property_language .property_value")
        ext_el = box.select_one(
            ".property__file .property_value, .property_extension .property_value"
        )
        author_el = box.select_one(".authors a, .property_authors .property_value")
        books.append(
            Book(
                id=match.group(1),
                hash=match.group(2),
                title=link.get_text(" ", strip=True),
                authors=[author_el.get_text(" ", strip=True)] if author_el else [],
                year=year_el.get_text(strip=True) if year_el else None,
                language=lang_el.get_text(strip=True) if lang_el else None,
                extension=(ext_el.get_text(" ", strip=True).split(",")[0] if ext_el else None),
            )
        )
    return books


def _parse_total_html(html: str) -> int | None:
    match = re.search(r"([\d,]{2,})\s*(?:books?|results?|found)", html, re.IGNORECASE)
    if match:
        return int(match.group(1).replace(",", ""))
    return None


def _parse_book_html(html: str, book_id: str, hash_id: str, base_url: str) -> Book | None:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    title_el = soup.select_one("z-cover[title], h1")
    title = (
        title_el.get("title")
        if title_el and title_el.has_attr("title")
        else (title_el.get_text(" ", strip=True) if title_el else None)
    )
    if not title:
        meta = soup.select_one("meta[property='og:title']")
        title = meta.get("content") if meta else None
    if not title:
        return None

    authors = [a.get_text(" ", strip=True) for a in soup.select("div.col-sm-9 a[href*='/author/']")]
    if not authors:
        authors = [a.get_text(" ", strip=True) for a in soup.select("a[href*='/author/']")][:3]

    def prop(name: str) -> str | None:
        el = soup.select_one(f"div.property_{name} div.property_value")
        return el.get_text(" ", strip=True) if el else None

    description_el = soup.select_one("#bookDescriptionBox, div.bookDescriptionBox")
    cover_el = soup.select_one("z-cover img, img.image")
    file_text = soup.select_one("div.property__file")
    extension = None
    size_text = None
    if file_text:
        parts = [p.strip() for p in file_text.get_text(" ", strip=True).split(",")]
        for part in parts:
            lowered = part.lower()
            if lowered in {
                "pdf",
                "epub",
                "mobi",
                "azw3",
                "fb2",
                "djvu",
                "djv",
                "txt",
                "rtf",
                "lit",
            }:
                extension = lowered
            elif re.search(r"\d\s*[KMGT]?B", part):
                size_text = part

    book = Book(
        id=book_id,
        hash=hash_id,
        title=str(title).strip(),
        authors=[a for a in authors if a],
        year=prop("year"),
        language=prop("language"),
        publisher=prop("publisher"),
        isbn=prop("isbn"),
        pages=prop("pages"),
        extension=extension,
        filesize=size_text,
        cover=_as_str(cover_el.get("src") or cover_el.get("data-src")) if cover_el else None,
        description=description_el.get_text(" ", strip=True) if description_el else None,
        url=f"{base_url}/book/{book_id}/{hash_id}",
    )
    if book.cover and book.cover.startswith("//"):
        book.cover = f"https:{book.cover}"
    return book


def _file_name(file_info: dict[str, Any]) -> str | None:
    description = file_info.get("description") or file_info.get("name")
    extension = file_info.get("extension")
    if not description:
        return None
    name = str(description).strip()
    if extension and not name.lower().endswith(f".{str(extension).lower()}"):
        name = f"{name}.{extension}"
    return name
