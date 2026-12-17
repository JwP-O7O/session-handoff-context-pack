# `HANDOFF.md` Format & Safety Reference

This document specifies the schema, section semantics, freshness verification rules, workboard parsing behavior, and secret-protection guarantees implemented by `scripts/session_handoff.py`.

## 1. Embedded Metadata Block

Every generated `HANDOFF.md` embeds a machine-readable JSON block inside an HTML comment immediately below the document title:

```markdown
<!-- session-handoff-meta
{
  "branch": "feat/auth-refresh",
  "dirty": true,
  "generated_at": "2026-12-15T20:50:00Z",
  "handoff_rel": "HANDOFF.md",
  "head_sha": "a1b2c3d4e5f6...",
  "head_short": "a1b2c3d",
  "is_git_repo": true,
  "redactions_applied": 1,
  "repo_name": "my-service",
  "schema_version": "1.0",
  "sensitive_files_skipped": 2,
  "staged_count": 1,
  "test_executed": true,
  "test_exit_code": 0,
  "test_timed_out": false,
  "todo_count": 2,
  "tool_version": "1.0.0",
  "unstaged_count": 1,
  "untracked_count": 1,
  "workboard_open_count": 2,
  "working_tree_fingerprint": "9f8e7d6c5b4a3210"
}
-->
```

Do not manually edit the `session-handoff-meta` JSON block; re-run `pack` to refresh it deterministically.

## 2. Section Semantics

| Section | Purpose |
| --- | --- |
| `## Snapshot` | Compact key/value table: UTC timestamp, workspace name, branch, HEAD SHA, working-tree summary, fingerprint, safety counts, and optional `--goal`. |
| `## Recent Commits` | Last `N` commits (default `5`) formatted as `<short_sha> (<date>, <author>) — <subject>` with secrets redacted. |
| `## Working Tree & Diff Summary` | Staged and unstaged file lists with status flags (`M`, `A`, `D`, `R`) and `+/-` line counts, non-sensitive untracked file list, and a bounded redacted diff excerpt (`--max-diff-lines`, default `30`). |
| `## TODO / FIXME in Changed Files` | Line-numbered `TODO`, `FIXME`, `HACK`, and `XXX` matches scanned exclusively from changed non-sensitive text files. |
| `## Verification & Test Status` | Exit code, runtime, timeout status, and redacted tail lines from `--test-cmd` when explicitly approved via `--allow-test-cmd`. |
| `## Open Workboard Tasks` | Open tasks discovered in `.agents/workboard/` (supports JSON task lists/maps and Markdown checklists/Kanban headings). |
| `## Next Steps` | Actionable checklist (`- [ ] ...`) populated via `--next-step` or rendered as a 3-item editable template. |
| `## Resume Prompt` | Fenced `text` block ready to paste directly into a new Claude Code, Cursor, Codex CLI, Gemini CLI, or Antigravity session. |

## 3. Freshness Verification (`check`)

Running `session_handoff.py check` compares the metadata recorded in `HANDOFF.md` against live workspace state:

- **Exit code `0` (`FRESH`)**: `HANDOFF.md` exists, contains valid metadata, matches current `branch`, `HEAD` SHA, and `working_tree_fingerprint`, and satisfies optional `--max-age-hours`.
- **Exit code `1` (`STALE` / invalid)**: One or more diagnostic reason codes are returned:
  - `MISSING_FILE`: Target `HANDOFF.md` does not exist.
  - `READ_ERROR`: File cannot be read.
  - `INVALID_METADATA`: Missing or corrupted `session-handoff-meta` JSON block.
  - `BRANCH_CHANGED`: Checked-out branch differs from recorded `branch`.
  - `HEAD_CHANGED`: Current `git rev-parse HEAD` differs from recorded `head_sha`.
  - `WORKING_TREE_DRIFT`: Staged, unstaged, untracked, or dirty file stats changed since snapshot.
  - `REPO_MODE_CHANGED`: Workspace transitioned between git and non-git mode.
  - `AGE_EXCEEDED`: Snapshot age exceeds `--max-age-hours`.

### Self-Exclusion Rule

When computing `working_tree_fingerprint`, the path of `HANDOFF.md` itself is excluded from `git status --porcelain` and `git diff --numstat`. Writing `HANDOFF.md` inside a git repository therefore never invalidates its own freshness check.

## 4. Workboard Parsing (`.agents/workboard/`)

If `.agents/workboard/` exists in the workspace root, the CLI inspects non-sensitive `.json` and `.md`/`.markdown` files:

- **JSON files**: Accepts a top-level list of task objects, `{"tasks": [...]}`, `{"tasks": {"T1": {...}}}`, or `{"items": [...]}`. Tasks whose `status`/`state` is in `{done, completed, closed, cancelled, canceled, archived, skipped}` are excluded.
- **Markdown files**: Extracts unchecked checklist items (`- [ ] ...`) and bold task bullets (`- **T-101**: ...`) under open/ready/in-progress/blocked headings, skipping items under `Done` / `Completed` / `Archive` headings.

## 5. Sensitive-File Skip & Secret-Redaction Rules

### Files Never Read
Files matching any of the following patterns are skipped across file scanning, diff excerpts, untracked content inspection, TODO/FIXME scans, and workboard scans:

- Environment files: `.env`, `.env.*`, `*.env`
- Private keys & certificates: `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `*.keystore`, `*.ppk`, `id_rsa*`, `id_ed25519*`, `id_ecdsa*`, `id_dsa*`
- Credential & secret files: `secrets.*`, `secret.*`, `*_secret.*`, `*_secrets.*`, `*-secret.*`, `*-secrets.*`, `credentials.{json,yaml,yml,toml}`, `service-account*.json`, `service_account*.json`, `.npmrc`, `.pypirc`, `.netrc`, `.htpasswd`, `token.json`, `auth.json`
- Sensitive directories: `.ssh/`, `.gnupg/`, `.aws/`

### Token Redaction Patterns
All commit subjects, diff excerpts, TODO snippets, test output, workboard task titles, and resume prompts pass through regex redaction replacing high-confidence secret patterns with `[REDACTED]`:

- PEM private key blocks (BEGIN/END PRIVATE KEY headers and bodies)
- GitHub tokens (`ghp_...`, `gho_...`, `ghs_...`, `ghu_...`, `ghr_...`, `github_pat_...`)
- Provider API keys (`sk-...`, `sk-proj-...`, `sk-ant-...`, `sk-live-...`, `sk-test-...`)
- AWS access key IDs (`AKIA...`, `ASIA...`)
- Google API keys (`AIza...`)
- Slack tokens (`xox[baprs]-...`)
- Authorization headers (`Bearer <token>` -> `Bearer [REDACTED]`)
- Explicit secret assignments (`api_key=...`, `secret_key=...`, `access_token=...`, `auth_token=...`, `private_key=...`, `client_secret=...`)

## 6. Execution & File Safety Guarantees

- **Zero external dependencies**: Pure Python 3.10+ standard library only.
- **Zero network calls**: No HTTP, socket, or URL libraries are imported or invoked.
- **Restricted subprocess execution**: Only `git` is executed by default (`shell=False`). Optional `--test-cmd` is refused (exit code `2`) unless `--allow-test-cmd` is explicitly supplied, and always runs with `shell=False` (`shlex.split`) plus a configurable `--test-timeout`.
- **Atomic writes**: `HANDOFF.md` is written to a temporary file in the destination directory, flushed via `os.fsync`, and swapped into place via `os.replace`.
