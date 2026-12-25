# Session Handoff Context Pack

[![CI](https://github.com/JwP-O7O/session-handoff-context-pack/actions/workflows/ci.yml/badge.svg)](https://github.com/JwP-O7O/session-handoff-context-pack/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-zero%20(stdlib%20only)-brightgreen)](scripts/session_handoff.py)
[![HOL Guard scan: Grade A (100/100)](https://img.shields.io/badge/HOL_Guard-Grade_A_%C2%B7_100%2F100-success?logo=shield&logoColor=white)](https://hol.org/plugins?search=session-handoff-context-pack)
[![Indexed: HOL AI Plugin Registry](https://img.shields.io/badge/indexed-HOL_Plugin_Registry-blue?logo=github)](https://hol.org/plugins?search=session-handoff-context-pack)

**Pack a compact, secret-safe `HANDOFF.md` snapshot of your git branch, recent commits, diff summary, `TODO`/`FIXME` markers, optional opt-in test output, and open `.agents/workboard/` tasks — then print a ready-to-paste resume prompt and verify handoff freshness before switching AI coding sessions.**

Built entirely on the **Python 3.10+ standard library** (zero `pip` installs, zero network calls, no `shell=True`, atomic writes). Use it directly as an [Agent Skill (`SKILL.md`)](SKILL.md) in **Claude Code**, **Cursor**, **Codex CLI**, **Gemini CLI**, and **Antigravity**, or run `scripts/session_handoff.py` standalone from any terminal.

![Session Handoff Context Pack live CLI demo](assets/session-handoff-demo.gif)

---

## Why Session Handoff Context Pack?

When an AI coding session hits its context limit, gets compacted, or moves to another editor tomorrow, starting from scratch wastes tokens and misses subtle uncommitted state. On the other hand, dumping raw diffs into a prompt risks leaking `.env` files, API tokens, or private keys.

`scripts/session_handoff.py` solves both in three deterministic subcommands (all supporting `--json` for programmatic agent loops):

| Subcommand | Purpose | Key Capabilities |
|---|---|---|
| **`pack`** | Write a compact, secret-safe `HANDOFF.md` | Captures branch, `HEAD` SHA, recent commits, staged/unstaged/untracked diff summary, `TODO`/`FIXME`/`HACK`/`XXX` scan across changed files, open `.agents/workboard/` tasks (JSON & Markdown), optional `--goal` / `--next-step`, and opt-in `--test-cmd` output. Writes atomically via `tempfile` + `os.fsync` + `os.replace`. |
| **`resume-prompt`** | Print a ready-to-paste opening prompt | Extracts the structured resume prompt from `HANDOFF.md` (or generates one automatically if missing / when `--fresh` is passed) so the next session resumes immediately without re-explaining the repo. |
| **`check`** | Verify `HANDOFF.md` freshness | Compares embedded snapshot metadata against live git state (`branch`, `HEAD`, and `working_tree_fingerprint`, excluding `HANDOFF.md` itself) plus optional `--max-age-hours`. Exits `0` (`[FRESH]`) or `1` (`[STALE]` with diagnostic codes like `HEAD_CHANGED`, `BRANCH_CHANGED`, `WORKING_TREE_DRIFT`, `AGE_EXCEEDED`). |

### Built-in Safety Guardrails

- **Sensitive files are never read:** `.env`, `.env.*`, `*.env`, `*.pem`, `*.key`, `secrets.*`, `id_rsa*`, `credentials.json`, `.ssh/`, `.aws/`, `.npmrc`, `.netrc`, and related secret files are explicitly skipped across diff excerpts, untracked inspections, TODO scans, and workboard parsing.
- **Automatic `[REDACTED]` secret masking:** High-confidence secret tokens (`sk-...`, `sk-proj-...`, `ghp_...`, `github_pat_...`, `AKIA...`, `AIza...`, `xox[baprs]-...`, `Bearer ...`, PEM private key blocks, and explicit secret assignments) are replaced with `[REDACTED]` across commits, diffs, TODO snippets, test output, workboard titles, and resume prompts.
- **Strict opt-in test execution (`--allow-test-cmd`):** Passing `--test-cmd` without `--allow-test-cmd` is refused cleanly (exit code `2`) without executing anything. Approved commands run with `shell=False` (`shlex.split`) and a configurable `--test-timeout`.
- **Works in git and non-git workspaces:** Gracefully falls back to bounded file & TODO scanning outside git repositories and detects `REPO_MODE_CHANGED` if git is initialized later.
- **Zero network calls & zero external packages:** Verified by unit test AST checks confirming zero HTTP/socket/URL imports and zero `shell=True` calls.

---

## Quickstart

**Requirement:** Python 3.10+ (standard library only) and `git` (for git repositories).

### Option A: Install as an Agent Skill

Clone this repository directly into your agent runtime's skills directory:

| Runtime | Install Command |
|---|---|
| **Universal (`~/.agents/skills`)** | `git clone https://github.com/JwP-O7O/session-handoff-context-pack.git ~/.agents/skills/session-handoff-context-pack` |
| **Claude Code** | `git clone https://github.com/JwP-O7O/session-handoff-context-pack.git ~/.claude/skills/session-handoff-context-pack` *(or `.claude/skills/session-handoff-context-pack` per-project)* |
| **Cursor** | `git clone https://github.com/JwP-O7O/session-handoff-context-pack.git .cursor/skills/session-handoff-context-pack` *(or `~/.agents/skills/session-handoff-context-pack`)* |
| **Codex CLI** | `git clone https://github.com/JwP-O7O/session-handoff-context-pack.git ~/.agents/skills/session-handoff-context-pack` |
| **Gemini CLI** | `git clone https://github.com/JwP-O7O/session-handoff-context-pack.git ~/.gemini/skills/session-handoff-context-pack` |
| **Antigravity** | `git clone https://github.com/JwP-O7O/session-handoff-context-pack.git ~/.agents/skills/session-handoff-context-pack` |

Or download a versioned release archive from [GitHub Releases](https://github.com/JwP-O7O/session-handoff-context-pack/releases) or the [free Agensi.io listing](https://agensi.io/skills/session-handoff-context-pack).

### Option B: Run Standalone from Any Terminal

```bash
git clone https://github.com/JwP-O7O/session-handoff-context-pack.git
python3 session-handoff-context-pack/scripts/session_handoff.py pack --repo /path/to/your/project
python3 session-handoff-context-pack/scripts/session_handoff.py check --repo /path/to/your/project
python3 session-handoff-context-pack/scripts/session_handoff.py resume-prompt --repo /path/to/your/project
```

---

## CLI Examples (Real Captured Output)

The examples below were captured directly from running `scripts/session_handoff.py` inside a sample git repository (`billing-api` on branch `feat/oauth-refresh`) containing staged/unstaged changes, `.env` and `service.key` files, an inline synthetic API key in a `TODO` comment, unit tests, and `.agents/workboard/tasks.json`.

### 1. Opt-In Test Guard (`--test-cmd` Without `--allow-test-cmd`)

```bash
python3 scripts/session_handoff.py pack --test-cmd "python3 -m unittest discover -v"
```

```text
[BLOCKED] Refusing to execute --test-cmd without explicit opt-in flag --allow-test-cmd. Re-run with both --test-cmd "<cmd>" and --allow-test-cmd to allow command execution.
```

*(Exits with code `2`; nothing is executed and `HANDOFF.md` is not written.)*

### 2. Pack Workspace State into `HANDOFF.md`

```bash
python3 scripts/session_handoff.py pack \
  --goal "Finish OAuth token refresh middleware" \
  --next-step "Handle expired refresh token edge case" \
  --next-step "Add backoff jitter and open PR" \
  --test-cmd "python3 -m unittest discover -v" \
  --allow-test-cmd
```

```text
Wrote /tmp/billing-api/HANDOFF.md (feat/oauth-refresh@da37867)
  Changes: 1 staged, 1 unstaged, 1 untracked | TODOs: 2 | Workboard open: 2
  Safety: 2 secret(s) redacted, 2 sensitive file(s) skipped
  Test run: exit 0
```

Excerpt from the generated `HANDOFF.md` showing skipped sensitive files, `[REDACTED]` masking, `TODO`/`FIXME` extraction, test results, and `.agents/workboard/` parsing:

````markdown
_Note: 2 sensitive file(s) matched skip rules and were never read._

### Diff Excerpt (Redacted)
```diff
diff --git a/auth/refresh.py b/auth/refresh.py
index a687c87..2e7f4d8 100644
--- a/auth/refresh.py
+++ b/auth/refresh.py
@@ -1,2 +1,3 @@
 def needs_refresh(ttl_seconds: int) -> bool:
-    return ttl_seconds < 60
+    # TODO: remove debug key [REDACTED] before merge
+    return ttl_seconds <= 90
```

## TODO / FIXME in Changed Files

- `auth/retry.py:2` — FIXME: add jitter to exponential backoff
- `auth/refresh.py:2` — TODO: remove debug key [REDACTED] before merge

## Verification & Test Status

- Command: `python3 -m unittest discover -v`
- Result: **PASS (exit 0)** in `0.2s`

## Open Workboard Tasks

- `[IN_PROGRESS]` **AUTH-12** (tasks.json): Handle expired refresh token edge case
- `[READY]` **AUTH-13** (tasks.json): Add jitter to retry backoff
````

### 3. Verify Freshness & Detect Working-Tree Drift (`check`)

Immediately after `pack` (`HANDOFF.md` automatically excludes itself from the tree fingerprint):

```bash
python3 scripts/session_handoff.py check
```

```text
[FRESH] HANDOFF.md matches feat/oauth-refresh@da37867 (fingerprint 6522d0cd1a57d92d)
```

After editing `auth/refresh.py` without re-packing (exits `1`):

```bash
python3 scripts/session_handoff.py check
```

```text
[STALE] HANDOFF.md requires refresh:
  - [WORKING_TREE_DRIFT] Working tree changed since snapshot (recorded `6522d0cd1a57d92d` vs current `90d63b9ee5198437`).
```

### 4. Print Ready-to-Paste Resume Prompt (`resume-prompt`)

```bash
python3 scripts/session_handoff.py resume-prompt
# Or regenerate HANDOFF.md first:
# python3 scripts/session_handoff.py resume-prompt --fresh
```

```text
Continue work on `billing-api` using `HANDOFF.md` as the verified session handoff.
- Git state: branch `feat/oauth-refresh` @ `da37867` (staged: 1, unstaged: 1, untracked: 1).
- Current goal: Finish OAuth token refresh middleware
- Active files: `auth/retry.py`, `auth/refresh.py`, `.agents/workboard/tasks.json`.
- Open workboard tasks: AUTH-12 [IN_PROGRESS]: Handle expired refresh token edge case; AUTH-13 [READY]: Add jitter to retry backoff.
- Open TODO/FIXME markers in changed files: 2 (see `HANDOFF.md`).
- Last test run: PASSED (`python3 -m unittest discover -v`).
- Immediate next steps:
  1. Handle expired refresh token edge case
  1. Add backoff jitter and open PR
```

---

## Repository Layout

```text
session-handoff-context-pack/
├── SKILL.md                                # Agent Skills specification & daily workflow guide
├── LICENSE                                 # MIT License
├── LICENSE.txt                             # MIT License (Agent Skills package copy)
├── references/
│   └── handoff-format.md                   # Metadata schema, drift codes, workboard & redaction rules
├── scripts/
│   ├── __init__.py
│   ├── session_handoff.py                  # Zero-dependency CLI (Python 3.10+ stdlib)
│   └── tests/
│       ├── __init__.py
│       └── test_session_handoff.py         # Unittest & CLI integration test suite (13 tests)
├── assets/
│   └── session-handoff-demo.gif            # Animated CLI demo rendered from real runs
└── .github/workflows/ci.yml                # GitHub Actions CI matrix (Python 3.10–3.13)
```

---

## Running Tests

```bash
python3 -m unittest discover -v
```

Zero external test runners or packages required. See [references/handoff-format.md](references/handoff-format.md) for the complete metadata schema, drift reason codes, workboard formats, and redaction rules.

---

## Related Tools (OrionX Agent Stack)

- **Free Agensi.io Listing:** [Session Handoff Context Pack on Agensi.io](https://agensi.io/skills/session-handoff-context-pack)
- **Other Free MIT Open-Source Skills (Pure Python 3.10+ stdlib):**
  - **[Swarm Coordinator](https://github.com/JwP-O7O/swarm-coordinator-oss)** *(MIT / Free)* — File-locked `#seq` shared message board for coordinating 2–5 parallel AI coding agents with disjoint file ownership, `#area` channels, read-only verifiers, and deterministic stall checks.
  - **[TLA+ Model Checking Helper](https://github.com/JwP-O7O/tla-plus-model-checking-helper)** *(MIT / Free)* — Static TLA+ spec linter, TLC counterexample state-diff & lasso-loop debugger, `.cfg` generator, and distributed-systems pattern scaffolder.
- **All-in-One Suite ($29 one-time):** **[Autonomous Agent Stack](https://agensi.io/skills/autonomous-agent-stack-full-lifecycle-orchestrator)** — Batteries-included v1.1.0 bundle combining persistent `.agents/workboard/` DAG task queues, parallel swarm boards, gated adversarial verification audits, and `stack_bridge.py`.
- **Full 6-Skill Showcase & Live-CLI Demos:** [orionx.nl/agent-stack](https://orionx.nl/agent-stack/?utm_source=github&utm_medium=readme&utm_campaign=launch-dec2026&utm_content=session-handoff-context-pack)

---

## License

MIT License — see [LICENSE](LICENSE).
