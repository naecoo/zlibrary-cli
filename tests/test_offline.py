"""Offline tests — no network, no browser."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from zlibrary_cli import api as api_mod
from zlibrary_cli.cli import app
from zlibrary_cli.download import build_stem, choose_variant, pick_best, sanitize, sniff_extension
from zlibrary_cli.errors import DownloadFailed, NotLoggedIn, QuotaExceeded, ZlibError
from zlibrary_cli.models import (
    Book,
    Variant,
    normalize_language,
    normalize_order,
    parse_book_ref,
    rank_variants,
)
from zlibrary_cli.register import (
    error_message,
    send_code_payload,
    tokens_from,
    validate_password,
    verify_payload,
)
from zlibrary_cli.register import (
    unwrap as unwrap_register,
)
from zlibrary_cli.session import Session, User
from zlibrary_cli.transport import Transport, _clean, _unwrap


# --------------------------------------------------------------------- #
# models
# --------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("12345", ("12345", None)),
        ("12345/abcdef", ("12345", "abcdef")),
        ("https://z-library.sk/book/25314781/aa05a1/some-title", ("25314781", "aa05a1")),
        ("https://1lib.sk/dl/9876/ff00aa/x.epub", ("9876", "ff00aa")),
        ("  https://zh.z-lib.gs/book/42/  ", ("42", None)),
        # short page token + slug: no hash, the token alone identifies the book
        ("https://zlib.li/book/oDvlxJJEO6/the-autobiography-of-red.html", ("oDvlxJJEO6", None)),
        ("oDvlxJJEO6", ("oDvlxJJEO6", None)),
        ("118429543/bfe70e", ("118429543", "bfe70e")),
    ],
)
def test_parse_book_ref(ref, expected):
    assert parse_book_ref(ref) == expected


def test_parse_book_ref_rejects_junk():
    with pytest.raises(ValueError):
        parse_book_ref("not a book")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("zh", "chinese"),
        ("ZH-CN", "chinese"),
        ("中文", "chinese"),
        ("en", "english"),
        ("Klingon", "klingon"),
    ],
)
def test_normalize_language(raw, expected):
    assert normalize_language(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"), [("newest", "date_created"), ("recent", "date_updated"), ("best", "best")]
)
def test_normalize_order(raw, expected):
    assert normalize_order(raw) == expected


def test_rank_variants_follows_preference():
    variants = [Variant("pdf"), Variant("epub"), Variant("mobi"), Variant("cbz")]
    ranked = rank_variants(variants, ["epub", "pdf"])
    assert [v.extension for v in ranked] == ["epub", "pdf", "cbz", "mobi"]


def test_book_ref_and_author():
    book = Book(id="7", hash="abc123", title="Title", authors=["A", "B"])
    assert book.author == "A, B"
    assert book.ref == "7/abc123"
    assert book.to_dict()["ref"] == "7/abc123"


# --------------------------------------------------------------------- #
# download helpers
# --------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a/b:c", "a b c"),
        ("  书名 / 副标题  ", "书名 副标题"),
        ("trailing...", "trailing"),
        ("", "untitled"),
        ("x" * 400, "x" * 150),
    ],
)
def test_sanitize(raw, expected):
    assert sanitize(raw) == expected


def test_build_stem():
    book = Book(id="1", title="Deep Work", authors=["Cal Newport"], year="2016")
    assert build_stem(book) == "Deep Work (Cal Newport) [2016]"


def test_choose_variant():
    variants = [Variant("pdf", "2 MB"), Variant("epub", "1 MB")]
    assert choose_variant(variants, "epub", ["pdf"]).extension == "epub"
    assert choose_variant(variants, None, ["epub", "pdf"]).extension == "epub"
    with pytest.raises(DownloadFailed):
        choose_variant(variants, "mobi", ["epub"])
    with pytest.raises(DownloadFailed):
        choose_variant([], None, ["epub"])


def test_sniff_extension(tmp_path):
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.7\n...")
    epub = tmp_path / "b.epub"
    epub.write_bytes(b"PK\x03\x04rest")
    mobi = tmp_path / "c.mobi"
    mobi.write_bytes(b"x" * 60 + b"BOOKMOBI" + b"rest")
    assert sniff_extension(pdf) == "pdf"
    assert sniff_extension(epub) == "epub"
    assert sniff_extension(mobi) == "mobi"
    assert sniff_extension(tmp_path / "missing") is None


def test_pick_best_prefers_exact_title():
    candidates = [
        Book(id="1", title="Thinking, Fast and Slow", authors=[], extension="pdf", rating="4.0"),
        Book(id="2", title="Thinking in Systems", authors=[], extension="epub", rating="4.9"),
    ]
    assert pick_best(candidates, "thinking fast and slow", None).id == "1"


# --------------------------------------------------------------------- #
# API parsing
# --------------------------------------------------------------------- #
SEARCH_PAYLOAD = {
    "success": 1,
    "books": [
        {
            "id": 25314781,
            "hash": "aa05a1",
            "title": "钱的第四维",
            "author": "钱军; 李",
            "year": "2021",
            "language": "chinese",
            "extension": "epub",
            "filesize": "2.4 MB",
            "cover": "//covers.example/1.jpg",
            "publisher": "中信出版社",
            "isbn": "9787521729000",
            "pages": "320",
            "rating": "4.5",
        }
    ],
    "pagination": {"total_items": 137, "page": 1},
}


def test_book_from_dict_and_search_payload():
    books = api_mod._extract_books(SEARCH_PAYLOAD)
    assert len(books) == 1
    book = books[0]
    assert book.id == "25314781" and book.hash == "aa05a1"
    assert book.authors == ["钱军", "李"]
    assert book.cover == "https://covers.example/1.jpg"
    assert book.filesize == "2.4 MB"
    assert api_mod._extract_total(SEARCH_PAYLOAD, 0) == 137


def test_authors_accepts_list_of_dicts():
    raw = {"id": 1, "title": "T", "authors": [{"author": "A"}, {"name": "B"}, "C"]}
    assert api_mod._book_from_dict(raw).authors == ["A", "B", "C"]


def test_variants_from_payload():
    payload = {
        "success": 1,
        "formats": [{"extension": "PDF", "filesize": "3 MB"}, {"extension": "epub"}],
    }
    variants = api_mod._variants_from_payload(payload)
    assert {v.extension for v in variants} == {"pdf", "epub"}


def test_file_name():
    info = {"description": "Deep Work", "extension": "epub", "author": "Cal Newport"}
    assert api_mod._file_name(info) == "Deep Work.epub"
    assert api_mod._file_name({"description": "x.epub", "extension": "epub"}) == "x.epub"
    assert api_mod._file_name({}) is None


SEARCH_HTML = """
<div class="book-item">
  <z-bookcard id="25314781" isbn="9787521729000" href="/book/25314781/aa05a1/money.html"
              year="2021" language="chinese" extension="epub" filesize="2.4 MB"
              publisher="中信出版社" rating="4.5" quality="good">
    <img data-src="//covers.example/2.jpg">
    <div slot="title">钱的第四维</div>
    <div slot="author">钱军; 李</div>
  </z-bookcard>
