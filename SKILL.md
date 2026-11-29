---
name: zlibrary
description: Search and download books (EPUB/PDF/MOBI) from Z-Library by title, author or ISBN, and return a local file path. Use whenever the user asks to find, look up, borrow, fetch, or download a book or ebook — e.g. "download 《xxx》", "find this book on z-library", "get me the PDF of <title>", "搜一下这本书", "帮我下载这本书", "找找有没有 epub". Also use for listing a book's available formats or checking remaining Z-Library download quota.
---

# zlibrary

A CLI (`zlib`) that searches Z-Library and downloads the file. Everything returns
JSON with `--json`, so you can chain commands without parsing tables.

## Setup

Prefer the installed `zlib`. If it is missing (shell says `command not found`),
use the launcher that ships next to this file — it runs the same CLI through
`uv`, using the copy of the project installed with this skill:

```bash
"<this skill dir>/scripts/zlib" version
```

The first call may download Python wheels; that is expected. If it complains
about a missing browser, install it once with
`python -m playwright install chromium` (only needed when a mirror asks for a
human check).

## Preflight (do once per session)

```bash
zlib doctor --json          # checks package, session, gateway, quota
zlib whoami --json          # if doctor says "session missing" → ask the user to log in
```

If there is no session, ask the user for their Z-Library credentials and run:

```bash
zlib login -e "<email>" -p "<password>"          # non-interactive, no browser
```

Never invent credentials. If the user prefers not to hand over a password, tell
them to run `zlib login` themselves in their terminal (it prompts).

**If the user has no account**, do not create one on your own initiative: a real
e-mail address and the code mailed to it are required. Hand them the command and
ask them to run it (or to paste the code):

```bash
zlib register -e "<their email>"     # mails a code, then creates + logs in
zlib register --browser --headed     # same thing in a web form
```

## Core loop

**1. Search**

```bash
zlib search "designing data-intensive applications" --lang en --ext epub --limit 5 --json
```

Response:

```json
{"query":"...","page":1,"total":12,"per_page":5,
 "books":[{"id":"1234567","hash":"abcdef","ref":"1234567/abcdef",
           "title":"…","authors":["…"],"author":"…","year":"2017",
           "language":"english","extension":"epub","filesize":"3.4 MB",
           "rating":"4.5","url":"https://z-library.sk/book/1234567/abcdef"}]}
```

Pick the result that matches the user's intent (title + author). Prefer higher
`rating`, and prefer an entry whose `extension` matches what the user asked for.
If the user asked for Chinese content, pass `--lang zh`; for English, `--lang en`.

**2. Inspect when unsure**

```bash
zlib info "<ref>" --json        # description + formats[]
zlib formats "<ref>" --json     # available extensions; several entries per
                                # extension = alternative uploads, sizes differ
```

**3. Download**

```bash
zlib download "<ref>" --format epub --json
```

`<ref>` accepts any of: the `ref` field (`id/hash`), a bare numeric id, a
`/book/<id>/<hash>/<slug>` URL, or a short-token URL (`/book/<token>/<slug>.html`).

`search` and `download` need a session; `info` and `formats` work without one
(book metadata is public) — handy for "what formats does this book have?" even
before the user logs in.

Response:

```json
{"path":"/Users/me/Downloads/zlibrary/Title (Author) [2017].epub",
 "bytes":3563211,"extension":"epub","skipped":false,"book":{...}}
```

Report the `path` to the user.

## One-shot when the query is unambiguous

```bash
zlib get "认知觉醒" --format epub --yes --json
```

`get` searches, scores the candidates, and downloads the best one. Use `--pick N`
to take the Nth search hit when the user has already chosen.

## Rules

- **Act, don't ask twice.** With a clear title/author, search and download in one
  flow. Only ask when the search is genuinely ambiguous or returns nothing.
- **Never retry a blocked wall silently.** Exit code 4 means the site asked for a
  human check. Tell the user to run `zlib login --browser --headed` (or
  `zlib download <ref> --browser`) and let them solve the check once.
- **Exit codes:** 0 ok · 2 not found · 3 not logged in · 4 blocked · 5 download
  failed · 6 Chromium missing · 7 config error. Branch on the code, not the text.
- **Formats:** honour an explicit request (`--format pdf`). Otherwise the default
  order is epub → pdf → mobi → azw3 → fb2. If the requested format is missing the
  command fails with exit code 5 and lists what *is* available — then retry with
  an available format (or `zlib formats <ref>` first).
- **Quota:** the free tier allows ~10 downloads/day. `zlib whoami --json` shows
  `downloads_today` / `downloads_limit`. Don't loop over dozens of downloads.
- **Output hygiene:** always use `--json` when you need to parse. Human chatter
  goes to stderr, so stdout stays valid JSON.
- **Respect the law.** Download only what the user is entitled to access; do not
  build bulk-scraping loops, and mention this if asked to mirror the catalogue.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| exit 3 `Not logged in` | `zlib login -e <email>` (no account → `zlib register -e <email>`) |
| exit 4 `anti-bot wall` | `zlib login --browser --headed` (human solves one check), then retry |
| exit 5 `Format 'x' is not available` | `zlib formats <ref> --json`, retry with an available one |
| `No API gateway could be reached` | `zlib domains --json`, then `zlib config set api_host <host>` |
| wrong/no results | drop `--lang`/`--ext`, try `--order newest`, or search by ISBN |
| exit 6 | `python -m playwright install chromium` |

## References

- `zlib doctor --json` → machine-readable environment report
- `zlib config show --json` → effective settings (paths, formats, gateway)
- Full documentation: `README.md` (English) / `README_ZH.md` (中文) in this skill directory
