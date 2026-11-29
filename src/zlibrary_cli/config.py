"""On-disk configuration and paths.

Two kinds of hosts are involved:

* **API gateways** (``zlib.li``, ``z-library.ec``) expose the ``/eapi`` JSON API
  and are *not* behind the browser check. Login/search/metadata all go here.
* **Content mirrors** (``z-library.sk``, ``1lib.sk``…) serve pages and file
  links and are protected by an interactive browser check.

Everything lives under ``~/.zlibrary`` (override with ``ZLIBRARY_HOME``):

    config.json          user preferences
    session.json         cookies + identity (chmod 600)
    browser_profile/     Playwright profile used only as a fallback
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

API_HOSTS = ["zlib.li", "z-library.ec", "article.sk", "articles.sk"]
CONTENT_DOMAINS = ["z-library.sk", "1lib.sk", "z-lib.gs", "zh.z-lib.gs", "z-lib.fm"]

DEFAULT_FORMATS = ["epub", "pdf", "mobi", "azw3", "fb2", "djvu", "djv", "txt", "rtf", "lit", "cbz"]

BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def home_dir() -> Path:
    raw = os.environ.get("ZLIBRARY_HOME")
    path = Path(raw).expanduser() if raw else Path.home() / ".zlibrary"
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path


def default_download_dir() -> Path:
    env = os.environ.get("ZLIBRARY_DOWNLOAD_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / "Downloads" / "zlibrary"


def _host(value: str) -> str:
    return value.strip().removeprefix("https://").removeprefix("http://").strip("/")


@dataclass
class Config:
    # API gateway currently in use (None = probe api_hosts in order)
    api_host: str | None = None
    api_hosts: list[str] = field(default_factory=lambda: list(API_HOSTS))
    # Content mirror used for HTML pages and file links
    domain: str = CONTENT_DOMAINS[0]
    domains: list[str] = field(default_factory=lambda: list(CONTENT_DOMAINS))
    formats: list[str] = field(default_factory=lambda: list(DEFAULT_FORMATS))
    download_dir: str = field(default_factory=lambda: str(default_download_dir()))
    search_limit: int = 20
    order: str = "popular"
    timeout: int = 60
    retries: int = 3
    browser_wait: int = 180
    headless: bool = True
    proxy: str | None = None
    language: str | None = None

    # ---- persistence -------------------------------------------------
    @classmethod
    def path(cls) -> Path:
        return home_dir() / "config.json"

    @classmethod
    def load(cls) -> Config:
        cfg = cls()
        if env_api := os.environ.get("ZLIBRARY_API_HOST"):
            cfg.api_host = _host(env_api)
        if env_domain := os.environ.get("ZLIBRARY_DOMAIN"):
            cfg.domain = _host(env_domain)
        if env_proxy := os.environ.get("ZLIBRARY_PROXY"):
            cfg.proxy = env_proxy

        path = cls.path()
        if path.exists():
            try:
                raw = json.loads(path.read_text("utf-8"))
            except (OSError, json.JSONDecodeError):
                raw = {}
            for key, value in raw.items():
                if hasattr(cfg, key) and value is not None:
                    setattr(cfg, key, value)
        cfg.download_dir = str(Path(cfg.download_dir).expanduser())
        return cfg

    def save(self) -> None:
        self.path().write_text(
            json.dumps(asdict(self), indent=2, ensure_ascii=False) + "\n", "utf-8"
        )

    def set(self, key: str, value: str) -> None:
        if key not in asdict(self):
            raise KeyError(key)
        current = getattr(self, key)
        if isinstance(current, bool):
            parsed: object = value.strip().lower() in {"1", "true", "yes", "on"}
        elif isinstance(current, int):
            parsed = int(value)
        elif isinstance(current, list):
            parsed = [_host(part) for part in value.split(",") if part.strip()]
        elif key in {"domain", "api_host"}:
            parsed = _host(value)
        else:
            parsed = value
        setattr(self, key, parsed)
        self.save()

    # ---- urls --------------------------------------------------------
    @property
    def api_base(self) -> str:
        return f"https://{self.api_host or (self.api_hosts[0] if self.api_hosts else 'zlib.li')}"

    @property
    def content_base(self) -> str:
        return f"https://{self.domain}" if self.domain else ""

    @property
    def base_url(self) -> str:  # backwards compatible alias
        return self.api_base

    @property
    def out_dir(self) -> Path:
        return Path(self.download_dir).expanduser()
