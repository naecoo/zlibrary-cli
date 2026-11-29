"""Command line interface.

zlib login             save a session (API login, no browser needed)
zlib search "query"    search the catalogue
zlib info <ref>        book details + available formats
zlib download <ref>    download one book
zlib get "query"       search + pick + download in one step
zlib whoami            account and daily quota
zlib doctor            self-check
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import typer

from . import __version__
from .api import ZlibAPI, choose_mirror
from .browser import BrowserSession
from .config import BROWSER_UA, Config, home_dir
from .download import build_stem, choose_variant, download_book, pick_best
from .errors import Blocked, NotFound, ZlibError
from .models import Book
from .output import (
    console,
    emit_json,
    err_console,
    fail,
    ok,
    render_book,
    render_download,
    render_profile,
    render_report,
    render_search,
    render_variants,
    warn,
)
from .register import (
    SEND_CODE_PATH,
    VERIFY_PATH,
    send_code_payload,
    tokens_from,
    validate_password,
    verify_payload,
)
from .register import (
    error_message as register_error,
)
from .register import (
    unwrap as unwrap_register,
)
from .session import Session as SessionStore
from .session import User, clear_session
from .transport import Transport

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="Search and download books from Z-Library.",
)
config_app = typer.Typer(no_args_is_help=True, help="Show or change settings.")
app.add_typer(config_app, name="config")


# --------------------------------------------------------------------- #
# plumbing
# --------------------------------------------------------------------- #
@dataclass
class Env:
    config: Config
    session: SessionStore | None
    transport: Transport
    api: ZlibAPI
    json_mode: bool


@contextmanager
def open_env(
    domain: str | None = None,
    api_host: str | None = None,
    verbose: bool = False,
    json_mode: bool = False,
    require_login: bool = True,
) -> Iterator[Env]:
    config = Config.load()
    if api_host:
        config.api_host = _host(api_host)
    if domain:
        config.domain = _host(domain)

    session = SessionStore.load()
    if session:
        config.api_host = config.api_host or session.api_host or None
        config.domain = config.domain or session.domain or config.domain
    if require_login and (session is None or not session.logged_in):
        from .errors import NotLoggedIn

        raise NotLoggedIn()

    transport = Transport(config, session, verbose=verbose)
    api = ZlibAPI(transport, config, session)
    try:
        yield Env(config=config, session=session, transport=transport, api=api, json_mode=json_mode)
    finally:
        transport.close()


def _host(value: str) -> str:
    return value.strip().removeprefix("https://").removeprefix("http://").strip("/")


def _printer(json_mode: bool):
    """Human chatter must never pollute stdout in --json mode."""
    return (err_console if json_mode else console).print


def _resolve(api: ZlibAPI, ref: str) -> Book:
    try:
        return api.resolve(ref)
    except ValueError as exc:
        raise NotFound(str(exc)) from exc


# --------------------------------------------------------------------- #
# login / account
# --------------------------------------------------------------------- #
@app.command()
def login(
    email: str = typer.Option(None, "--email", "-e", help="Account email (prompted if omitted)."),
    password: str = typer.Option(
        None, "--password", "-p", help="Account password (prompted if omitted)."
    ),
    api_host: str = typer.Option(
        None, "--api-host", help="Force an API gateway (zlib.li, z-library.ec…)."
    ),
    domain: str = typer.Option(None, "--domain", "-d", help="Force a content mirror."),
    browser: bool = typer.Option(
        False, "--browser", help="Log in through a real browser window instead of the API."
    ),
    headed: bool = typer.Option(
        True, "--headed/--headless", help="Show the browser window (with --browser)."
    ),
    refresh: bool = typer.Option(False, "--refresh", help="Re-validate the saved session."),
    wait: int = typer.Option(300, "--wait", help="Seconds to wait for an interactive login."),
    cookie_file: str = typer.Option(
        None, "--cookie-file", help="Import a Playwright storage_state.json."
    ),
    json_out: bool = typer.Option(False, "--json", "-j", help="Machine-readable output."),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Save a session once; every command reuses it."""
    config = Config.load()
    if api_host:
        config.api_host = _host(api_host)
    if domain:
        config.domain = _host(domain)
    print_ = _printer(json_out)

    session = SessionStore.load()
    if refresh and session and session.logged_in:
        session = _verify_session(config, session, print_)
        _apply_best_mirror(config, session, print_)
        _emit_login(json_out, config, session, refreshed=True)
        return

    if browser or cookie_file:
        session = _browser_login(config, email, password, cookie_file, headed, wait, print_)
    else:
        session = _api_login(config, email, password, print_)

    _apply_best_mirror(config, session, print_)
    _emit_login(json_out, config, session, refreshed=False)


