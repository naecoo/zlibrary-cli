"""Errors raised by the zlibrary CLI.

Each error carries a stable ``exit_code`` so scripts and agents can branch on
failure kind instead of parsing English text.
"""

from __future__ import annotations


class ZlibError(Exception):
    """Base class for all zlibrary-cli errors."""

    exit_code = 1
    hint: str | None = None

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        if hint:
            self.hint = hint


class NotLoggedIn(ZlibError):
    exit_code = 3

    def __init__(self, message: str = "Not logged in to Z-Library.") -> None:
        super().__init__(message, hint="Run: zlib login")


class Blocked(ZlibError):
    """Anti-bot wall (DiamWall / Cloudflare) refused the request."""

    exit_code = 4

    def __init__(
        self,
        message: str = "Request blocked by the site's anti-bot wall.",
        hint: str | None = "Run: zlib login --browser --headed",
    ) -> None:
        super().__init__(message, hint)


class NotFound(ZlibError):
    exit_code = 2


class DownloadFailed(ZlibError):
    exit_code = 5


class QuotaExceeded(ZlibError):
    """The account's daily download limit is used up."""

    exit_code = 5

    def __init__(self, message: str = "Daily download limit reached.") -> None:
        super().__init__(
            message,
            hint=(
                "Wait for the countdown the site prints, "
                "or raise the limit with a donation/premium account."
            ),
        )


class GatewayError(ZlibError):
    """No API gateway answered — a transport problem, not a bad book reference."""

    exit_code = 4


class Transient(DownloadFailed):
    """A retryable transfer problem (network drop, 5xx, partially received file).

    Callers should fetch a fresh download link and resume; the one-shot URL is
    not reused.
    """


class BrowserMissing(ZlibError):
    exit_code = 6

    def __init__(self) -> None:
        super().__init__(
            "Playwright Chromium is not installed.",
            hint="Run: python -m playwright install chromium",
        )


class ConfigError(ZlibError):
    exit_code = 7
