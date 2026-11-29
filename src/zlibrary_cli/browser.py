"""Playwright-backed browser session — the escape hatch, not the main path.

Normal operation (login, search, metadata, file links) talks to a wall-free API
gateway over plain HTTP. This module is only used when:

1. the user prefers an interactive login in a real window,
2. a content mirror answers with its JS/人机 check (DiamWall), or
3. a download link has to be clicked through by a real browser.

The wall requires an interactive puzzle once; after that its cookies
(``__diamwall``, ``_dwbi``, …) are reused until they expire.
"""

from __future__ import annotations

import json
import time
from typing import Any

from .config import BROWSER_UA, Config, home_dir
from .errors import Blocked, BrowserMissing, ZlibError

WALL_MARKERS = ("Access Denied", "DiamWall", "Just a moment", "Checking your browser", "Opening ")

_FETCH_SCRIPT = """
async ({url, method, body, contentType}) => {
  const headers = { "accept": "application/json, text/plain, */*" };
  if (contentType) { headers["content-type"] = contentType; }
  const init = { method, credentials: "include", headers };
  if (body !== null) { init.body = body; }
  const res = await fetch(url, init);
  const text = await res.text();
  return { status: res.status, text, finalUrl: res.url };
}
"""


class BrowserSession:
    def __init__(self, config: Config, headless: bool | None = None) -> None:
        self.config = config
        self.headless = config.headless if headless is None else headless
        self._pw = None
        self._context = None
        self._page = None

    # ---- lifecycle ---------------------------------------------------
    def __enter__(self) -> BrowserSession:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def start(self) -> None:
        if self._context is not None:
            return
        try:
            from playwright.sync_api import Error as PlaywrightError
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - env dependent
            raise ZlibError(
                "Python package 'playwright' is missing.",
                hint="pip install playwright && python -m playwright install chromium",
            ) from exc

        self._pw = sync_playwright().start()
        profile = home_dir() / "browser_profile"
        profile.mkdir(parents=True, exist_ok=True)
        proxy = {"server": self.config.proxy} if self.config.proxy else None
        try:
            self._context = self._pw.chromium.launch_persistent_context(
                user_data_dir=str(profile),
                headless=self.headless,
                accept_downloads=True,
                user_agent=BROWSER_UA,
                viewport={"width": 1366, "height": 900},
                locale="en-US",
                proxy=proxy,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
            )
        except PlaywrightError as exc:
            self.close()
            message = str(exc)
            if "Executable doesn't exist" in message or "playwright install" in message:
                raise BrowserMissing() from exc
            raise ZlibError(f"Could not launch Chromium: {message}") from exc

        self._context.set_default_timeout(self.config.timeout * 1000)
        self._context.set_default_navigation_timeout(self.config.timeout * 1000)
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()

    def close(self) -> None:
        for closer in (getattr(self._context, "close", None), getattr(self._pw, "stop", None)):
            if closer is None:
                continue
            try:
                closer()
            except Exception:  # noqa: BLE001 - best effort teardown
                pass
        self._context = None
        self._pw = None
        self._page = None

    # ---- primitives --------------------------------------------------
    @property
    def page(self):
        assert self._page is not None, "BrowserSession.start() was not called"
        return self._page

    @property
    def context(self):
        assert self._context is not None, "BrowserSession.start() was not called"
        return self._context

    def user_agent(self) -> str:
        try:
            return self.page.evaluate("() => navigator.userAgent") or BROWSER_UA
        except Exception:  # noqa: BLE001
            return BROWSER_UA

    def url(self, path_or_url: str, base: str | None = None) -> str:
        if path_or_url.startswith("http"):
            return path_or_url
        root = base or self.config.content_base
        return f"{root}{path_or_url}"

    def cookies(self) -> list[dict[str, Any]]:
        return [dict(c) for c in self.context.cookies()]

    def add_cookies(self, cookies: list[dict[str, Any]]) -> None:
        clean = []
        for cookie in cookies:
            item = {k: cookie[k] for k in ("name", "value", "domain", "path") if k in cookie}
            if cookie.get("expires"):
                item["expires"] = float(cookie["expires"])
            for key in ("httpOnly", "secure", "sameSite"):
                if key in cookie:
                    item[key] = cookie[key]
            clean.append(item)
        if clean:
            try:
                self.context.add_cookies(clean)
            except Exception:  # noqa: BLE001 - some profiles reject partial cookies
                pass

    # ---- wall handling -----------------------------------------------
    def open(self, path_or_url: str = "/", attempts: int = 8, base: str | None = None) -> None:
        """Navigate and wait until the anti-bot wall has cleared (headless-safe)."""
        self.page.goto(self.url(path_or_url, base), wait_until="domcontentloaded")
        for attempt in range(attempts):
            if not self.walled():
                return
            if attempt in (2, 5):
                self.page.reload(wait_until="domcontentloaded")
            self.page.wait_for_timeout(900 + attempt * 250)
        raise Blocked("The anti-bot wall did not clear.")

    def open_interactive(self, path_or_url: str = "/", timeout_s: int = 240) -> None:
        """Open a page and let a human solve the check if one appears."""
        self.page.goto(self.url(path_or_url), wait_until="domcontentloaded")
        if not self.walled():
            return
        print(
            "\n[!] The site asks for a human check in the browser window.\n"
            "    Solve it once; the session and clearance are reused afterwards.\n",
            flush=True,
        )
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if not self.walled():
                return
            self.page.wait_for_timeout(1500)
        raise Blocked("The browser check was not completed in time.")

    def walled(self) -> bool:
        try:
            title = self.page.title() or ""
            body = self.page.evaluate(
                "() => document.body ? document.body.innerText.slice(0, 400) : ''"
            )
        except Exception:  # noqa: BLE001
            return True
        haystack = f"{title}\n{body}"
        return any(marker.lower() in haystack.lower() for marker in WALL_MARKERS)

    # ---- in-page request ---------------------------------------------
    def ensure_origin(self, base: str) -> None:
        current = self.page.evaluate("() => location.origin")
        if current != base:
            try:
                self.page.goto(base + "/", wait_until="domcontentloaded")
            except Exception:  # noqa: BLE001 - 5xx pages still give us the origin
                pass

    def fetch(
        self,
        path_or_url: str,
        method: str = "GET",
        data: dict[str, str] | None = None,
        base: str | None = None,
    ) -> dict[str, Any]:
        root = base or self.config.api_base
        url = self.url(path_or_url, root)
        self.ensure_origin(root)
        body, content_type = None, None
        if data is not None:
            from urllib.parse import urlencode

            body, content_type = urlencode(data), "application/x-www-form-urlencoded"
        return self.page.evaluate(
            _FETCH_SCRIPT,
            {"url": url, "method": method.upper(), "body": body, "contentType": content_type},
        )

    # ---- login -------------------------------------------------------
    def login_with_password(self, email: str, password: str) -> dict[str, Any]:
        """Log in through the JSON API from inside the page (real browser TLS)."""
        payload = {"email": email, "password": password}
        attempts = (
            ("/eapi/user/login", payload),
            (
                "/rpc.php",
                {
                    **payload,
                    "action": "login",
                    "site_mode": "books",
                    "isModal": "true",
                    "isSingleLogin": "1",
                    "gg_json_mode": "1",
                },
            ),
        )
        last: dict[str, Any] = {}
        for path, data in attempts:
            response = self.fetch(path, "POST", data, base=self.config.api_base)
            try:
                last = json.loads(response.get("text", ""))
            except (json.JSONDecodeError, ValueError):
                last = {"raw": response.get("text", "")[:400], "status": response.get("status")}
            if isinstance(last, dict) and (last.get("success") or last.get("user")):
                return last
            if isinstance(last.get("response"), dict) and last["response"].get("user"):
                return last["response"]
        return last

    def wait_for_login(self, timeout_s: int = 300, poll_s: float = 1.5) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            jar = {c.get("name") for c in self.cookies()}
            if {"remix_userid", "remix_userkey"} <= jar:
                return True
            self.page.wait_for_timeout(int(poll_s * 1000))
        return False

    # ---- download ----------------------------------------------------
    def download(self, url: str, dest, wait_s: int | None = None) -> Path:  # noqa: F821
        """Fetch through the UI: clear the wall first, then let the download start."""
        from pathlib import Path as _Path

        dest = _Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)

        # The wall must be passed on a normal page first; a download URL never
        # renders, so it could not be solved there.
        try:
            self.page.goto(self.config.content_base + "/", wait_until="domcontentloaded")
            if self.walled():
                self.open_interactive("/", timeout_s=self.config.browser_wait)
        except Blocked:
            pass
        except Exception:  # noqa: BLE001
            pass

        try:
            with self.page.expect_download(timeout=(wait_s or self.config.timeout) * 1000) as info:
                try:
                    self.page.goto(url, wait_until="commit")
                except Exception:  # noqa: BLE001 - navigation aborts on download start
                    pass
        except Exception as exc:  # noqa: BLE001 - Playwright timeout & friends
            from .errors import DownloadFailed

            raise DownloadFailed(
                f"The browser did not start a download: {type(exc).__name__}",
                hint=f"Open the link manually in a browser: {url}",
            ) from exc

        info.value.save_as(str(dest))
        return dest
