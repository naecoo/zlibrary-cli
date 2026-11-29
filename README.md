# zlibrary-cli

**English** | [简体中文](README_ZH.md)

Listed on [skills.sh](https://www.skills.sh/naecoo/zlibrary-cli) — install with `npx skills add naecoo/zlibrary-cli`.

![CI](https://github.com/naecoo/zlibrary-cli/actions/workflows/ci.yml/badge.svg)

> A command line tool that searches, inspects and downloads books from Z-Library — packaged both as a CLI and as an agent skill.

Search by keyword, so no book URL is needed up front, and **logging in needs no captcha**:

```bash
zlib login -e you@example.com            # API gateway, plain HTTP, no browser
zlib search "SRE" --lang en --ext epub   # search
zlib get "Site Reliability Engineering" --format epub
zlib download 1234567/abcdef -f pdf
```

---

## Features

- 🔎 **Search** — title / author / ISBN, with language, format, year, ordering and paging
- ⚡ **Plain HTTP** — login, search, metadata and download links all go through the site's `/eapi` JSON API, usually answering in well under a second, with no browser
- 🧱 **Layered fallbacks** — if an API gateway refuses, the next one is tried automatically; if a content mirror shows its human check (DiamWall), the CLI falls back to a real Chromium and asks you to click once
- 📦 **Format choice** — `--format epub|pdf|mobi|…`, available formats listed per book; the file is sniffed after download so a wrong suffix gets corrected
- 🧾 **Scriptable** — every command supports `--json` (stdout carries nothing but JSON) and semantic exit codes (0 ok / 2 not found / 3 not logged in / 4 blocked / 5 download failed / 6 Chromium missing / 7 config error)
- 🤖 **Agent skill** — ships `SKILL.md`, so an agent knows exactly which command to run and how to read the JSON

## How it works

The site has two layers; the CLI uses each for what it does best:

```text
                      ┌──────────────────────────────────┐
  zlib login  ───────►│ API gateway  zlib.li / *.ec      │  plain HTTP, no check
  zlib search         │  /eapi/user/login                │  → remix_userid/key
  zlib info     ─────►│  /eapi/book/search               │
  zlib download       │  /eapi/book/{id}/{hash}/file     │  → one-shot download URL
                      └──────────────────────────────────┘
                                     │ the URL lives on a mirror
                                     ▼
                      ┌──────────────────────────────────┐
                      │ mirror  z-library.sk / 1lib.sk   │  human check (DiamWall)
                      │  httpx first → browser if walled  │  one click, then reused
                      └──────────────────────────────────┘
```

The download URL is a **one-shot link**: a plain `GET` with the
`remix-userid` / `remix-userkey` headers plus cookies is enough — no button
clicking. Only when that mirror insists on a human check does the CLI open a
browser (`--browser`).

## Install

```bash
git clone <this-repo> zlibrary-cli && cd zlibrary-cli

uv sync                        # or: pip install -e .
uv tool install --editable .   # optional: puts `zlib` on PATH
uv run playwright install chromium   # only needed for the browser fallback
```

Python ≥ 3.10. No `uv`? A plain venv plus `pip install -e .` works too.

## Quick start

```bash
# 0) No account yet? Register first (e-mail verification, still no browser)
zlib register -e you@example.com       # mails a code → enter it → logged in

# 1) Log in (non-interactive, no browser)
zlib login -e you@example.com          # password is prompted; -p also works
zlib login                             # use this to log in inside a browser

# 2) Search
zlib search "designing data-intensive applications" --lang en --ext epub --limit 5

# 3) Download (a ref has four accepted shapes, see below)
zlib download 1234567/abcdef --format epub -o ~/Books

# 4) One shot: search + pick the best match + download
zlib get "Deep Work" --format epub
```

### The four shapes of a book ref

```text
1234567/abcdef                                     ← the ref from search results (safest)
https://z-library.sk/book/1234567/abcdef/title     ← a full book URL
https://zlib.li/book/oDvlxJJEO6/title.html         ← a short-token URL
oDvlxJJEO6                                          ← a bare token
```

`info` and `formats` use **public metadata**, so they work without logging in;
`search` and `download` require a session.

## Commands

| Command | What it does |
| --- | --- |
| `zlib register [-e email] [--name] [-p password] [--code code] [--browser]` | Create an account (e-mailed code; `--browser` opens a window) |
| `zlib login [-e email] [-p password] [--browser] [--refresh] [--cookie-file f]` | API login (default) / browser login / re-validate / import a storage_state |
| `zlib logout` | Forget the local session |
| `zlib whoami` | Account info and remaining downloads today |
| `zlib search <query> [--limit --page --lang --ext --year-from --year-to --order]` | Search |
| `zlib info <ref> [--no-formats]` | Details, including available formats |
| `zlib formats <ref>` | Only the available formats |
| `zlib download <ref> [--format -f] [--out -o] [--name -n] [--force] [--dry-run] [--browser]` | Download |
| `zlib get <query> [--format] [--pick N] [--yes] [--out]` | Search + pick + download |
| `zlib domains [--probe]` | List API gateways and mirrors; `--probe` tests each for a usable (un-walled) page |
| `zlib config show \| set <key> <value> \| path` | Configuration |
| `zlib doctor` | Check environment, gateway and account |

Every command also accepts `--json` / `-j`, `--domain` and `--verbose`.

### JSON output

```bash
$ zlib search "sre" --limit 1 --json
{
  "query": "sre",
  "page": 1,
  "total": 87,
  "per_page": 1,
  "books": [
    {
      "id": "1234567",
      "hash": "abcdef",
      "ref": "1234567/abcdef",
      "title": "Site Reliability Engineering",
      "authors": ["Niall Richard Murphy"],
      "author": "Niall Richard Murphy",
      "year": "2016",
      "language": "english",
      "extension": "epub",
      "filesize": "3.4 MB",
      "rating": "4.6",
      "url": "https://z-library.sk/book/1234567/abcdef"
    }
  ]
}
```

```bash
$ zlib download 1234567/abcdef --json
{"path": "/Users/me/Downloads/zlibrary/Site Reliability Engineering (Niall Richard Murphy) [2016].epub",
 "bytes": 3563211, "extension": "epub", "skipped": false, "book": {...}}
```

### Exit codes

| Code | Meaning | What to do |
| --- | --- | --- |
| 0 | Success | — |
| 2 | Not found | Change the query or loosen the filters |
| 3 | Not logged in | `zlib login -e <email>` |
| 4 | Blocked by the anti-bot wall | `zlib login --browser --headed`, or `zlib download <ref> --browser` |
| 5 | Download failed | Pick another `--format` (see `zlib formats <ref>`) |
| 6 | Chromium missing | `playwright install chromium` |
| 7 | Config error | `zlib config show` |

## Configuration

Settings live in `~/.zlibrary/config.json` (override the directory with `ZLIBRARY_HOME`):

| Key | Default | Meaning |
| --- | --- | --- |
| `api_host` | auto | Gateway currently in use |
| `api_hosts` | `zlib.li,z-library.ec,article.sk,articles.sk` | Gateway candidates |
| `domain` | `z-library.sk` | Content mirror (pages and download links) |
| `formats` | `epub,pdf,mobi,…` | Format preference order |
| `download_dir` | `~/Downloads/zlibrary` | Where files land |
| `search_limit` | `20` | Results per page |
| `order` | `popular` | `popular` / `date_created` / `date_updated` |
| `timeout` | `60` | Request timeout in seconds |
| `retries` | `3` | Retries for an interrupted transfer (fresh link + resume) |
| `browser_wait` | `180` | Seconds to wait for a human to clear the check in browser mode |
| `proxy` | — | e.g. `http://127.0.0.1:7890`, `socks5://127.0.0.1:9050` |

```bash
zlib config set formats epub,pdf
zlib config set api_host zlib.li
ZLIBRARY_DOMAIN=z-lib.gs zlib search "test"     # temporary mirror override
```

Sensitive files: `~/.zlibrary/session.json` (cookies + tokens, mode 600) and
`~/.zlibrary/browser_profile/` (browser fingerprint).

## As an AI skill

`SKILL.md` in the repository root is the skill definition, so the repo doubles as
an Agent Skill. Install it straight from the registry:

```bash
npx skills add naecoo/zlibrary-cli             # current project
npx skills add naecoo/zlibrary-cli -g          # all projects, all detected agents
```

The installed copy carries the whole project (including `scripts/zlib`), so it
works even when the `zlib` command is not on PATH. Or symlink a checkout:

```bash
ln -s "$PWD" ~/.pi/agent/skills/zlibrary       # pi
ln -s "$PWD" ~/.claude/skills/zlibrary         # Claude Code
```

Then just ask:

```text
Find "Deep Work" and download the epub
Search "database internals" and grab the highest rated one
```

The agent calls `zlib search --json`, reads `ref`, then `zlib download <ref> --json`.
If the package is not on PATH, the bundled `scripts/zlib` launcher runs it through `uv run`.

## FAQ

**Login fails / wrong password?** Use the interactive form `zlib login -e you@example.com` (input is hidden) when the password contains shell-special characters, and confirm the account works on the website.

**What if a gateway is down?** The CLI rotates to the next one and saves the responder to the config, so the next run skips the dead host. Gateways such as zlib.li do go unreachable as a whole — rotation is the normal path, no manual edit needed.

**`Access denied` on search?** The token went stale: `zlib login --refresh` re-validates it, otherwise log in again.

**Download blocked (exit 4)?** The mirror hosting the link wants a human check. Run `zlib download <ref> --browser`, solve the check once in the window; it is reused for the rest of the session.

**Mirror unreachable?** `zlib domains --probe` tests each mirror (`usable` / `walled`); a successful login also points `domain` at a usable one automatically. `zlib domains` shows the gateways and mirrors; set one with `zlib config set domain <host>` or `zlib config set api_host <host>`. Behind a proxy: `zlib config set proxy http://127.0.0.1:7890`.

**No account?** `zlib register -e your@email` — the site uses two-step e-mail verification (`/papi/…/send-code`, then `/rpc.php`). Reserved or disposable domains such as `@example.com` are rejected; if the code never arrives, use `--browser` and register in the web form.

**Can I use it without logging in?** `zlib info` and `zlib formats` yes (public metadata); `search` and `download` need a session.

**Several files share one format?** `/formats` returns every upload of the book (e.g. four EPUBs and four PDFs of different sizes). The first in the site's order wins; check sizes with `zlib formats <ref>` first.

**A download died halfway?** It retries on its own: each attempt asks for a fresh one-shot link and resumes the bytes already on disk with a `Range` request (restarting from zero if the server ignores it). Three attempts by default — use `--retries 5` for more. A failed attempt leaves the `.part` file in place.

**Out of quota?** `zlib whoami` shows what is left; a free account gets roughly 10 downloads a day.

**Search finds nothing although the book exists?** Drop `--lang` / `--ext`, try `--order newest`; if the JSON API misbehaves the CLI falls back to parsing the HTML page.

**Can I test offline?** `uv run pytest` — 56 tests, no network, no account needed.

## Security

Credentials live only in `~/.zlibrary/` (mode 600/700), passwords are never stored, and there is no telemetry. Report vulnerabilities privately — see [SECURITY.md](SECURITY.md).

## Disclaimer

This project is for technical study and for managing content you are entitled to
access. Obey local law and copyright rules, and support legitimate reading. The
authors accept no responsibility for how it is used.

## License

MIT