@app.command()
def register(
    email: str = typer.Option(
        None, "--email", "-e", help="E-mail to register (prompted if omitted)."
    ),
    name: str = typer.Option(
        None, "--name", help="Display name (defaults to the e-mail local part)."
    ),
    password: str = typer.Option(None, "--password", "-p", help="Password (prompted if omitted)."),
    code: str = typer.Option(None, "--code", help="Verification code from the e-mail."),
    api_host: str = typer.Option(None, "--api-host", help="Force an API gateway."),
    domain: str = typer.Option(None, "--domain", "-d", help="Force a content mirror."),
    browser: bool = typer.Option(
        False, "--browser", help="Create the account in a browser window instead."
    ),
    headed: bool = typer.Option(True, "--headed/--headless", help="Show the browser window."),
    wait: int = typer.Option(300, "--wait", help="Seconds to wait for an interactive sign-up."),
    json_out: bool = typer.Option(False, "--json", "-j", help="Machine-readable output."),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Create a new Z-Library account (e-mail verification)."""
    config = Config.load()
    if api_host:
        config.api_host = _host(api_host)
    if domain:
        config.domain = _host(domain)
    print_ = _printer(json_out)

    if browser:
        session = _browser_register(config, headed, wait, print_)
    else:
        session = _api_register(config, email, name, password, code, print_)

    _emit_login(json_out, config, session, refreshed=False)


def _api_register(
    config: Config,
    email: str | None,
    name: str | None,
    password: str | None,
    code: str | None,
    print_,
) -> SessionStore:
    import httpx

    if not email:
        if not sys.stdin.isatty():
            raise ZlibError("Missing --email.", hint="zlib register -e you@example.com")
        email = typer.prompt("E-mail")
    email = email.strip()
    # A display name is cosmetic; never block a scripted sign-up on it.
    name = (name or email.split("@")[0]).strip()
    if not password:
        if not sys.stdin.isatty():
            raise ZlibError(
                "Missing --password.",
                hint="Pass -p, or run `zlib register -e <email>` in a terminal to type it safely.",
            )
        password = typer.prompt("Password", hide_input=True, confirmation_prompt=True)
    problem = validate_password(password)
    if problem:
        raise ZlibError(problem)

    hosts = ([config.api_host] if config.api_host else []) + [
        h for h in config.api_hosts if h != config.api_host
    ]
    failures: list[str] = []
    client: httpx.Client | None = None
    host = ""

    for candidate in hosts:
        print_(f"[dim]requesting a verification code via {candidate}…[/dim]")
        attempt = httpx.Client(
            base_url=f"https://{candidate}",
            headers={"user-agent": BROWSER_UA, "accept": "application/json, text/plain, */*"},
            timeout=config.timeout,
            proxy=config.proxy,
            follow_redirects=True,
        )
        try:
            response = attempt.post(SEND_CODE_PATH, data=send_code_payload(email, password, name))
            payload = unwrap_register(_safe_json(response))
        except Exception as exc:  # noqa: BLE001 - gateway rotation
            failures.append(f"{candidate}: {type(exc).__name__}")
            attempt.close()
            continue

        message = register_error(payload)
        if message is None:
            client, host = attempt, candidate
            break
        attempt.close()
        failures.append(f"{candidate}: {message}")
        if payload.get("fields") or payload.get("validationError"):
            break  # bad input — another gateway will refuse the same way

    if client is None:
        raise ZlibError(
            "Could not request a verification code — " + "; ".join(failures),
            hint="Try a different e-mail, or create the account in a browser: "
            "zlib register --browser --headed",
        )

    try:
        print_(f"[green]✓[/green] verification code sent to [bold]{email}[/bold]")
        if not code:
            code = typer.prompt("Verification code from the e-mail")
        response = client.post(VERIFY_PATH, data=verify_payload(email, password, name, code))
        payload = unwrap_register(_safe_json(response))
        message = register_error(payload)
        if message:
            raise ZlibError(
                f"Registration failed: {message}",
                hint="Check the code (it expires), or retry: zlib register --code <code>",
            )

        jar = {cookie.name: cookie.value for cookie in client.cookies.jar}
        tokens = tokens_from(jar, payload)
        if tokens is None:
            raise ZlibError(
                "The account may exist, but no session token was returned.",
                hint="Try logging in: zlib login -e " + email,
            )
    finally:
        client.close()

    session = SessionStore(
        api_host=host,
        domain=config.domain,
        cookies=[
            {"name": key, "value": value, "domain": scope, "path": "/"}
            for key, value in tokens.items()
            for scope in {host, config.domain}
        ],
        user=User(id=tokens["remix_userid"], key=tokens["remix_userkey"], email=email, name=name),
    )
    config.api_host = host
    try:
        session = _verify_session(config, session, print_)
    except ZlibError as exc:
        session.save()
        config.save()
        warn(
            f"Account created, but it is not active yet ({exc}). "
            f"Confirm the e-mail, then run: zlib login -e {email}"
        )
    return session


def _browser_register(config: Config, headed: bool, wait: int, print_) -> SessionStore:
    browser = BrowserSession(config, headless=not headed)
    browser.start()
    try:
        print_("[dim]opening the sign-up page…[/dim]")
        try:
            browser.open_interactive("/registration", timeout_s=max(wait, 60))
        except Blocked:
            warn("The sign-up page is behind a check; finish it in the window if it appears.")
        print_(
            "\n[bold]Create the account in the browser window.[/bold]\n"
            "[dim]The CLI detects the new session automatically; Ctrl-C to abort.[/dim]\n"
        )
        if not browser.wait_for_login(timeout_s=wait):
            raise ZlibError(
                "No new session detected before the timeout.",
                hint=f"Retry with a longer window: zlib register --browser --wait {wait * 2}",
            )
        session = SessionStore(
            api_host=config.api_host or (config.api_hosts[0] if config.api_hosts else ""),
            domain=config.domain,
            cookies=browser.cookies(),
            user_agent=browser.user_agent(),
            user=SessionStore.identity_from_cookies(browser.cookies()),
        )
        try:
            session = _verify_session(config, session, print_)
        except ZlibError as exc:
            session.save()
            warn(f"Session saved, but the account is not active yet ({exc}).")
        return session
    finally:
        browser.close()


def _safe_json(response) -> dict:
    try:
        payload = response.json()
    except ValueError:
        return {"error": f"unexpected response (HTTP {response.status_code})"}
    return payload if isinstance(payload, dict) else {}


def _api_login(config: Config, email: str | None, password: str | None, print_) -> SessionStore:
    import httpx

    if not email:
        if not sys.stdin.isatty():
            raise ZlibError("Missing --email.", hint="zlib login -e you@example.com -p …")
        email = typer.prompt("Z-Library email")
    if not password:
        if not sys.stdin.isatty():
            raise ZlibError(
                "Missing --password.",
                hint="Pass -p, or run `zlib login -e <email>` in a terminal to type it safely.",
            )
        password = typer.prompt(f"Password for {email}", hide_input=True)

    hosts = ([config.api_host] if config.api_host else []) + [
        h for h in config.api_hosts if h != config.api_host
    ]
    errors: list[str] = []
    reasons: list[str] = []
    for host in hosts:
        print_(f"[dim]logging in via {host}…[/dim]")
        try:
            response = httpx.post(
                f"https://{host}/eapi/user/login",
                data={"email": email, "password": password},
                headers={
                    "user-agent": BROWSER_UA,
                    "content-type": "application/x-www-form-urlencoded",
                },
                timeout=config.timeout,
                proxy=config.proxy,
                follow_redirects=True,
            )
            payload = response.json()
        except Exception as exc:  # noqa: BLE001 - host rotation
            errors.append(host)
            reasons.append(type(exc).__name__)
            continue
        if isinstance(payload.get("response"), dict):
            payload = payload["response"]
        if payload.get("success") and payload.get("user"):
            config.api_host = host
            session = SessionStore.from_login_payload(payload, host, config.domain)
            if not session.user or not session.user.key:
                raise ZlibError("Login succeeded but no session token was returned.")
            session = _verify_session(config, session, print_)
            return session
        errors.append(host)
        reasons.append(str(payload.get("error") or "unexpected response"))

    reason = reasons[0] if reasons and len(set(reasons)) == 1 else "; ".join(reasons)
    raise ZlibError(
        f"Login failed — {reason} (tried {', '.join(errors)})",
        hint="Check the credentials, or try: zlib login --browser --headed",
    )


def _verify_session(config: Config, session: SessionStore, print_) -> SessionStore:
    transport = Transport(config, session)
    try:
        payload = transport.get_json("/eapi/user/profile")
    finally:
        transport.close()
    user = payload.get("user") or {}
    if user:
        session.user = User.from_payload(user)
    session.api_host = config.api_host or session.api_host
    session.domain = config.domain or session.domain
    session.save()
    config.api_host = session.api_host
    config.save()
    return session


def _browser_login(
    config: Config,
    email: str | None,
    password: str | None,
    cookie_file: str | None,
    headed: bool,
    wait: int,
    print_,
) -> SessionStore:
    browser = BrowserSession(config, headless=not headed)
    browser.start()
    try:
        print_("[dim]opening the site in a browser…[/dim]")
        try:
            browser.open_interactive("/", timeout_s=max(wait, 60))
        except Blocked:
            # A wall-free API gateway may still be reachable even if the page is not.
            warn("The content mirror is behind a check; falling back to the API gateway only.")

        if cookie_file:
            _import_cookies(browser, cookie_file)
            profile = _profile_in_browser(browser, config)
        elif email and password:
            payload = browser.login_with_password(email, password)
            profile = payload.get("user") if isinstance(payload.get("user"), dict) else {}
            if not profile:
                raise ZlibError(
                    f"Login was rejected: {payload.get('error') or payload}",
                    hint="Retry interactively: zlib login --browser --headed",
                )
        else:
            browser.page.goto(browser.url("/"), wait_until="domcontentloaded")
            print_(
                "\n[bold]Log in in the browser window that just opened.[/bold]\n"
                "[dim]The CLI detects the session automatically; Ctrl-C to abort.[/dim]\n"
            )
            if not browser.wait_for_login(timeout_s=wait):
                raise ZlibError(
                    "No login detected before the timeout.",
                    hint=f"Retry with a longer window: zlib login --browser --wait {wait * 2}",
                )
            profile = _profile_in_browser(browser, config)

        session = SessionStore(
            api_host=config.api_host or (config.api_hosts[0] if config.api_hosts else ""),
            domain=config.domain,
            cookies=browser.cookies(),
            user_agent=browser.user_agent(),
            user=User.from_payload(profile)
            if profile
            else SessionStore.identity_from_cookies(browser.cookies()),
        )
        if not session.logged_in:
            raise ZlibError(
                "The session has no Z-Library credentials.", hint="zlib login --browser --headed"
            )
        session.save()
        config.save()
        return session
    finally:
        browser.close()


def _apply_best_mirror(config: Config, session: SessionStore, print_) -> None:
    """Prefer a content mirror that is not sitting behind the browser wall.

    Best effort: probing is a handful of plain HEAD-ish GETs, and any failure
    (offline, all mirrors walled) simply leaves the configured mirror alone.
    """
    transport = Transport(config, session)
    try:
        results = ZlibAPI(transport, config, session).probe_mirrors()
    except ZlibError:
        return
    finally:
        transport.close()

    best = choose_mirror(results, config.domain)
    if best and best != config.domain:
        print_(f"[dim]content mirror → {best}[/dim]")
        config.domain = best
        config.save()


def _import_cookies(browser: BrowserSession, cookie_file: str) -> None:
    path = Path(cookie_file).expanduser()
    if not path.exists():
        raise ZlibError(f"Cookie file not found: {path}")
    raw = json.loads(path.read_text("utf-8"))
    cookies = raw.get("cookies") if isinstance(raw, dict) else raw
    if not isinstance(cookies, list):
        raise ZlibError("Cookie file must be a Playwright storage_state.json or a cookie list.")
    browser.add_cookies(cookies)


def _profile_in_browser(browser: BrowserSession, config: Config) -> dict:
    response = browser.fetch("/eapi/user/profile", base=config.api_base)
    try:
        payload = json.loads(response.get("text", ""))
    except (json.JSONDecodeError, ValueError):
        return {}
    user = payload.get("user") if isinstance(payload, dict) else None
    return user if isinstance(user, dict) else {}


def _emit_login(json_out: bool, config: Config, session: SessionStore, refreshed: bool) -> None:
    user = session.user
    if json_out:
        emit_json(
            {
                "logged_in": session.logged_in,
                "refreshed": refreshed,
                "api_host": session.api_host,
                "content_domain": session.domain,
                "session_path": str(SessionStore.path()),
                "user": user.to_dict() if user else None,
            }
        )
        return
    ok("Session refreshed." if refreshed else "Logged in.")
    console.print(f"  [dim]api[/dim]      {session.api_host}")
    console.print(f"  [dim]mirror[/dim]   {session.domain}")
    console.print(f"  [dim]session[/dim]  {SessionStore.path()}")
    if user and user.email:
        console.print(f"  [dim]account[/dim]  {user.email}")
    if user and user.downloads_left is not None:
        console.print(
            f"  [dim]quota[/dim]    {user.downloads_left}/{user.downloads_limit} left today"
        )


@app.command()
def logout(json_out: bool = typer.Option(False, "--json", "-j")) -> None:
    """Forget the saved session."""
    clear_session()
    if json_out:
        emit_json({"logged_out": True})
    else:
        ok("Session removed.")


@app.command()
def whoami(
    json_out: bool = typer.Option(False, "--json", "-j"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Show the logged-in account and remaining daily downloads."""
    with open_env(verbose=verbose, json_mode=json_out) as env:
        user = env.api.profile()
        if json_out:
            emit_json(user)
        else:
            render_profile(user)


# --------------------------------------------------------------------- #
# discovery
# --------------------------------------------------------------------- #
@app.command()
def search(
    query: str = typer.Argument(..., help="Title, author, ISBN or publisher."),
    limit: int = typer.Option(20, "--limit", "-l", help="Results per page."),
    page: int = typer.Option(1, "--page", help="Page number."),
    lang: list[str] = typer.Option(None, "--lang", help="Language filter (zh, en, …). Repeatable."),
    ext: list[str] = typer.Option(None, "--ext", help="Format filter (epub, pdf, …). Repeatable."),
    year_from: int = typer.Option(None, "--year-from"),
    year_to: int = typer.Option(None, "--year-to"),
    order: str = typer.Option(None, "--order", help="popular | newest | recent"),
    domain: str = typer.Option(None, "--domain", "-d"),
    json_out: bool = typer.Option(False, "--json", "-j"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Search the catalogue."""
    with open_env(domain=domain, verbose=verbose, json_mode=json_out, require_login=False) as env:
        result = env.api.search(
            query,
            page=page,
            limit=limit,
            languages=lang or [],
            extensions=ext or [],
            year_from=year_from,
            year_to=year_to,
            order=order,
        )
        if json_out:
            emit_json(result.to_dict())
        else:
            render_search(result)


@app.command()
def info(
    ref: str = typer.Argument(..., help="Book URL, id or id/hash."),
    formats: bool = typer.Option(
        True, "--formats/--no-formats", help="Also list download formats."
    ),
    domain: str = typer.Option(None, "--domain", "-d"),
    json_out: bool = typer.Option(False, "--json", "-j"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Show book details."""
    with open_env(domain=domain, verbose=verbose, json_mode=json_out, require_login=False) as env:
        book = _resolve(env.api, ref)
        variants = env.api.formats(book) if formats else []
        if json_out:
            payload = book.to_dict()
            payload["formats"] = [v.to_dict() for v in variants]
            emit_json(payload)
        else:
            render_book(book, variants)


@app.command()
def formats(
    ref: str = typer.Argument(..., help="Book URL, id or id/hash."),
    domain: str = typer.Option(None, "--domain", "-d"),
    json_out: bool = typer.Option(False, "--json", "-j"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """List the file variants available for a book."""
    with open_env(domain=domain, verbose=verbose, json_mode=json_out, require_login=False) as env:
        book = _resolve(env.api, ref)
        variants = env.api.formats(book)
        if json_out:
            emit_json(
                {"ref": book.ref, "title": book.title, "formats": [v.to_dict() for v in variants]}
            )
        else:
            render_variants(book, variants)


# --------------------------------------------------------------------- #
# download
# --------------------------------------------------------------------- #
@app.command()
def download(
    ref: str = typer.Argument(..., help="Book URL, id or id/hash."),
    fmt: str = typer.Option(
        None, "--format", "-f", help="epub | pdf | mobi … (default: first available)."
    ),
    out: Path = typer.Option(None, "--out", "-o", help="Destination directory."),
    name: str = typer.Option(
        None, "--name", "-n", help="Override the file name (without extension)."
    ),
    force: bool = typer.Option(False, "--force", help="Re-download even if the file exists."),
    retries: int = typer.Option(None, "--retries", help="Retry interrupted transfers N times."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Resolve and report without downloading."
    ),
    browser: bool = typer.Option(False, "--browser", help="Fetch through a real browser window."),
    domain: str = typer.Option(None, "--domain", "-d"),
    json_out: bool = typer.Option(False, "--json", "-j"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Download a book."""
    with open_env(domain=domain, verbose=verbose, json_mode=json_out) as env:
        if retries:
            env.config.retries = retries
        book = _resolve(env.api, ref)
        target_dir = Path(out).expanduser() if out else env.config.out_dir

        if dry_run:
            variants = env.api.formats(book)
            chosen = choose_variant(variants, fmt, env.config.formats)
            payload = {
                "dry_run": True,
                "book": book.to_dict(),
                "format": chosen.to_dict(),
                "path": str(target_dir / f"{name or build_stem(book)}.{chosen.extension}"),
            }
            if json_out:
                emit_json(payload)
            else:
                render_book(book, variants)
            return

        if browser:
            env.transport.force_browser(headed=True)

        if json_out:
            result = download_book(env.api, env.transport, book, fmt, target_dir, name, force)
            emit_json(result.to_dict())
        else:
            with console.status(f"[dim]downloading {book.title}…[/dim]"):
                result = download_book(env.api, env.transport, book, fmt, target_dir, name, force)
            render_download(result)


@app.command()
def get(
    query: str = typer.Argument(..., help="Search query, e.g. a title and author."),
    fmt: str = typer.Option(None, "--format", "-f", help="Preferred format (epub, pdf, …)."),
    limit: int = typer.Option(10, "--limit", "-l", help="Candidates to consider."),
    out: Path = typer.Option(None, "--out", "-o", help="Destination directory."),
    pick: int = typer.Option(
        None, "--pick", help="Choose the Nth search result instead of guessing."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Never prompt; take the best match."),
    retries: int = typer.Option(None, "--retries", help="Retry interrupted transfers N times."),
    lang: list[str] = typer.Option(None, "--lang"),
    domain: str = typer.Option(None, "--domain", "-d"),
    json_out: bool = typer.Option(False, "--json", "-j"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Search, choose the best match and download it in one step."""
    with open_env(domain=domain, verbose=verbose, json_mode=json_out) as env:
        if retries:
            env.config.retries = retries
        page = env.api.search(query, limit=max(limit, pick or 0), languages=lang or [])
        candidates = page.books
        if not candidates:
            raise NotFound(f"No results for {query!r}.")

        if pick:
            if pick > len(candidates):
                raise NotFound(f"--pick {pick} is out of range (got {len(candidates)} results).")
            chosen = candidates[pick - 1]
        elif not yes and not json_out and sys.stdin.isatty() and len(candidates) > 1:
            render_search(page)
            index = typer.prompt("Pick a result", default=1, type=int)
            chosen = candidates[min(max(index, 1), len(candidates)) - 1]
        else:
            chosen = pick_best(candidates, query, fmt)

        if not json_out:
            ok(f"Chose [bold]{chosen.title}[/bold] — {chosen.author or 'unknown'} ({chosen.ref})")

        target_dir = Path(out).expanduser() if out else env.config.out_dir
        if json_out:
            result = download_book(env.api, env.transport, chosen, fmt, target_dir)
            emit_json(result.to_dict())
        else:
            with console.status("[dim]downloading…[/dim]"):
                result = download_book(env.api, env.transport, chosen, fmt, target_dir)
            render_download(result)


# --------------------------------------------------------------------- #
# configuration + diagnostics
# --------------------------------------------------------------------- #
@config_app.command("show")
def config_show(json_out: bool = typer.Option(False, "--json", "-j")) -> None:
    """Print the effective configuration."""
    from dataclasses import asdict

    config = Config.load()
    payload = asdict(config)
    payload["home"] = str(home_dir())
    if json_out:
        emit_json(payload)
        return
    for key, value in payload.items():
        if isinstance(value, list):
            value = ", ".join(str(v) for v in value)
        console.print(f"[cyan]{key:<13}[/cyan] {value}")


@config_app.command("set")
def config_set(
    key: str = typer.Argument(..., help="Setting name (see `zlib config show`)."),
    value: str = typer.Argument(..., help="New value. Lists are comma separated."),
) -> None:
    """Change a setting."""
    config = Config.load()
    try:
        config.set(key, value)
    except KeyError:
        fail(f"Unknown setting {key!r}.")
        raise typer.Exit(7) from None
    ok(f"{key} = {value}")


@config_app.command("path")
def config_path() -> None:
    """Print where config, session and browser profile live."""
    console.print(str(home_dir()))
    for name in ("config.json", "session.json", "browser_profile"):
        console.print(f"  [dim]{name}[/dim] {home_dir() / name}")


@app.command()
def domains(
    probe: bool = typer.Option(False, "--probe", help="Check each mirror over plain HTTP."),
    json_out: bool = typer.Option(False, "--json", "-j"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """List API gateways and the content mirrors the site currently advertises."""
    with open_env(json_mode=json_out, verbose=verbose, require_login=False) as env:
        mirrors = env.api.domains()
        probed = {row["domain"]: row for row in env.api.probe_mirrors()} if probe else {}
        if json_out:
            emit_json(
                {
                    "api_hosts": env.config.api_hosts,
                    "current_api_host": env.config.api_host,
                    "content_domain": env.config.domain,
                    "mirrors": [
                        {
                            **mirror,
                            **(
                                {"probe": probed[mirror["domain"]]}
                                if mirror.get("domain") in probed
                                else {}
                            ),
                        }
                        for mirror in mirrors
                    ],
                }
            )
            return
        console.print("[bold]API gateways[/bold] [dim](no browser check)[/dim]")
        for host in env.config.api_hosts:
            marker = "[green]→[/green]" if host == env.config.api_host else " "
            console.print(f" {marker} https://{host}")
        console.print("\n[bold]Content mirrors[/bold] [dim](pages + file links)[/dim]")
        for mirror in mirrors:
            name = mirror.get("domain", "")
            marker = "[green]→[/green]" if name == env.config.domain else " "
            state = "" if mirror.get("available", True) else " [red](unavailable)[/red]"
            if name in probed:
                row = probed[name]
                state += (
                    " [green]usable[/green]"
                    if row["usable"]
                    else f" [yellow]walled/HTTP {row['status']}[/yellow]"
                )
            console.print(f" {marker} https://{name}{state}")


@app.command()
def doctor(
    json_out: bool = typer.Option(False, "--json", "-j"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Check the local setup, the API gateway and the session."""
    rows: list[tuple[str, str, bool]] = []

    try:
        import playwright  # noqa: F401

        rows.append(("playwright package", "installed", True))
    except ImportError:
        rows.append(("playwright package", "missing — pip install playwright", False))

    session = SessionStore.load()
    if session and session.logged_in:
        user = session.user
        label = user.email if user and user.email else (user.id if user else "session")
        rows.append(("session", f"{label} @ {session.api_host}", not session.is_expired()))
    elif session:
        rows.append(("session", "saved without credentials — run zlib login", False))
    else:
        rows.append(("session", "missing — run zlib login", False))

    config = Config.load()
    out_dir = config.out_dir
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        rows.append(("download dir", str(out_dir), True))
    except OSError as exc:
        rows.append(("download dir", f"{out_dir} ({exc})", False))

    transport = Transport(config, session, verbose=verbose)
    started = time.monotonic()
    try:
        transport.get_json("/eapi/info")
        host = config.api_host or config.api_hosts[0]
        elapsed = (time.monotonic() - started) * 1000
        rows.append(("api gateway", f"{host} · {elapsed:.0f} ms", True))
        if session and session.logged_in:
            try:
                transport.get_json("/eapi/user/profile")
                rows.append(("account", "credentials accepted", True))
            except ZlibError as exc:
                rows.append(("account", str(exc)[:70], False))
    except ZlibError as exc:
        rows.append(("api gateway", str(exc)[:70], False))
    finally:
        transport.close()

    if json_out:
        emit_json({"checks": [{"name": n, "detail": d, "ok": g} for n, d, g in rows]})
    else:
        render_report("zlib doctor", rows)
    if not all(good for _, _, good in rows):
        raise typer.Exit(1) from None


@app.command()
def version() -> None:
    """Print the version."""
    console.print(f"zlib {__version__}")


def main() -> None:
    try:
        app(prog_name="zlib")
    except ZlibError as exc:
        fail(str(exc))
        if exc.hint:
            err_console.print(f"[dim]hint[/dim] {exc.hint}")
        raise SystemExit(exc.exit_code) from None
    except ValueError as exc:
        fail(str(exc))
        raise SystemExit(2) from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
