"""Account creation.

Z-Library's JSON gateways no longer accept ``POST /eapi/user/registration``
(they answer "Please use https://z-lib.sk to create an account"), but the two
step e-mail flow still works:

1. ``POST /papi/user/verification/send-code``  → mails a numeric code
2. ``POST /rpc.php`` with ``verifyCode``       → creates the account and sets
   ``remix_userid`` / ``remix_userkey`` cookies

The payload shapes below mirror what the official clients send; the extra
``isModal`` key is sent alongside ``isModa`` because the site has shipped both
spellings over time and ignores unknown fields.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SEND_CODE_PATH = "/papi/user/verification/send-code"
VERIFY_PATH = "/rpc.php"

MIN_PASSWORD_LENGTH = 8


def send_code_payload(email: str, password: str, name: str) -> dict[str, Any]:
    return {
        "email": email.strip(),
        "password": password,
        "name": name.strip(),
        "rx": 215,
        "action": "registration",
        "site_mode": "books",
        "isSinglelogin": 1,
    }


def verify_payload(email: str, password: str, name: str, code: str) -> dict[str, Any]:
    return {
        "email": email.strip(),
        "password": password,
        "name": name.strip(),
        "verifyCode": code.strip(),
        "rx": 215,
        "action": "registration",
        "redirectUrl": "",
        "isModal": 1,
        "isModa": 1,
        "gg_json_mode": 1,
    }


def unwrap(data: Any) -> dict[str, Any]:
    """Flatten ``{"errors": [], "response": {...}}`` returned by ``/rpc.php``."""
    if not isinstance(data, dict):
        return {}
    inner = data.get("response")
    if isinstance(inner, dict):
        merged = dict(inner)
        if "success" not in merged and "success" in data:
            merged["success"] = data["success"]
        if data.get("errors"):
            merged.setdefault("errors", data["errors"])
        return merged
    return data


def error_message(payload: Mapping[str, Any]) -> str | None:
    """Return a human error for a failed registration step, else ``None``."""
    if payload.get("validationError"):
        message = str(payload.get("message") or "Validation failed.")
        fields = payload.get("fields") or []
        if isinstance(fields, list) and fields:
            message += f" (field: {', '.join(str(f) for f in fields)})"
        return message
    if payload.get("success") in (0, False):
        message = str(payload.get("error") or payload.get("message") or "Registration failed.")
        fields = payload.get("fields") or []
        if isinstance(fields, list) and fields:
            message += f" (field: {', '.join(str(f) for f in fields)})"
        return message
    errors = payload.get("errors")
    if isinstance(errors, list) and errors:
        return "; ".join(str(e) for e in errors)
    return None


def tokens_from(
    cookies: Mapping[str, str], payload: Mapping[str, Any] | None = None
) -> dict[str, str] | None:
    """Collect the session tokens from the cookie jar, falling back to the body."""
    userid = cookies.get("remix_userid")
    userkey = cookies.get("remix_userkey")
    if userid and userkey:
        return {"remix_userid": str(userid), "remix_userkey": str(userkey)}

    user = (payload or {}).get("user")
    if isinstance(user, dict) and user.get("id") and user.get("remix_userkey"):
        return {"remix_userid": str(user["id"]), "remix_userkey": str(user["remix_userkey"])}
    return None


def validate_password(password: str) -> str | None:
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
    return None
