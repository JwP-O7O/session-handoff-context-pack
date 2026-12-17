---
name: session-handoff-context-pack
description: "Pack a compact, secret-safe HANDOFF.md snapshot of your git branch, recent commits, diff summary, TODO/FIXME markers, optional opt-in test output, and open .agents/workboard/ tasks — then print a ready-to-paste resume prompt and verify handoff freshness before switching AI coding sessions. Zero dependencies; pure Python 3.10+ stdlib."
license: MIT
version: "1.0.0"
compatibility: "Requires Python 3.10+ and git (standard library only; zero external dependencies, zero network calls). Works with Claude Code, Cursor, Codex CLI, Gemini CLI, Antigravity, and any Agent Skills (SKILL.md) environment."
metadata:
  author: "JwP (O7O)"
  tags: "handoff,context,session-resume,git,workflow,prompt,productivity,secret-redaction"
---

# Session Handoff Context Pack

A zero-dependency Python 3.10+ daily-utility CLI (`scripts/session_handoff.py`) that captures your active workspace state into a compact, secret-safe `HANDOFF.md` and generates a clean, ready-to-paste resume prompt whenever you hit a context window limit, switch tools, or pick up work tomorrow.

## When to Use

Activate this skill when:
- Ending or resetting a long Claude Code, Cursor, Codex CLI, Gemini CLI, or Antigravity session and you want the next session to resume without re-explaining the repo.
- Switching branches, handing off a worktree to another engineer or agent, or pausing mid-feature with uncommitted changes and open TODOs.
- Checking whether an existing `HANDOFF.md` is still fresh or has drifted behind new commits or working-tree edits.

## CLI Quickstart

Resolve `<CLI>` to `<SKILL_DIR>/scripts/session_handoff.py`. Every subcommand supports `--json` for programmatic agent integration.

### 1. Pack Current Workspace State into `HANDOFF.md`
```bash
CLI="<SKILL_DIR>/scripts/session_handoff.py"

# Generate HANDOFF.md in the current repo (atomic write)
python3 "$CLI" pack

# Include a session goal, explicit next steps, and custom commit count
python3 "$CLI" pack --commits 8 --goal "Finish OAuth token refresh middleware" \
  --next-step "Fix expired-token retry branch in auth.py" \
  --next-step "Re-run unit tests and open PR"

# Opt-in test verification (requires BOTH --test-cmd and --allow-test-cmd)
python3 "$CLI" pack --test-cmd "python3 -m unittest discover -v" --allow-test-cmd --test-timeout 45
```

**What `pack` captures in one command:**
- Git branch, `HEAD` SHA, and last `N` commits (default `5`).
- Staged and unstaged diff summary (`M`/`A`/`D`/`R` status + `+/-` counts), untracked files, and a compact redacted diff excerpt.
- `TODO` / `FIXME` / `HACK` / `XXX` scan across changed non-sensitive files.
- Optional test run output (tail lines + exit code + duration) **only** when both `--test-cmd` and explicit opt-in `--allow-test-cmd` are provided.
- Open tasks parsed gracefully from `.agents/workboard/` (JSON or Markdown) if present.
- Editable `Next Steps` checklist and a ready-to-paste `Resume Prompt` block.

### 2. Print a Ready-to-Paste Resume Prompt
```bash
# Print the resume prompt from an existing HANDOFF.md
python3 "$CLI" resume-prompt

# Regenerate HANDOFF.md first, then print the fresh resume prompt
python3 "$CLI" resume-prompt --fresh

# Machine-readable JSON output
python3 "$CLI" resume-prompt --json
```

### 3. Verify `HANDOFF.md` Freshness
```bash
# Exits 0 if fresh, 1 if missing, invalid, HEAD moved, branch changed, or working tree drifted
python3 "$CLI" check

# Enforce an optional maximum age in hours
python3 "$CLI" check --max-age-hours 12 --json
```

## Recommended Daily Workflow

1. **Before closing or compacting a session:** Run `pack` (optionally with `--goal` and `--next-step`) to atomically write `HANDOFF.md`.
2. **When starting a fresh session:** Run `check` to confirm `HANDOFF.md` still matches `HEAD` and your working tree, then run `resume-prompt` (or `resume-prompt --fresh`) and paste the output as your opening prompt.
3. **Full schema & rules:** Consult [handoff-format.md](references/handoff-format.md) for metadata fields, drift reason codes, workboard formats, and redaction rules.

## Safety & Security Guarantees

- **Zero external dependencies & zero network calls:** Pure Python 3.10+ stdlib only; no HTTP/socket/URL imports.
- **Sensitive files are never read:** `.env`, `.env.*`, `*.pem`, `*.key`, `secrets.*`, `id_rsa*`, `credentials.json`, `.ssh/`, `.aws/`, and similar secret files are explicitly skipped across file scans, diff excerpts, untracked inspections, and TODO scans.
- **Automatic secret token redaction:** High-confidence secret patterns (`sk-...`, `ghp_...`, `gho_...`, `ghs_...`, `github_pat_...`, `AKIA...`, `AIza...`, `xox[baprs]-...`, `Bearer ...`, private key blocks) are replaced with `[REDACTED]` across diffs, commit messages, TODO snippets, test output, and resume prompts.
- **Strict opt-in test execution:** Passing `--test-cmd` without `--allow-test-cmd` is refused cleanly (exit code `2`). Approved commands run with `shell=False` and `--test-timeout`.
- **Atomic writes:** `HANDOFF.md` is written via a temporary file in the target directory + `os.fsync` + `os.replace`.

## Scaling Up

This skill covers fast, single-session handoffs. If you later need full 24/7 multi-agent orchestration with persistent DAG task queues, parallel swarm boards, and gated verification audits, see [Autonomous Agent Stack](https://agensi.io/skills/autonomous-agent-stack-full-lifecycle-orchestrator).
