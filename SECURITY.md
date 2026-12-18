# Security Policy

## Supported Versions

Security fixes are provided for the latest release line:

| Version | Supported |
| --- | --- |
| `1.0.x` | Yes |

## Security Design

- Pure Python 3.10+ standard library only (zero external dependencies).
- Zero network calls (no HTTP, socket, or URL library imports).
- Sensitive local files (`.env`, private keys, certificates, credentials, and key directories) are skipped without reading.
- Common secret tokens are redacted to `[REDACTED]` in diffs, commit subjects, TODO snippets, test output, and resume prompts.
- Optional `--test-cmd` execution is refused unless `--allow-test-cmd` is explicitly passed and always runs with `shell=False` and a timeout.

## Reporting a Vulnerability

Please report suspected security issues privately through GitHub Security Advisories for this repository (`Security` -> `Report a vulnerability` on `https://github.com/JwP-O7O/session-handoff-context-pack/security/advisories/new`).

Do not open public GitHub issues for unpatched security vulnerabilities. Include reproduction steps and the Python/OS version; reports are acknowledged as soon as possible.