</div>
"""


def test_parse_search_html_zbookcard():
    books = api_mod._parse_search_html(SEARCH_HTML)
    assert len(books) == 1
    book = books[0]
    assert (book.id, book.hash, book.title) == ("25314781", "aa05a1", "钱的第四维")
    assert book.authors == ["钱军", "李"]
    assert book.extension == "epub"
    assert book.rating == "4.5"
    assert book.cover.startswith("//covers.example")


def test_parse_book_html():
    html = """
    <div class="row cardBooks">
      <z-cover title="Deep Work"></z-cover>
      <div class="col-sm-9"><a href="/author/cal">Cal Newport</a></div>
      <div id="bookDescriptionBox">A book about focus.</div>
      <div class="property_year"><div class="property_value">2016</div></div>
      <div class="property_language"><div class="property_value">english</div></div>
      <div class="property__file">English, EPUB, 1.2 MB</div>
    </div>
    """
    book = api_mod._parse_book_html(html, "1", "abc", "https://z-library.sk")
    assert book is not None
    assert book.title == "Deep Work"
    assert book.authors == ["Cal Newport"]
    assert book.year == "2016"
    assert book.extension == "epub"
    assert book.url == "https://z-library.sk/book/1/abc"


def test_book_api_paths():
    assert api_mod._book_api_path("1", "abc") == "/eapi/book/1/abc"
    assert api_mod._book_api_path("token") == "/eapi/book/token"
    assert api_mod._book_web_path("1", "abc") == "/book/1/abc"


def test_strip_html_description():
    raw = "<p>第一段<br></p><p>第二&nbsp;段 &amp; more</p>"
    assert api_mod._strip_html(raw) == "第一段 第二 段 & more"
    assert api_mod._strip_html("") is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("[]", None),
        ("{}", None),
        ("", None),
        (None, None),
        ("Fiction", "Fiction"),
        ('["A", "B"]', "A, B"),
        ("{'601': 'Self-Help - Psychological'}", "Self-Help - Psychological"),
        ({"601": "Self-Help", "602": "Science"}, "Self-Help, Science"),
    ],
)
def test_categories_normalisation(raw, expected):
    assert api_mod._categories(raw) == expected


# --------------------------------------------------------------------- #
# registration helpers
# --------------------------------------------------------------------- #
def test_registration_payloads():
    send = send_code_payload(" A@B.c ", "pw12345678", "Ann")
    assert send["email"] == "A@B.c" and send["action"] == "registration"
    assert send["site_mode"] == "books" and send["isSinglelogin"] == 1

    verify = verify_payload("A@B.c", "pw12345678", "Ann", " 123456 ")
    assert verify["verifyCode"] == "123456"
    assert verify["gg_json_mode"] == 1


def test_register_unwrap_rpc_envelope():
    payload = unwrap_register({"errors": [], "response": {"success": 1, "user": {"id": 7}}})
    assert payload["success"] == 1 and payload["user"]["id"] == 7


def test_register_error_message():
    assert "Email is incorrect" in error_message(
        {"success": 0, "error": "Email is incorrect!", "fields": ["email"]}
    )
    assert "Validation" in error_message({"validationError": True})
    assert error_message({"success": 1}) is None
    assert error_message({"errors": ["boom"]}) == "boom"


def test_tokens_from_cookies_or_body():
    assert tokens_from({"remix_userid": "5", "remix_userkey": "k"}) == {
        "remix_userid": "5",
        "remix_userkey": "k",
    }
    assert tokens_from({}, {"user": {"id": 9, "remix_userkey": "z"}}) == {
        "remix_userid": "9",
        "remix_userkey": "z",
    }
    assert tokens_from({}, {}) is None


def test_validate_password():
    assert validate_password("short") is not None
    assert validate_password("longenough") is None


# --------------------------------------------------------------------- #
# session + transport helpers
# --------------------------------------------------------------------- #
def test_session_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("ZLIBRARY_HOME", str(tmp_path))
    payload = {
        "success": 1,
        "user": {
            "id": 42,
            "remix_userkey": "key",
            "email": "a@b.c",
            "downloads_limit": 10,
            "downloads_today": 3,
        },
    }
    session = Session.from_login_payload(payload, "zlib.li", "z-library.sk")
    assert session.logged_in
    assert session.user.downloads_left == 7
    session.save()

    loaded = Session.load()
    assert loaded is not None
    assert loaded.user.email == "a@b.c"
    assert loaded.auth_tokens() == {"remix_userid": "42", "remix_userkey": "key"}
    assert "remix_userkey=key" in {f"{c.name}={c.value}" for c in loaded.httpx_cookies().jar}


def test_session_identity_from_cookies():
    user = Session.identity_from_cookies(
        [{"name": "remix_userid", "value": "9"}, {"name": "remix_userkey", "value": "k"}]
    )
    assert user == User(id="9", key="k")
    assert Session.identity_from_cookies([]) is None


def test_unwrap_rpc_and_flat():
    assert _unwrap({"success": 1, "response": {"user": {"id": 1}}})["user"] == {"id": 1}
    assert _unwrap({"success": 1, "books": []}) == {"success": 1, "books": []}
    with pytest.raises(ZlibError):
        _unwrap([1, 2])


def test_clean_drops_none():
    assert _clean({"a": 1, "b": None}) == {"a": 1}


def test_finalize_maps_auth_errors():
    with pytest.raises(NotLoggedIn):
        Transport._finalize({"success": 0, "error": "Please login"})
    with pytest.raises(ZlibError):
        Transport._finalize({"success": 0, "error": "Daily limit reached"})
    Transport._finalize({"success": 1, "error": ""})  # no raise


# --------------------------------------------------------------------- #
# CLI smoke
# --------------------------------------------------------------------- #
def test_cli_help_and_version():
    runner = CliRunner()
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "search" in result.output

    assert "register" in runner.invoke(app, ["--help"]).output

    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert "zlib" in result.output


def test_cli_config_show_json(tmp_path, monkeypatch):
    monkeypatch.setenv("ZLIBRARY_HOME", str(tmp_path))
    runner = CliRunner()
    result = runner.invoke(app, ["config", "show", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["api_hosts"][0] == "zlib.li"


# --------------------------------------------------------------------- #
# content-mirror probing
# --------------------------------------------------------------------- #
def test_choose_mirror_prefers_a_usable_one():
    results = [
        {"domain": "a", "status": 513, "usable": False},
        {"domain": "b", "status": 200, "usable": True},
        {"domain": "c", "status": 200, "usable": True},
    ]
    assert api_mod.choose_mirror(results, "a") == "b"


def test_choose_mirror_keeps_current_when_all_walled():
    results = [
        {"domain": "a", "status": 513, "usable": False},
        {"domain": "b", "status": 0, "usable": False},
    ]
    assert api_mod.choose_mirror(results, "a") == "a"


def test_choose_mirror_falls_back_to_something_that_answered():
    results = [
        {"domain": "a", "status": 0, "usable": False},
        {"domain": "b", "status": 307, "usable": False},
    ]
    assert api_mod.choose_mirror(results, "zzz") == "b"
    assert api_mod.choose_mirror([], "zzz") == "zzz"


def test_probe_reports_status_and_wall(tmp_path):
    import httpx

    from zlibrary_cli.config import Config
    from zlibrary_cli.transport import Transport

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "walled.test":
            return httpx.Response(513, text="<title>Opening site | DiamWall</title>")
        return httpx.Response(200, text="<html>books</html>")

    transport = Transport(Config(), None)
    transport._client = httpx.Client(transport=httpx.MockTransport(handler))
    assert transport.probe("https://ok.test/") == (200, False)
    assert transport.probe("https://walled.test/") == (513, True)


def test_auth_cookies_follow_the_active_gateway(tmp_path, monkeypatch):
    """Rotating gateways must re-scope the session cookies to the new host."""
    from zlibrary_cli.config import Config
    from zlibrary_cli.session import Session
    from zlibrary_cli.transport import Transport

    monkeypatch.setenv("ZLIBRARY_HOME", str(tmp_path))
    session = Session.from_login_payload(
        {"user": {"id": "7", "remix_userkey": "k"}}, "zlib.li", "z-library.sk"
    )
    config = Config()
    config.api_host = "zlib.li"
    transport = Transport(config, session)

    def jar():
        return {f"{c.domain}:{c.name}" for c in transport.client.cookies.jar}

    assert "zlib.li:remix_userkey" in jar()

    transport._switch_api_host("z-library.ec")
    domains = jar()
    assert any(d.endswith("z-library.ec:remix_userkey") for d in domains), domains

    # A gateway that answered is remembered on disk, so restarts skip the dead one.
    transport._persist_host("z-library.ec")
    assert Config.load().api_host == "z-library.ec"


def test_formats_empty_list_uses_the_book_record(tmp_path, monkeypatch):
    """`/formats` returning [] means "no sibling uploads", not "scrape the page"."""
    from zlibrary_cli.api import ZlibAPI
    from zlibrary_cli.config import Config
    from zlibrary_cli.session import Session
    from zlibrary_cli.transport import Transport

    monkeypatch.setenv("ZLIBRARY_HOME", str(tmp_path))
    config, session = (
        Config(),
        Session.from_login_payload(
            {"user": {"id": "7", "remix_userkey": "k"}}, "zlib.li", "z-library.sk"
        ),
    )
    api = ZlibAPI(Transport(config, session), config, session)
    monkeypatch.setattr(api.transport, "get_json", lambda path, **kw: {"success": 1, "books": []})

    def boom(*args, **kwargs):
        raise AssertionError("must not fall back to scraping the page")

    monkeypatch.setattr(api.transport, "get_text", boom)

    book = Book(id="5315955", hash="fb07dd", title="浪潮之巅", extension="epub", filesize="3.87 MB")
    variants = api.formats(book)
    assert [(v.extension, v.id, v.hash) for v in variants] == [("epub", "5315955", "fb07dd")]


def _api_with_stub(tmp_path, monkeypatch, payload):
    from zlibrary_cli.api import ZlibAPI
    from zlibrary_cli.config import Config
    from zlibrary_cli.session import Session
    from zlibrary_cli.transport import Transport

    monkeypatch.setenv("ZLIBRARY_HOME", str(tmp_path))
    config = Config()
    session = Session.from_login_payload(
        {"user": {"id": "7", "remix_userkey": "k"}}, "zlib.li", "z-library.sk"
    )
    api = ZlibAPI(Transport(config, session), config, session)
    monkeypatch.setattr(api.transport, "get_json", lambda *a, **k: payload)
    return api


def test_quota_reports_what_is_left(tmp_path, monkeypatch):
    api = _api_with_stub(
        tmp_path, monkeypatch, {"success": 1, "user": {"downloads_limit": 10, "downloads_today": 7}}
    )
    assert api.quota() == {"today": 7, "limit": 10, "left": 3}


def test_file_link_reports_an_exhausted_quota(tmp_path, monkeypatch):
    """The API answers 200 with allowDownload=false — not an empty link."""
    payload = {
        "success": 1,
        "file": {
            "allowDownload": False,
            "disallowDownloadMessage": "<b>10 downloads</b> already reached for today",
        },
    }
    api = _api_with_stub(tmp_path, monkeypatch, payload)
    with pytest.raises(QuotaExceeded) as excinfo:
        api.file_link(Book(id="1", hash="abc", title="T"))
    assert "10 downloads" in str(excinfo.value)
    assert "countdown" in (excinfo.value.hint or "")
