"""HTTP transport.

* **API calls** go to a wall-free gateway (``zlib.li``, ``z-library.ec``) over
  plain httpx: login, search, metadata, file links. If one gateway is down the
  next one is tried and remembered.
* **Pages and files** live on the content mirrors, which may be behind an
  interactive browser check. Those requests use httpx first and fall back to a
  real Chromium only when the wall answers.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

from .browser import WALL_MARKERS, BrowserSession
from .config import BROWSER_UA, Config
from .errors import Blocked, DownloadFailed, GatewayError, NotLoggedIn, Transient, ZlibError
from .session import Session

# The anti-bot wall answers with these (513 is what DiamWall uses).
WALL_STATUS = {403, 513, 517}
# Worth waiting and trying again; 429 means "slow down", not "you are a bot".
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 524, 598, 599}
LOGIN_HINTS = (
    "please login",
    "please log in",
    "not logged",
    "access denied",
    "invalid credentials",
    "unauthorized",
    "authorization",
)


class Transport:
    def __init__(self, config: Config, session: Session | None, verbose: bool = False) -> None:
        self.config = config
        self.session = session
        self.verbose = verbose
        self._client: httpx.Client | None = None
        self._browser: BrowserSession | None = None
        self._browser_mode = False
        self.last_api_host: str | None = None
        # The host currently written to config.json (rotation updates it later).
        self._saved_host: str | None = config.api_host

    # ---- httpx -------------------------------------------------------
    @property
    def client(self) -> httpx.Client:
        if self._client is None:
            headers = {
                "user-agent": (self.session.user_agent if self.session else BROWSER_UA),
                "accept": "application/json, text/plain, */*",
                "accept-language": "en-US,en;q=0.9",
            }
            cookies = None
            if self.session:
                tokens = self.session.auth_tokens()
                if tokens:
                    headers["remix-userid"] = tokens["remix_userid"]
                    headers["remix-userkey"] = tokens["remix_userkey"]
                # Saved cookies carry the domain they were captured on. When the
                # gateway rotates, those cookies no longer apply, so re-scope the
                # auth pair onto the host actually in use (the headers alone are
                # not enough on every gateway).
                cookies = self.session.httpx_cookies()
                for name, value in tokens.items():
                    cookies.set(name, value, domain=self.config.api_host, path="/")
                    cookies.set(name, value, domain=self.config.domain, path="/")
            self._client = httpx.Client(
                base_url=self.config.api_base,
                headers=headers,
                cookies=cookies,
                follow_redirects=True,
                timeout=self.config.timeout,
                proxy=self.config.proxy,
            )
            self.last_api_host = self.config.api_host
        return self._client

    def _reset_client(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:  # noqa: BLE001
                pass
        self._client = None

    def _api_timeout(self) -> httpx.Timeout:
        """Connect fast, read generously: dead gateways should fail in seconds."""
        read = min(float(self.config.timeout), 30.0)
        return httpx.Timeout(connect=5.0, read=read, write=read, pool=5.0)

    def _persist_host(self, host: str) -> None:
        """Remember the gateway that actually answered (survives restarts)."""
        if self._saved_host == host:
            return
        self.config.api_host = host
        if self.session is not None:
            self.session.api_host = host
        try:
            self.config.save()
            self._saved_host = host
        except OSError:
            pass

    def _switch_api_host(self, host: str) -> None:
        self._log(f"switching API gateway to {host}")
        self.config.api_host = host
        if self.session is not None:
            self.session.api_host = host
        self._reset_client()

    # ---- browser -----------------------------------------------------
    def browser(self, headless: bool | None = None) -> BrowserSession:
        if self._browser is None:
            self._browser = BrowserSession(self.config, headless=headless)
            self._browser.start()
            if self.session and self.session.cookies:
                self._browser.add_cookies(self.session.cookies)
        return self._browser

    def force_browser(self, headed: bool = True) -> None:
        """Route every subsequent request/download through a real browser."""
        self._browser_mode = True
        if self._browser is not None:
            self._browser.close()
        self._browser = BrowserSession(self.config, headless=not headed)
        self._browser.start()
        if self.session and self.session.cookies:
            self._browser.add_cookies(self.session.cookies)

    def close(self) -> None:
        self._reset_client()
        if self._browser is not None:
            self._browser.close()
            self._browser = None

    # ---- API requests ------------------------------------------------
    def get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._api("GET", path, params=params)

    def post_json(self, path: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._api("POST", path, data=data)

    def _api(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        hosts = [self.config.api_host] if self.config.api_host else []
        hosts += [h for h in self.config.api_hosts if h not in hosts]
        errors: list[str] = []

        for host in hosts:
            if host != self.config.api_host:
                self._switch_api_host(host)

            response: httpx.Response | None = None
            for attempt in range(2):
                try:
                    if method == "GET":
                        response = self.client.get(
                            path, params=_clean(params), timeout=self._api_timeout()
                        )
                    else:
                        response = self.client.post(
                            path, data=_clean(data), timeout=self._api_timeout()
                        )
                except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                    # A host that refuses the connection will not answer on a
                    # second try: rotate instead of waiting.
                    errors.append(f"{host}: {type(exc).__name__}")
                    break
                except httpx.TransportError as exc:
                    errors.append(f"{host}: {type(exc).__name__}")
                    if attempt == 0:
                        self._sleep_backoff(attempt, error=type(exc).__name__)
                        continue
                    break
                except httpx.HTTPError as exc:
                    errors.append(f"{host}: {type(exc).__name__}")
                    break

                if response.status_code in RETRY_STATUS:
                    if attempt == 0:
                        self._sleep_backoff(attempt, response=response)
                        continue
                    errors.append(f"{host}: HTTP {response.status_code}")
                    break

                if response.status_code in WALL_STATUS:
                    errors.append(f"{host}: HTTP {response.status_code}")
                    break
                break

            if response is None or response.status_code in RETRY_STATUS | WALL_STATUS:
                continue

            try:
                payload = _unwrap(response.json())
            except (json.JSONDecodeError, ValueError):
                errors.append(f"{host}: unparseable response")
                continue

            self._finalize(payload)
            self._persist_host(host)
            return payload

        raise GatewayError(
            "No API gateway could be reached: " + "; ".join(errors or ["no hosts configured"]),
            hint="zlib domains  — then: zlib config set api_host <host>",
        )

    def probe(self, url: str, timeout: float = 8.0) -> tuple[int, bool]:
        """One plain GET, no browser: does this host answer, and is it walled?

        Redirects are not followed: the wall answers with a redirect loop, and a
        mirror that bounces the request is not usable without a browser anyway.
        """
        try:
            response = self.client.get(
                url,
                headers={"accept": "text/html,*/*"},
                follow_redirects=False,
                timeout=httpx.Timeout(
                    connect=min(timeout, 5.0), read=timeout, write=timeout, pool=5.0
                ),
            )
        except httpx.HTTPError:
            return 0, True
        if 300 <= response.status_code < 400:
            return response.status_code, True
        return response.status_code, self._is_wall(response)

    # ---- content pages -----------------------------------------------
    def get_text(self, path_or_url: str) -> str:
        url = self._content_url(path_or_url)
        if not self._browser_mode:
            try:
                response = self.client.get(url)
                if not self._is_wall(response) and response.status_code < 400:
                    return response.text
            except httpx.HTTPError:
                pass
            self._recover()
        response = self.browser().fetch(url)
        text = response.get("text", "")
        if self._looks_walled(text):
            self._recover(force=True)
            text = self.browser().fetch(url).get("text", "")
        return text

    # ---- downloads ---------------------------------------------------
    def download(self, url: str, dest: Path, resume: bool = False) -> int:
        """Stream a file to ``dest``.

        ``resume`` appends to an existing ``<dest>.part`` when the server honours
        a ``Range`` request. Retryable problems raise :class:`Transient` so the
        caller can fetch a fresh link; a wall falls back to the browser.
        """
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not self._browser_mode:
            try:
                return self._download_httpx(url, dest, resume)
            except Transient:
                raise
            except Blocked:
                pass  # a real page/browser may still get the file
            except DownloadFailed:
                raise
            except Exception as exc:  # noqa: BLE001 - last resort: try the browser
                self._log(f"httpx download failed ({type(exc).__name__}); retrying in browser")
            self._recover()

        try:
            if self._browser is None:
                import sys

                print(
                    "[zlib] the mirror wants a browser; opening a window "
                    "(solve the check if asked)",
                    file=sys.stderr,
                )
            self.browser(headless=False if self._browser is None else None).download(url, dest)
        except DownloadFailed:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DownloadFailed(
                f"the browser could not fetch the file: {type(exc).__name__}",
                hint=f"Open it manually: {url}",
            ) from exc
        if not dest.exists() or dest.stat().st_size == 0:
            raise DownloadFailed(
                "The browser did not receive a file.",
                hint="zlib download <ref> --browser  (solve the check in the window)",
            )
        return dest.stat().st_size

    def _download_httpx(self, url: str, dest: Path, resume: bool = False) -> int:
        part = dest.with_suffix(dest.suffix + ".part")
        offset = part.stat().st_size if (resume and part.exists()) else 0
        headers = {"range": f"bytes={offset}-"} if offset else None

        with self.client.stream("GET", url, headers=headers) as response:
            status = response.status_code
            if self._is_wall(response):
                raise Blocked("download blocked by the anti-bot wall")
            if status in RETRY_STATUS:
                raise Transient(f"HTTP {status} while downloading")
            if status == 416 and offset:
                part.unlink(missing_ok=True)
                raise Transient("the server rejected the resume range")
            if status not in (200, 206):
                response.raise_for_status()

            content_type = response.headers.get("content-type", "")
            disposition = response.headers.get("content-disposition", "")
            append = bool(offset and status == 206)
            expected: int | None = None

            if append:
                content_range = response.headers.get("content-range", "")
                match = re.match(r"bytes (\d+)-(\d+)/(\d+|\*)", content_range)
                if not match or int(match.group(1)) != offset:
                    append, offset = False, 0  # server answered with a different range
                elif match.group(3) != "*":
                    expected = int(match.group(3))

            if not append:
                if "text/html" in content_type and "attachment" not in disposition:
                    raise Blocked("expected a file, got an HTML page")
                offset = 0
                length = response.headers.get("content-length", "")
                expected = int(length) if length.isdigit() else None

            with part.open("ab" if append else "wb") as handle:
                for chunk in response.iter_bytes(1 << 16):
                    handle.write(chunk)

            size = part.stat().st_size
            if expected is not None and size != expected:
                raise Transient(f"incomplete transfer ({size}/{expected} bytes)")
            if size == 0:
                part.unlink(missing_ok=True)
                raise DownloadFailed("The site returned an empty file.")
            part.replace(dest)
            return size

    # ---- internals ---------------------------------------------------
    def _recover(self, force: bool = False) -> None:
        """Refresh content-mirror clearance through a (headless) browser."""
        if self._browser_mode and not force:
            return
        self._log("refreshing browser clearance…")
        browser = self.browser()
        try:
            browser.open(self.config.content_base + "/", attempts=8)
        except Blocked as exc:
            raise Blocked(
                "The content mirror needs an interactive check a headless browser cannot pass.",
                hint="zlib login --browser --headed   (or: zlib download <ref> --browser)",
            ) from exc
        except Exception as exc:  # noqa: BLE001 - Playwright raises its own errors
            raise Blocked(
                f"the browser could not reach the mirror ({type(exc).__name__})",
                hint="zlib login --browser --headed, or rely on the API (search/download)",
            ) from exc
        self._browser_mode = False
        if self.session is not None:
            existing = {(c.get("name"), c.get("domain")) for c in self.session.cookies}
            for cookie in browser.cookies():
                if (cookie.get("name"), cookie.get("domain")) not in existing:
                    self.session.cookies.append(cookie)
            self.session.user_agent = browser.user_agent()
            self.session.save()
        self._reset_client()

    def _content_url(self, path_or_url: str) -> str:
        if path_or_url.startswith("http"):
            return path_or_url
        return f"{self.config.content_base}{path_or_url}"

    @staticmethod
    def _is_wall(response: httpx.Response) -> bool:
        if response.status_code in WALL_STATUS:
            return True
        content_type = response.headers.get("content-type", "")
        if "text/html" not in content_type:
            return False
        snippet = response.text[:800].lower()
        return any(marker.lower() in snippet for marker in WALL_MARKERS)

    @staticmethod
    def _looks_walled(text: str) -> bool:
        snippet = text[:800].lower()
        if any(marker.lower() in snippet for marker in WALL_MARKERS):
            return True
        return text.lstrip().startswith("<") and "{" not in text[:80]

    @staticmethod
    def _finalize(payload: dict[str, Any]) -> None:
        error = payload.get("error")
        if error and not payload.get("success"):
            message = str(error)
            if any(hint in message.lower() for hint in LOGIN_HINTS):
                raise NotLoggedIn(f"Z-Library rejected the session: {message}")
            raise ZlibError(f"Z-Library API error: {message}")

    def _sleep_backoff(
        self,
        attempt: int,
        response: httpx.Response | None = None,
        error: str | None = None,
    ) -> None:
        """Wait before a retry: honour Retry-After, otherwise 1s, 2s, 4s…"""
        delay = min(2.0**attempt, 8.0)
        if response is not None:
            retry_after = response.headers.get("retry-after", "").strip()
            if retry_after.isdigit():
                delay = min(float(retry_after), 30.0)
            elif retry_after:
                try:
                    from email.utils import parsedate_to_datetime

                    target = parsedate_to_datetime(retry_after).timestamp()
                    delay = min(max(target - time.time(), 0.0), 30.0)
                except (TypeError, ValueError):
                    pass
        reason = f"HTTP {response.status_code}" if response is not None else (error or "error")
        self._log(f"{reason}; retrying in {delay:.1f}s")
        time.sleep(delay)

    def _log(self, message: str) -> None:
        if self.verbose:
            print(f"[transport] {message}")


def _clean(data: dict[str, Any] | None) -> dict[str, Any] | None:
    if not data:
        return data
    return {k: v for k, v in data.items() if v is not None}


def _unwrap(payload: Any) -> dict[str, Any]:
    """Normalise ``{"response": {...}}`` (rpc.php) and flat eapi payloads."""
    if isinstance(payload, dict):
        if "response" in payload and isinstance(payload["response"], dict):
            inner = payload["response"]
            if "success" not in inner and "success" in payload:
                inner.setdefault("success", payload["success"])
            return inner
        return payload
    raise ZlibError(f"Unexpected API response: {type(payload).__name__}")
