"""Saved login session: cookies, identity, API host and browser fingerprint."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import BROWSER_UA, home_dir

AUTH_COOKIES = ("remix_userid", "remix_userkey")


@dataclass
class User:
    id: str
    key: str
    email: str | None = None
    name: str | None = None
    downloads_left: int | None = None
    downloads_limit: int | None = None

    @property
    def token_dict(self) -> dict[str, str]:
        return {"remix_userid": self.id, "remix_userkey": self.key}

    @classmethod
    def from_payload(cls, user: dict[str, Any]) -> User:
        limit = _int(user.get("downloads_limit"))
        today = _int(user.get("downloads_today"))
        return cls(
            id=str(user.get("id") or ""),
            key=str(user.get("remix_userkey") or ""),
            email=user.get("email"),
            name=user.get("name"),
            downloads_left=limit - today if limit is not None and today is not None else None,
            downloads_limit=limit,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _int(value: Any) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


@dataclass
class Session:
    api_host: str
    domain: str
    cookies: list[dict[str, Any]] = field(default_factory=list)
    origins: list[dict[str, Any]] = field(default_factory=list)
    user_agent: str = BROWSER_UA
    user: User | None = None
    saved_at: str = ""

    # ---- persistence -------------------------------------------------
    @staticmethod
    def path() -> Path:
        return home_dir() / "session.json"

    @classmethod
    def load(cls) -> Session | None:
        path = cls.path()
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        user = raw.get("user")
        return cls(
            api_host=raw.get("api_host") or raw.get("domain", ""),
            domain=raw.get("domain", ""),
            cookies=raw.get("cookies", []),
            origins=raw.get("origins", []),
            user_agent=raw.get("user_agent") or BROWSER_UA,
            user=User(**user) if isinstance(user, dict) else None,
            saved_at=raw.get("saved_at", ""),
        )

    def save(self) -> None:
        path = self.path()
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n", "utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["saved_at"] = self.saved_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
        return data

    # ---- construction ------------------------------------------------
    @classmethod
    def from_login_payload(cls, payload: dict[str, Any], api_host: str, domain: str) -> Session:
        user = User.from_payload(payload.get("user") or {})
        cookies: list[dict[str, Any]] = []
        if user.id and user.key:
            cookies = [
                {"name": "remix_userid", "value": user.id, "domain": api_host, "path": "/"},
                {"name": "remix_userkey", "value": user.key, "domain": api_host, "path": "/"},
                {"name": "remix_userid", "value": user.id, "domain": domain, "path": "/"},
                {"name": "remix_userkey", "value": user.key, "domain": domain, "path": "/"},
            ]
        return cls(api_host=api_host, domain=domain, cookies=cookies, user=user)

    @classmethod
    def from_storage_state(
        cls, state: dict[str, Any], api_host: str, domain: str, user_agent: str
    ) -> Session:
        return cls(
            api_host=api_host,
            domain=domain,
            cookies=state.get("cookies", []),
            origins=state.get("origins", []),
            user_agent=user_agent or BROWSER_UA,
            user=cls.identity_from_cookies(state.get("cookies", [])),
        )

    @staticmethod
    def identity_from_cookies(cookies: Iterable[dict[str, Any]]) -> User | None:
        jar = {c.get("name"): c.get("value") for c in cookies}
        uid, ukey = jar.get("remix_userid"), jar.get("remix_userkey")
        if uid and ukey:
            return User(id=str(uid), key=str(ukey))
        return None

    # ---- queries -----------------------------------------------------
    @property
    def logged_in(self) -> bool:
        return bool(self.auth_tokens())

    def cookie(self, name: str) -> str | None:
        for cookie in self.cookies:
            if cookie.get("name") == name:
                return cookie.get("value")
        return None

    def auth_tokens(self) -> dict[str, str]:
        if self.user and self.user.id and self.user.key:
            return self.user.token_dict
        tokens = {name: self.cookie(name) for name in AUTH_COOKIES}
        return {k: v for k, v in tokens.items() if v}

    def httpx_cookies(self) -> httpx.Cookies:  # noqa: F821 - imported lazily
        import httpx

        jar = httpx.Cookies()
        for cookie in self.cookies:
            name, value = cookie.get("name"), cookie.get("value")
            if not name or value is None:
                continue
            jar.set(
                name,
                value,
                domain=cookie.get("domain") or self.api_host,
                path=cookie.get("path") or "/",
            )
        return jar

    def is_expired(self, max_age_days: int = 90) -> bool:
        if not self.saved_at:
            return True
        try:
            saved = datetime.fromisoformat(self.saved_at)
        except ValueError:
            return True
        return (datetime.now(timezone.utc) - saved).days > max_age_days

    def as_storage_state(self) -> dict[str, Any]:
        return {"cookies": self.cookies, "origins": self.origins}


def clear_session() -> None:
    path = Session.path()
    if path.exists():
        os.remove(path)
