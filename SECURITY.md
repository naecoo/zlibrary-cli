# Security policy

## Supported versions

Only the latest release gets fixes. For `0.2.x` that means the `main` branch and
the newest tag.

## Reporting a vulnerability

Use GitHub's private advisory form:
**https://github.com/naecoo/zlibrary-cli/security/advisories/new**

Please do not open a public issue for anything that could be exploited before a
fix ships. A short reproducer and the affected version are enough; expect a first
reply within a few days. This is a hobby project — no bounty, but credit in the
release notes if you want it.

## What is in scope

- **Credential leakage** — anything that writes `remix_userid` / `remix_userkey`,
  the account password, or cookies somewhere unexpected (logs, `--json` output,
  temp files, the repository).
- **Path traversal / overwrite** — book titles reach the filesystem as file names.
  `sanitize()` strips separators and control characters; a title that still escapes
  the destination directory is a bug.
- **Command or argument injection** — the CLI never shells out with remote data,
  but the browser fallback passes URLs to Playwright; a URL that can steer it
  somewhere hostile is in scope.
- **SSRF via download links** — `downloadLink` comes from the remote API; the
  transport follows it with the user's cookies.
- **Secret scanning gaps** — the `.gitleaks.toml` allowlist is deliberately
  narrow; a rule that lets a real credential through is worth reporting.

## What is out of scope

- The Z-Library service itself, its anti-bot wall, or your account standing.
- Copyright questions about the files you download — see the disclaimer in the
  README.
- Anything that requires an already-compromised machine (the session file is
  `0600` in your home directory by design).

## How credentials are handled

| Item | Where it lives | Notes |
| --- | --- | --- |
| Password | nowhere | used once for the login request, never written |
| `remix_userid` / `remix_userkey` | `~/.zlibrary/session.json` | mode `600` |
| Cookies + browser profile | `~/.zlibrary/session.json`, `~/.zlibrary/browser_profile/` | mode `600` / `700` |
| Anything at all | telemetry | none; the CLI has no analytics |

`.gitignore` blocks `session.json`, `.zlibrary/`, `storage_state.json`,
`cookies*.json` and `.env`, and CI runs `gitleaks` over the entire history.
