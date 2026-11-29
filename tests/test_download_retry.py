"""Resume + retry behaviour of the download path (mock transport, no network)."""

from __future__ import annotations

import httpx
import pytest

from zlibrary_cli.config import Config
from zlibrary_cli.download import download_book
from zlibrary_cli.errors import DownloadFailed, Transient
from zlibrary_cli.models import Book, FileLink, Variant
from zlibrary_cli.transport import Transport


def make_transport(handler) -> Transport:
    transport = Transport(Config(), None)
    transport._client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://zlib.li"
    )
    return transport


def test_resume_appends_partial_file(tmp_path):
    dest = tmp_path / "book.epub"
    part = tmp_path / "book.epub.part"
    part.write_bytes(b"abc")
    seen: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["range"] = request.headers.get("range")
        return httpx.Response(
            206,
            headers={"content-range": "bytes 3-5/6", "content-length": "3"},
            content=b"def",
        )

    written = make_transport(handler).download("https://zlib.li/dl/x", dest, resume=True)

    assert seen["range"] == "bytes=3-"
    assert written == 6
    assert dest.read_bytes() == b"abcdef"
    assert not part.exists()


def test_server_ignoring_range_restarts_from_zero(tmp_path):
    dest = tmp_path / "book.epub"
    (tmp_path / "book.epub.part").write_bytes(b"stale")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": "3"}, content=b"xyz")

    written = make_transport(handler).download("https://zlib.li/dl/x", dest, resume=True)

    assert written == 3
    assert dest.read_bytes() == b"xyz"


def test_short_transfer_raises_transient_and_keeps_partial(tmp_path):
    dest = tmp_path / "book.epub"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": "10"}, content=b"abc")

    with pytest.raises(Transient):
        make_transport(handler).download("https://zlib.li/dl/x", dest)

    assert (tmp_path / "book.epub.part").read_bytes() == b"abc"
    assert not dest.exists()


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_retryable_status_becomes_transient(tmp_path, status):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"retry-after": "1"})

    with pytest.raises(Transient):
        make_transport(handler).download("https://zlib.li/dl/x", tmp_path / "book.epub")


class FakeAPI:
    """Minimal stand-in for ZlibAPI: records how often a link was requested."""

    def __init__(self, retries: int = 3) -> None:
        self.config = Config()
        self.config.retries = retries
        self.calls = 0

    def formats(self, book: Book) -> list[Variant]:
        return [Variant("epub", id="1", hash="h")]

    def file_link(self, book: Book, variant: Variant | None = None) -> FileLink:
        self.calls += 1
        return FileLink(url=f"https://zlib.li/dl/{self.calls}", extension="epub")


class FlakyTransport:
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    def download(self, url: str, dest, resume: bool = False) -> int:
        self.calls += 1
        if self.calls <= self.failures:
            raise Transient("connection reset")
        dest.write_bytes(b"PK\x03\x04epub")
        return 8


def test_retries_with_a_fresh_link(tmp_path, monkeypatch):
    monkeypatch.setattr("zlibrary_cli.download.time.sleep", lambda _seconds: None)
    api, transport = FakeAPI(), FlakyTransport(failures=1)

    result = download_book(api, transport, Book(id="1", title="T"), "epub", tmp_path)

    assert api.calls == 2  # a one-shot link is never reused
    assert transport.calls == 2
    assert result.path.endswith(".epub")


def test_gives_up_after_the_configured_attempts(tmp_path, monkeypatch):
    monkeypatch.setattr("zlibrary_cli.download.time.sleep", lambda _seconds: None)
    api, transport = FakeAPI(retries=2), FlakyTransport(failures=99)

    with pytest.raises(DownloadFailed) as excinfo:
        download_book(api, transport, Book(id="1", title="T"), "epub", tmp_path)

    assert "after 2 attempt" in str(excinfo.value)
    assert transport.calls == 2
