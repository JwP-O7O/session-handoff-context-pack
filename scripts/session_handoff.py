#!/usr/bin/env python3
"""Session Handoff Context Pack CLI.

Generates compact, secret-safe HANDOFF.md snapshots, extracts ready-to-paste
resume prompts for fresh AI coding sessions, and verifies handoff freshness
against current git HEAD and working-tree state.

Pure Python 3.10+ standard library only. Zero external dependencies.
Zero network calls.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

SCHEMA_VERSION = "1.0"
TOOL_VERSION = "1.0.0"

META_START = "<!-- session-handoff-meta"
META_END = "-->"

# Explicit sensitive file name / path patterns that MUST NEVER be read.
SENSITIVE_BASENAME_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.env",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.ppk",
    "secrets.*",
    "secret.*",
    "*_secret.*",
    "*_secrets.*",
    "*-secret.*",
    "*-secrets.*",
    "id_rsa",
    "id_rsa.*",
    "id_ed25519",
    "id_ed25519.*",
    "id_ecdsa",
    "id_ecdsa.*",
    "id_dsa",
    "id_dsa.*",
    "credentials.json",
    "credentials.yaml",
    "credentials.yml",
    "credentials.toml",
    "service-account*.json",
    "service_account*.json",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".htpasswd",
    "token.json",
    "auth.json",
)

SENSITIVE_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".ssh",
        ".gnupg",
        ".aws",
        "__pycache__",
        "node_modules",
        ".venv",
        "venv",
    }
)

# High-confidence secret token redaction patterns.
SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Multi-line private key blocks
    (
        re.compile(
            r"-{5}BEGIN [A-Z0-9 ]*PRIVATE KEY-{5}[\s\S]*?-{5}END [A-Z0-9 ]*PRIVATE KEY-{5}"
        ),
        "[REDACTED]",
    ),
    # Single-line / truncated private key headers
    (
        re.compile(r"-{5}BEGIN [A-Z0-9 ]*PRIVATE KEY-{5}"),
        "[REDACTED]",
    ),
    # GitHub personal / OAuth / server / fine-grained tokens
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{10,}\b"), "[REDACTED]"),
    # OpenAI / Anthropic / Stripe-style sk- keys
    (re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{12,}\b"), "[REDACTED]"),
    # AWS access key IDs
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED]"),
    # Google API keys
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "[REDACTED]"),
    # Slack tokens
    (re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"), "[REDACTED]"),
    # Authorization Bearer tokens
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{12,}=*"), "Bearer [REDACTED]"),
    # Explicit key=value credential assignments for obvious secret names
    (
        re.compile(
            r"(?i)(\b(?:api_key|apikey|secret_key|access_token|auth_token|private_key|client_secret)\b\s*[:=]\s*['\"]?)([A-Za-z0-9._~/+=-]{12,})(['\"]?)"
        ),
        r"\1[REDACTED]\3",
    ),
)

TODO_PATTERN = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b(?:\s*\([^)]*\))?\s*:?\s*(.*)")

MAX_SCAN_FILE_BYTES = 512 * 1024


class RedactionTracker:
    """Applies deterministic secret redaction and counts total replacements."""

    def __init__(self) -> None:
        self.count = 0

    def redact(self, text: str) -> str:
        if not text:
            return text
        out = text
        for pattern, replacement in SECRET_PATTERNS:
            out, n = pattern.subn(replacement, out)
            self.count += n
        return out


def is_sensitive_path(rel_path: str | Path) -> bool:
    """Return True if a path matches any sensitive file or directory pattern."""
    norm = str(rel_path).replace("\\", "/").strip()
    if not norm:
        return False
    parts = [p for p in norm.split("/") if p and p != "."]
    if not parts:
        return False
    # Directory checks (skip .ssh, .aws, .gnupg, etc. except .agents/workboard)
    for part in parts[:-1]:
        if part.lower() in {".ssh", ".gnupg", ".aws"}:
            return True
    basename = parts[-1]
    lower_base = basename.lower()
    for pat in SENSITIVE_BASENAME_PATTERNS:
        if fnmatch.fnmatch(lower_base, pat.lower()):
            return True
    return False


def is_probably_binary(data: bytes) -> bool:
    """Heuristic check for binary files (NUL byte in initial chunk)."""
    return b"\x00" in data[:8192]


def atomic_write_text(path: Path, content: str) -> None:
    """Write text atomically to path using a temp file in the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def run_git(repo: Path, args: Sequence[str], timeout: int = 15) -> subprocess.CompletedProcess[str]:
    """Run a git command with shell=False and UTF-8 output decoding."""
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        shell=False,
    )


def detect_git_root(repo: Path) -> Path | None:
    """Return resolved git top-level directory if inside a git repo, else None."""
    try:
        res = run_git(repo, ["rev-parse", "--show-toplevel"])
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    top = res.stdout.strip()
    return Path(top).resolve() if top else None


def normalize_rel_path(path: Path, root: Path) -> str | None:
    """Return POSIX path of `path` relative to `root`, or None if outside `root`."""
    try:
        rel = path.resolve().relative_to(root.resolve())
        return rel.as_posix()
    except ValueError:
        return None


@dataclass
class FileChange:
    path: str
    status: str
    added: str = "0"
    deleted: str = "0"
    sensitive: bool = False


@dataclass
class CommitInfo:
    sha: str
    short_sha: str
    date: str
    author: str
    subject: str


@dataclass
class TodoHit:
    path: str
    line: int
    tag: str
    text: str


@dataclass
class TestRunResult:
    command: str
    executed: bool
    exit_code: int | None = None
    timed_out: bool = False
    duration_sec: float = 0.0
    tail_lines: list[str] = field(default_factory=list)
    note: str = ""


@dataclass
class WorkboardTask:
    source: str
    task_id: str
    status: str
    title: str


def _parse_numstat(output: str) -> dict[str, tuple[str, str]]:
    stats: dict[str, tuple[str, str]] = {}
    for line in output.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) >= 3:
            added, deleted = parts[0], parts[1]
            # Handle renames like "a => b" or plain path
            fpath = parts[-1]
            stats[fpath] = (added, deleted)
    return stats


def _parse_name_status(output: str) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) >= 2:
            status = parts[0].strip()
            fpath = parts[-1].strip()
            items.append((status, fpath))
    return items


def collect_git_state(
    git_root: Path,
    exclude_rel: str | None,
    num_commits: int,
    max_diff_lines: int,
    redactor: RedactionTracker,
) -> dict[str, Any]:
    """Collect git branch, HEAD, commits, staged/unstaged/untracked state, and fingerprint."""
    branch_res = run_git(git_root, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch_res.stdout.strip() if branch_res.returncode == 0 else "(unborn)"

    head_res = run_git(git_root, ["rev-parse", "HEAD"])
    if head_res.returncode == 0:
        head_sha = head_res.stdout.strip()
        head_short = head_sha[:7]
    else:
        head_sha = "(none)"
        head_short = "(none)"

    # Recent commits
    commits: list[CommitInfo] = []
    if head_sha != "(none)" and num_commits > 0:
        log_res = run_git(
            git_root,
            [
                "log",
                f"-n{num_commits}",
                "--date=short",
                "--pretty=format:%H%x1f%h%x1f%ad%x1f%an%x1f%s",
            ],
        )
        if log_res.returncode == 0:
            for line in log_res.stdout.splitlines():
                parts = line.split("\x1f")
                if len(parts) == 5:
                    commits.append(
                        CommitInfo(
                            sha=parts[0],
                            short_sha=parts[1],
                            date=parts[2],
                            author=redactor.redact(parts[3]),
                            subject=redactor.redact(parts[4]),
                        )
                    )

    # Staged changes
    staged_ns = _parse_name_status(
        run_git(git_root, ["diff", "--cached", "--name-status"]).stdout
    )
    staged_num = _parse_numstat(
        run_git(git_root, ["diff", "--cached", "--numstat"]).stdout
    )
    staged: list[FileChange] = []
    sensitive_skipped: set[str] = set()
    for status, fpath in staged_ns:
        if exclude_rel and fpath == exclude_rel:
            continue
        sens = is_sensitive_path(fpath)
        if sens:
            sensitive_skipped.add(fpath)
        add_c, del_c = staged_num.get(fpath, ("0", "0"))
        staged.append(FileChange(path=fpath, status=status, added=add_c, deleted=del_c, sensitive=sens))

    # Unstaged changes
    unstaged_ns = _parse_name_status(
        run_git(git_root, ["diff", "--name-status"]).stdout
    )
    unstaged_num = _parse_numstat(
        run_git(git_root, ["diff", "--numstat"]).stdout
    )
    unstaged: list[FileChange] = []
    for status, fpath in unstaged_ns:
        if exclude_rel and fpath == exclude_rel:
            continue
        sens = is_sensitive_path(fpath)
        if sens:
            sensitive_skipped.add(fpath)
        add_c, del_c = unstaged_num.get(fpath, ("0", "0"))
        unstaged.append(FileChange(path=fpath, status=status, added=add_c, deleted=del_c, sensitive=sens))

    # Untracked files
    untracked_res = run_git(git_root, ["ls-files", "--others", "--exclude-standard"])
    untracked: list[str] = []
    if untracked_res.returncode == 0:
        for line in untracked_res.stdout.splitlines():
            fpath = line.strip()
            if not fpath:
                continue
            if exclude_rel and fpath == exclude_rel:
                continue
            if is_sensitive_path(fpath):
                sensitive_skipped.add(fpath)
                continue
            untracked.append(fpath)

    # Compact redacted diff excerpt (never touches sensitive files)
    diff_excerpt: list[str] = []
    if max_diff_lines > 0:
        safe_staged_paths = [c.path for c in staged if not c.sensitive]
        safe_unstaged_paths = [c.path for c in unstaged if not c.sensitive]
        raw_diff_chunks: list[str] = []
        if safe_staged_paths:
            d1 = run_git(git_root, ["diff", "--cached", "--unified=1", "--", *safe_staged_paths])
            if d1.returncode == 0 and d1.stdout.strip():
                raw_diff_chunks.append(d1.stdout)
        if safe_unstaged_paths:
            d2 = run_git(git_root, ["diff", "--unified=1", "--", *safe_unstaged_paths])
            if d2.returncode == 0 and d2.stdout.strip():
                raw_diff_chunks.append(d2.stdout)
        combined = "\n".join(raw_diff_chunks)
        if combined:
            redacted_diff = redactor.redact(combined)
            lines = [ln for ln in redacted_diff.splitlines() if ln.strip() or ln == ""]
            if len(lines) > max_diff_lines:
                diff_excerpt = lines[:max_diff_lines] + [
                    f"... ({len(lines) - max_diff_lines} more diff lines truncated)"
                ]
            else:
                diff_excerpt = lines

    # Deterministic working-tree fingerprint (excludes HANDOFF.md itself)
    fingerprint = compute_working_tree_fingerprint(git_root, exclude_rel)
    dirty = bool(staged or unstaged or untracked)

    return {
        "branch": branch,
        "head_sha": head_sha,
        "head_short": head_short,
        "commits": commits,
        "staged": staged,
        "unstaged": unstaged,
        "untracked": untracked,
        "diff_excerpt": diff_excerpt,
        "working_tree_fingerprint": fingerprint,
        "dirty": dirty,
        "sensitive_skipped": sorted(sensitive_skipped),
    }


def compute_working_tree_fingerprint(git_root: Path, exclude_rel: str | None) -> str:
    """Compute a deterministic SHA-256 fingerprint of git working tree state.

    Excludes `exclude_rel` (typically HANDOFF.md) so writing the handoff file
    never invalidates its own freshness check. Never reads sensitive file contents.
    """
    hasher = hashlib.sha256()

    status_res = run_git(git_root, ["status", "--porcelain=v1", "--untracked-files=all"])
    status_lines: list[str] = []
    if status_res.returncode == 0:
        for line in status_res.stdout.splitlines():
            if len(line) < 4:
                continue
            path_part = line[3:].strip()
            # Handle rename format "old -> new"
            target_path = path_part.split(" -> ")[-1].strip().strip('"')
            if exclude_rel and target_path == exclude_rel:
                continue
            status_lines.append(line)
    status_lines.sort()
    hasher.update(("STATUS\n" + "\n".join(status_lines) + "\n").encode("utf-8"))

    # Include diff numstat for staged + unstaged so further edits to already-dirty files are detected
    for diff_args in (["diff", "--cached", "--numstat"], ["diff", "--numstat"]):
        dres = run_git(git_root, diff_args)
        lines: list[str] = []
        if dres.returncode == 0:
            for line in dres.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) >= 3:
                    fpath = parts[-1].strip()
                    if exclude_rel and fpath == exclude_rel:
                        continue
                    lines.append(line)
        lines.sort()
        hasher.update(("DIFF\n" + "\n".join(lines) + "\n").encode("utf-8"))

    # Also include mtime_ns + size for dirty/untracked non-sensitive paths (no content reads of sensitive files)
    meta_lines: list[str] = []
    for line in status_lines:
        path_part = line[3:].strip()
        target_path = path_part.split(" -> ")[-1].strip().strip('"')
        if is_sensitive_path(target_path):
            meta_lines.append(f"{target_path}:sensitive")
            continue
        full = git_root / target_path
        if full.is_file():
            try:
                st = full.stat()
                meta_lines.append(f"{target_path}:{st.st_size}:{st.st_mtime_ns}")
            except OSError:
                meta_lines.append(f"{target_path}:missing")
    meta_lines.sort()
    hasher.update(("STAT\n" + "\n".join(meta_lines) + "\n").encode("utf-8"))

    return hasher.hexdigest()[:16]


def scan_todos_in_files(
    root: Path,
    rel_paths: Sequence[str],
    max_hits: int,
    redactor: RedactionTracker,
    sensitive_skipped: set[str],
) -> list[TodoHit]:
    """Scan specified relative paths for TODO/FIXME/HACK/XXX markers.

    Explicitly skips sensitive paths, missing files, directories, binary files,
    and oversized files.
    """
    hits: list[TodoHit] = []
    seen: set[str] = set()
    for rel in rel_paths:
        if rel in seen:
            continue
        seen.add(rel)
        if is_sensitive_path(rel):
            sensitive_skipped.add(rel)
            continue
        full = root / rel
        if not full.is_file():
            continue
        try:
            if full.stat().st_size > MAX_SCAN_FILE_BYTES:
                continue
            raw = full.read_bytes()
        except OSError:
            continue
        if is_probably_binary(raw):
            continue
        text = raw.decode("utf-8", errors="replace")
        for idx, line in enumerate(text.splitlines(), start=1):
            m = TODO_PATTERN.search(line)
            if m:
                tag = m.group(1)
                snippet = redactor.redact(m.group(0).strip())
                if len(snippet) > 140:
                    snippet = snippet[:137] + "..."
                hits.append(TodoHit(path=rel, line=idx, tag=tag, text=snippet))
                if len(hits) >= max_hits:
                    return hits
    return hits


def parse_workboard(root: Path, redactor: RedactionTracker) -> list[WorkboardTask]:
    """Parse open tasks from .agents/workboard/ if present (JSON or Markdown)."""
    wb_dir = root / ".agents" / "workboard"
    if not wb_dir.is_dir():
        return []

    tasks: list[WorkboardTask] = []
    closed_states = {"done", "completed", "closed", "cancelled", "canceled", "archived", "skipped"}

    for entry in sorted(wb_dir.iterdir()):
        if not entry.is_file():
            continue
        if is_sensitive_path(entry.name):
            continue
        suffix = entry.suffix.lower()
        if suffix == ".json":
            try:
                data = json.loads(entry.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError):
                continue
            raw_items: list[dict[str, Any]] = []
            if isinstance(data, list):
                raw_items = [x for x in data if isinstance(x, dict)]
            elif isinstance(data, dict):
                if isinstance(data.get("tasks"), list):
                    raw_items = [x for x in data["tasks"] if isinstance(x, dict)]
                elif isinstance(data.get("tasks"), dict):
                    for tid, val in data["tasks"].items():
                        if isinstance(val, dict):
                            item = dict(val)
                            item.setdefault("id", str(tid))
                            raw_items.append(item)
                elif isinstance(data.get("items"), list):
                    raw_items = [x for x in data["items"] if isinstance(x, dict)]
            for idx, item in enumerate(raw_items, start=1):
                status = str(item.get("status") or item.get("state") or "OPEN").strip()
                if status.lower() in closed_states:
                    continue
                tid = str(item.get("id") or item.get("task_id") or f"T{idx}").strip()
                title = str(
                    item.get("title")
                    or item.get("name")
                    or item.get("summary")
                    or item.get("description")
                    or "(untitled task)"
                ).strip()
                tasks.append(
                    WorkboardTask(
                        source=entry.name,
                        task_id=redactor.redact(tid),
                        status=status.upper(),
                        title=redactor.redact(title[:140]),
                    )
                )
        elif suffix in {".md", ".markdown"}:
            try:
                content = entry.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            current_section = "OPEN"
            for line in content.splitlines():
                stripped = line.strip()
                heading_m = re.match(r"^#{1,6}\s+(.+)$", stripped)
                if heading_m:
                    h = heading_m.group(1).strip().upper()
                    if any(k in h for k in ("DONE", "COMPLETED", "ARCHIVE")):
                        current_section = "DONE"
                    elif "IN_PROGRESS" in h or "IN PROGRESS" in h:
                        current_section = "IN_PROGRESS"
                    elif "BLOCKED" in h:
                        current_section = "BLOCKED"
                    elif "READY" in h:
                        current_section = "READY"
                    elif "TODO" in h or "BACKLOG" in h or "OPEN" in h:
                        current_section = "OPEN"
                    continue
                if current_section == "DONE":
                    continue
                # Markdown unchecked checklist item
                chk = re.match(r"^[-*]\s+\[\s\]\s+(.+)$", stripped)
                if chk:
                    body = chk.group(1).strip()
                    id_m = re.match(r"^`?([A-Za-z]+[-_]?\d+)`?\s*[:\-–]?\s*(.+)$", body)
                    if id_m:
                        tid, title = id_m.group(1), id_m.group(2)
                    else:
                        tid, title = "-", body
                    tasks.append(
                        WorkboardTask(
                            source=entry.name,
                            task_id=redactor.redact(tid),
                            status=current_section,
                            title=redactor.redact(title[:140]),
                        )
                    )
                    continue
                # Kanban bullet like "- **T-101**: Implement retry" under READY/IN_PROGRESS/BLOCKED
                if current_section in {"READY", "IN_PROGRESS", "BLOCKED"}:
                    bul = re.match(r"^[-*]\s+\*\*([^*]+)\*\*\s*[:\-–]?\s*(.*)$", stripped)
                    if bul:
                        tid = bul.group(1).strip()
                        title = bul.group(2).strip() or tid
                        tasks.append(
                            WorkboardTask(
                                source=entry.name,
                                task_id=redactor.redact(tid),
                                status=current_section,
                                title=redactor.redact(title[:140]),
                            )
                        )
    return tasks


def run_optional_test_cmd(
    repo: Path,
    test_cmd: str,
    timeout_sec: int,
    tail_lines: int,
    redactor: RedactionTracker,
) -> TestRunResult:
    """Execute user-approved test command with shell=False and timeout."""
    argv = shlex.split(test_cmd)
    if not argv:
        return TestRunResult(
            command=redactor.redact(test_cmd),
            executed=False,
            note="Empty test command.",
        )

    start = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            cwd=str(repo),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            shell=False,
        )
        duration = round(time.monotonic() - start, 2)
        combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        redacted = redactor.redact(combined).strip()
        lines = redacted.splitlines() if redacted else []
        tail = lines[-tail_lines:] if tail_lines > 0 else []
        return TestRunResult(
            command=redactor.redact(test_cmd),
            executed=True,
            exit_code=proc.returncode,
            timed_out=False,
            duration_sec=duration,
            tail_lines=tail,
        )
    except subprocess.TimeoutExpired as exc:
        duration = round(time.monotonic() - start, 2)
        out_s = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err_s = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        combined = out_s + ("\n" + err_s if err_s else "")
        redacted = redactor.redact(combined).strip()
        lines = redacted.splitlines() if redacted else []
        tail = lines[-tail_lines:] if tail_lines > 0 else []
        return TestRunResult(
            command=redactor.redact(test_cmd),
            executed=True,
            exit_code=None,
            timed_out=True,
            duration_sec=duration,
            tail_lines=tail,
            note=f"Command timed out after {timeout_sec}s",
        )
    except OSError as exc:
        duration = round(time.monotonic() - start, 2)
        return TestRunResult(
            command=redactor.redact(test_cmd),
            executed=True,
            exit_code=127,
            timed_out=False,
            duration_sec=duration,
            tail_lines=[redactor.redact(str(exc))],
            note="Failed to launch test command",
        )


def build_resume_prompt_text(
    repo_name: str,
    handoff_rel: str,
    is_git_repo: bool,
    branch: str,
    head_short: str,
    staged: Sequence[FileChange],
    unstaged: Sequence[FileChange],
    untracked: Sequence[str],
    todos: Sequence[TodoHit],
    workboard_tasks: Sequence[WorkboardTask],
    test_result: TestRunResult | None,
    goal: str | None,
    next_steps: Sequence[str],
) -> str:
    """Build a concise, ready-to-paste resume prompt for a fresh AI session."""
    lines: list[str] = []
    lines.append(f"Continue work on `{repo_name}` using `{handoff_rel}` as the verified session handoff.")
    if is_git_repo:
        lines.append(f"- Git state: branch `{branch}` @ `{head_short}` (staged: {len(staged)}, unstaged: {len(unstaged)}, untracked: {len(untracked)}).")
    else:
        lines.append("- Workspace mode: non-git directory.")
    if goal:
        lines.append(f"- Current goal: {goal}")

    changed_files = []
    for c in list(staged) + list(unstaged):
        if c.path not in changed_files:
            changed_files.append(c.path)
    for u in untracked:
        if u not in changed_files:
            changed_files.append(u)
    if changed_files:
        preview = ", ".join(f"`{p}`" for p in changed_files[:8])
        extra = f" (+{len(changed_files) - 8} more)" if len(changed_files) > 8 else ""
        lines.append(f"- Active files: {preview}{extra}.")

    if workboard_tasks:
        top_tasks = "; ".join(f"{t.task_id} [{t.status}]: {t.title}" for t in workboard_tasks[:4])
        lines.append(f"- Open workboard tasks: {top_tasks}.")

    if todos:
        lines.append(f"- Open TODO/FIXME markers in changed files: {len(todos)} (see `{handoff_rel}`).")

    if test_result and test_result.executed:
        if test_result.timed_out:
            lines.append(f"- Last test run: TIMED OUT (`{test_result.command}`).")
        else:
            status_word = "PASSED" if test_result.exit_code == 0 else f"FAILED (exit {test_result.exit_code})"
            lines.append(f"- Last test run: {status_word} (`{test_result.command}`).")

    if next_steps:
        lines.append("- Immediate next steps:")
        for step in next_steps:
            lines.append(f"  1. {step}")
    else:
        lines.append(
            f"- First actions: read `{handoff_rel}`, verify freshness with `check`, inspect the active files, and proceed with the Next Steps checklist."
        )
    return "\n".join(lines)


def render_handoff_markdown(
    *,
    meta: dict[str, Any],
    repo_name: str,
    handoff_rel: str,
    goal: str | None,
    commits: Sequence[CommitInfo],
    staged: Sequence[FileChange],
    unstaged: Sequence[FileChange],
    untracked: Sequence[str],
    diff_excerpt: Sequence[str],
    todos: Sequence[TodoHit],
    test_result: TestRunResult | None,
    workboard_tasks: Sequence[WorkboardTask],
    next_steps: Sequence[str],
    resume_prompt: str,
) -> str:
    """Render the complete HANDOFF.md document."""
    out: list[str] = []
    out.append("# Session Handoff Context Pack")
    out.append("")
    out.append(META_START)
    out.append(json.dumps(meta, indent=2, sort_keys=True))
    out.append(META_END)
    out.append("")

    # Snapshot table
    out.append("## Snapshot")
    out.append("")
    out.append("| Field | Value |")
    out.append("| --- | --- |")
    out.append(f"| Generated (UTC) | `{meta['generated_at']}` |")
    out.append(f"| Workspace | `{repo_name}` |")
    if meta["is_git_repo"]:
        out.append(f"| Branch | `{meta['branch']}` |")
        out.append(f"| HEAD | `{meta['head_short']}` (`{meta['head_sha']}`) |")
        tree_state = (
            f"dirty ({meta['staged_count']} staged, {meta['unstaged_count']} unstaged, {meta['untracked_count']} untracked)"
            if meta["dirty"]
            else "clean"
        )
        out.append(f"| Working Tree | {tree_state} |")
        out.append(f"| Tree Fingerprint | `{meta['working_tree_fingerprint']}` |")
    else:
        out.append("| Repository Mode | Non-Git Workspace |")
    out.append(
        f"| Safety | {meta['redactions_applied']} secret(s) redacted, {meta['sensitive_files_skipped']} sensitive file(s) skipped |"
    )
    if goal:
        out.append(f"| Current Goal | {goal} |")
    out.append("")

    # Recent Commits
    out.append("## Recent Commits")
    out.append("")
    if not meta["is_git_repo"]:
        out.append("_Not a git repository._")
    elif not commits:
        out.append("_No commits found on current branch._")
    else:
        for c in commits:
            out.append(f"- `{c.short_sha}` ({c.date}, {c.author}) — {c.subject}")
    out.append("")

    # Working Tree & Diff Summary
    out.append("## Working Tree & Diff Summary")
    out.append("")
    if not meta["is_git_repo"]:
        out.append("_Not a git repository._")
    else:
        out.append("### Staged Changes")
        if not staged:
            out.append("_None._")
        else:
            for c in staged:
                note = " _(sensitive file skipped)_" if c.sensitive else ""
                out.append(f"- `{c.status}` `{c.path}` (`+{c.added}` / `-{c.deleted}`){note}")
        out.append("")

        out.append("### Unstaged Changes")
        if not unstaged:
            out.append("_None._")
        else:
            for c in unstaged:
                note = " _(sensitive file skipped)_" if c.sensitive else ""
                out.append(f"- `{c.status}` `{c.path}` (`+{c.added}` / `-{c.deleted}`){note}")
        out.append("")

        out.append("### Untracked Files")
        if not untracked:
            out.append("_None._")
        else:
            for u in untracked:
                out.append(f"- `{u}`")
        if meta["sensitive_files_skipped"] > 0:
            out.append("")
            out.append(
                f"_Note: {meta['sensitive_files_skipped']} sensitive file(s) matched skip rules and were never read._"
            )

        if diff_excerpt:
            out.append("")
            out.append("### Diff Excerpt (Redacted)")
            out.append("```diff")
            out.extend(diff_excerpt)
            out.append("```")
    out.append("")

    # TODO / FIXME Scan
    out.append("## TODO / FIXME in Changed Files")
    out.append("")
    if not todos:
        out.append("_No TODO/FIXME/HACK/XXX markers found in changed non-sensitive files._")
    else:
        for hit in todos:
            out.append(f"- `{hit.path}:{hit.line}` — {hit.text}")
    out.append("")

    # Verification & Test Status
    out.append("## Verification & Test Status")
    out.append("")
    if test_result is None or not test_result.executed:
        out.append(
            "_Not run. Pass `--test-cmd \"<cmd>\" --allow-test-cmd` to capture verified test output._"
        )
    else:
        status_label = (
            "TIMED OUT"
            if test_result.timed_out
            else ("PASS (exit 0)" if test_result.exit_code == 0 else f"FAIL (exit {test_result.exit_code})")
        )
        out.append(f"- Command: `{test_result.command}`")
        out.append(f"- Result: **{status_label}** in `{test_result.duration_sec}s`")
        if test_result.note:
            out.append(f"- Note: {test_result.note}")
        if test_result.tail_lines:
            out.append("")
            out.append("```text")
            out.extend(test_result.tail_lines)
            out.append("```")
    out.append("")

    # Open Workboard Tasks
    out.append("## Open Workboard Tasks")
    out.append("")
    if not workboard_tasks:
        out.append("_No open tasks found in `.agents/workboard/`._")
    else:
        for t in workboard_tasks:
            out.append(f"- `[{t.status}]` **{t.task_id}** ({t.source}): {t.title}")
    out.append("")

    # Next Steps
    out.append("## Next Steps")
    out.append("")
    if next_steps:
        for step in next_steps:
            out.append(f"- [ ] {step}")
    else:
        out.append("- [ ] Confirm current branch/HEAD and review active modified files above.")
        out.append("- [ ] Complete the primary implementation item or failing test.")
        out.append("- [ ] Re-run verification tests and refresh `HANDOFF.md` before ending session.")
    out.append("")

    # Ready-to-Paste Resume Prompt
    out.append("## Resume Prompt")
    out.append("")
    out.append("```text")
    out.append(resume_prompt)
    out.append("```")
    out.append("")

    return "\n".join(out)


def parse_handoff_metadata(content: str) -> dict[str, Any] | None:
    """Extract JSON metadata embedded in HANDOFF.md HTML comment."""
    start = content.find(META_START)
    if start == -1:
        return None
    body_start = start + len(META_START)
    end = content.find(META_END, body_start)
    if end == -1:
        return None
    raw = content[body_start:end].strip()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def extract_resume_prompt_from_handoff(content: str) -> str | None:
    """Extract the fenced block under `## Resume Prompt` from HANDOFF.md."""
    m = re.search(
        r"^##\s+Resume Prompt\s*\n+```(?:text|markdown|md)?\n([\s\S]*?)\n```",
        content,
        flags=re.MULTILINE,
    )
    if m:
        return m.group(1).strip()
    return None


def generate_pack(
    *,
    repo: Path,
    output_path: Path,
    num_commits: int,
    max_todos: int,
    max_diff_lines: int,
    test_cmd: str | None,
    allow_test_cmd: bool,
    test_timeout: int,
    test_tail_lines: int,
    goal: str | None,
    next_steps: Sequence[str],
    write_file_to_disk: bool,
) -> tuple[int, dict[str, Any], str, str]:
    """Generate a handoff pack. Returns (exit_code, meta, markdown, resume_prompt)."""
    if test_cmd and not allow_test_cmd:
        raise PermissionError(
            "Refusing to execute --test-cmd without explicit opt-in flag --allow-test-cmd. "
            "Re-run with both --test-cmd \"<cmd>\" and --allow-test-cmd to allow command execution."
        )

    repo = repo.resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Repository path does not exist or is not a directory: {repo}")

    redactor = RedactionTracker()
    git_root = detect_git_root(repo)
    effective_root = git_root if git_root is not None else repo
    exclude_rel = normalize_rel_path(output_path, effective_root)
    handoff_rel = exclude_rel or output_path.name

    sensitive_skipped: set[str] = set()
    commits: list[CommitInfo] = []
    staged: list[FileChange] = []
    unstaged: list[FileChange] = []
    untracked: list[str] = []
    diff_excerpt: list[str] = []
    branch = ""
    head_sha = ""
    head_short = ""
    fingerprint = ""
    dirty = False

    if git_root is not None:
        gstate = collect_git_state(
            git_root=git_root,
            exclude_rel=exclude_rel,
            num_commits=num_commits,
            max_diff_lines=max_diff_lines,
            redactor=redactor,
        )
        branch = gstate["branch"]
        head_sha = gstate["head_sha"]
        head_short = gstate["head_short"]
        commits = gstate["commits"]
        staged = gstate["staged"]
        unstaged = gstate["unstaged"]
        untracked = gstate["untracked"]
        diff_excerpt = gstate["diff_excerpt"]
        fingerprint = gstate["working_tree_fingerprint"]
        dirty = gstate["dirty"]
        sensitive_skipped.update(gstate["sensitive_skipped"])

        # Scan TODO/FIXME in staged, unstaged, and untracked non-sensitive files
        scan_targets = [c.path for c in staged] + [c.path for c in unstaged] + list(untracked)
        todos = scan_todos_in_files(
            root=git_root,
            rel_paths=scan_targets,
            max_hits=max_todos,
            redactor=redactor,
            sensitive_skipped=sensitive_skipped,
        )
    else:
        # Non-git directory: scan top-level non-sensitive files for TODOs (bounded)
        non_git_files: list[str] = []
        for child in sorted(effective_root.iterdir()):
            if child.name in SENSITIVE_DIR_NAMES:
                continue
            if child.is_file():
                rel = child.name
                if exclude_rel and rel == exclude_rel:
                    continue
                if is_sensitive_path(rel):
                    sensitive_skipped.add(rel)
                    continue
                non_git_files.append(rel)
        todos = scan_todos_in_files(
            root=effective_root,
            rel_paths=non_git_files[:100],
            max_hits=max_todos,
            redactor=redactor,
            sensitive_skipped=sensitive_skipped,
        )

    workboard_tasks = parse_workboard(effective_root, redactor)

    test_result: TestRunResult | None = None
    if test_cmd and allow_test_cmd:
        test_result = run_optional_test_cmd(
            repo=effective_root,
            test_cmd=test_cmd,
            timeout_sec=test_timeout,
            tail_lines=test_tail_lines,
            redactor=redactor,
        )
        # Recompute fingerprint after test execution so side effects like __pycache__
        # do not immediately mark a freshly packed HANDOFF.md as stale.
        if git_root is not None:
            fingerprint = compute_working_tree_fingerprint(git_root, exclude_rel)

    safe_goal = redactor.redact(goal.strip()) if goal else None
    safe_next_steps = [redactor.redact(s.strip()) for s in next_steps if s.strip()]

    resume_prompt = build_resume_prompt_text(
        repo_name=effective_root.name,
        handoff_rel=handoff_rel,
        is_git_repo=git_root is not None,
        branch=branch,
        head_short=head_short,
        staged=staged,
        unstaged=unstaged,
        untracked=untracked,
        todos=todos,
        workboard_tasks=workboard_tasks,
        test_result=test_result,
        goal=safe_goal,
        next_steps=safe_next_steps,
    )
    resume_prompt = redactor.redact(resume_prompt)

    meta: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repo_name": effective_root.name,
        "handoff_rel": handoff_rel,
        "is_git_repo": git_root is not None,
        "branch": branch,
        "head_sha": head_sha,
        "head_short": head_short,
        "working_tree_fingerprint": fingerprint,
        "dirty": dirty,
        "staged_count": len(staged),
        "unstaged_count": len(unstaged),
        "untracked_count": len(untracked),
        "todo_count": len(todos),
        "workboard_open_count": len(workboard_tasks),
        "test_executed": bool(test_result and test_result.executed),
        "test_exit_code": test_result.exit_code if test_result else None,
        "test_timed_out": test_result.timed_out if test_result else False,
        "redactions_applied": redactor.count,
        "sensitive_files_skipped": len(sensitive_skipped),
    }

    markdown = render_handoff_markdown(
        meta=meta,
        repo_name=effective_root.name,
        handoff_rel=handoff_rel,
        goal=safe_goal,
        commits=commits,
        staged=staged,
        unstaged=unstaged,
        untracked=untracked,
        diff_excerpt=diff_excerpt,
        todos=todos,
        test_result=test_result,
        workboard_tasks=workboard_tasks,
        next_steps=safe_next_steps,
        resume_prompt=resume_prompt,
    )

    if write_file_to_disk:
        atomic_write_text(output_path, markdown)

    return 0, meta, markdown, resume_prompt


def check_handoff_freshness(
    repo: Path,
    input_path: Path,
    max_age_hours: float | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Verify HANDOFF.md freshness against current git HEAD and working tree."""
    repo = repo.resolve()
    reasons: list[dict[str, str]] = []

    if not input_path.is_file():
        reasons.append({"code": "MISSING_FILE", "message": f"Handoff file not found: {input_path}"})
        return False, {"fresh": False, "path": str(input_path), "reasons": reasons}

    try:
        content = input_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        reasons.append({"code": "READ_ERROR", "message": f"Unable to read {input_path}: {exc}"})
        return False, {"fresh": False, "path": str(input_path), "reasons": reasons}

    meta = parse_handoff_metadata(content)
    if meta is None:
        reasons.append(
            {
                "code": "INVALID_METADATA",
                "message": "Missing or invalid session-handoff-meta JSON block in HANDOFF.md.",
            }
        )
        return False, {"fresh": False, "path": str(input_path), "reasons": reasons}

    # Optional age check
    age_hours: float | None = None
    gen_at = meta.get("generated_at")
    if isinstance(gen_at, str):
        try:
            dt = datetime.strptime(gen_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            age_hours = round((datetime.now(timezone.utc) - dt).total_seconds() / 3600.0, 2)
            if max_age_hours is not None and age_hours > max_age_hours:
                reasons.append(
                    {
                        "code": "AGE_EXCEEDED",
                        "message": f"Handoff is {age_hours}h old (exceeds --max-age-hours {max_age_hours}h).",
                    }
                )
        except ValueError:
            reasons.append({"code": "INVALID_TIMESTAMP", "message": f"Invalid generated_at timestamp: {gen_at}"})

    git_root = detect_git_root(repo)
    recorded_is_git = bool(meta.get("is_git_repo", False))
    current_state: dict[str, Any] = {"is_git_repo": git_root is not None}

    if git_root is not None:
        branch_res = run_git(git_root, ["rev-parse", "--abbrev-ref", "HEAD"])
        cur_branch = branch_res.stdout.strip() if branch_res.returncode == 0 else "(unborn)"
        head_res = run_git(git_root, ["rev-parse", "HEAD"])
        cur_head = head_res.stdout.strip() if head_res.returncode == 0 else "(none)"
        exclude_rel = normalize_rel_path(input_path, git_root)
        cur_fp = compute_working_tree_fingerprint(git_root, exclude_rel)

        current_state.update(
            {
                "branch": cur_branch,
                "head_sha": cur_head,
                "head_short": cur_head[:7] if cur_head != "(none)" else "(none)",
                "working_tree_fingerprint": cur_fp,
            }
        )

        if not recorded_is_git:
            reasons.append(
                {
                    "code": "REPO_MODE_CHANGED",
                    "message": "HANDOFF.md was created in non-git mode, but directory is now a git repo.",
                }
            )
        else:
            rec_branch = str(meta.get("branch", ""))
            rec_head = str(meta.get("head_sha", ""))
            rec_fp = str(meta.get("working_tree_fingerprint", ""))

            if rec_branch != cur_branch:
                reasons.append(
                    {
                        "code": "BRANCH_CHANGED",
                        "message": f"Branch changed: recorded `{rec_branch}` vs current `{cur_branch}`.",
                    }
                )
            if rec_head != cur_head:
                reasons.append(
                    {
                        "code": "HEAD_CHANGED",
                        "message": f"HEAD moved: recorded `{rec_head[:7]}` vs current `{cur_head[:7]}`.",
                    }
                )
            if rec_fp != cur_fp:
                reasons.append(
                    {
                        "code": "WORKING_TREE_DRIFT",
                        "message": f"Working tree changed since snapshot (recorded `{rec_fp}` vs current `{cur_fp}`).",
                    }
                )
    elif recorded_is_git:
        reasons.append(
            {
                "code": "REPO_MODE_CHANGED",
                "message": "HANDOFF.md recorded a git repo, but current path is not a git repo.",
            }
        )

    fresh = len(reasons) == 0
    return fresh, {
        "fresh": fresh,
        "path": str(input_path),
        "generated_at": gen_at,
        "age_hours": age_hours,
        "recorded": {
            "is_git_repo": recorded_is_git,
            "branch": meta.get("branch"),
            "head_short": meta.get("head_short"),
            "working_tree_fingerprint": meta.get("working_tree_fingerprint"),
        },
        "current": current_state,
        "reasons": reasons,
    }


def cmd_pack(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    output_path = Path(args.output).resolve() if args.output else (repo / "HANDOFF.md")
    try:
        rc, meta, markdown, _prompt = generate_pack(
            repo=repo,
            output_path=output_path,
            num_commits=args.commits,
            max_todos=args.max_todos,
            max_diff_lines=args.max_diff_lines,
            test_cmd=args.test_cmd,
            allow_test_cmd=args.allow_test_cmd,
            test_timeout=args.test_timeout,
            test_tail_lines=args.test_tail_lines,
            goal=args.goal,
            next_steps=args.next_step or [],
            write_file_to_disk=not args.stdout,
        )
    except PermissionError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": "TEST_CMD_NOT_ALLOWED", "message": str(exc)}, indent=2))
        else:
            print(f"[BLOCKED] {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": "INVALID_REPO", "message": str(exc)}, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.stdout:
        print(markdown, end="")
        return rc

    if args.json:
        print(json.dumps({"ok": True, "output": str(output_path), "meta": meta}, indent=2))
    else:
        mode = (
            f"{meta['branch']}@{meta['head_short']}"
            if meta["is_git_repo"]
            else "non-git"
        )
        print(f"Wrote {output_path} ({mode})")
        print(
            f"  Changes: {meta['staged_count']} staged, {meta['unstaged_count']} unstaged, "
            f"{meta['untracked_count']} untracked | TODOs: {meta['todo_count']} | "
            f"Workboard open: {meta['workboard_open_count']}"
        )
        print(
            f"  Safety: {meta['redactions_applied']} secret(s) redacted, "
            f"{meta['sensitive_files_skipped']} sensitive file(s) skipped"
        )
        if meta["test_executed"]:
            status = "TIMED OUT" if meta["test_timed_out"] else f"exit {meta['test_exit_code']}"
            print(f"  Test run: {status}")
    return rc


def cmd_resume_prompt(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    input_path = Path(args.input).resolve() if args.input else (repo / "HANDOFF.md")

    fresh_generated = False
    prompt_text: str | None = None
    redactor = RedactionTracker()

    if args.fresh or not input_path.is_file():
        try:
            _rc, _meta, _md, prompt_text = generate_pack(
                repo=repo,
                output_path=input_path,
                num_commits=args.commits,
                max_todos=25,
                max_diff_lines=30,
                test_cmd=None,
                allow_test_cmd=False,
                test_timeout=60,
                test_tail_lines=30,
                goal=args.goal,
                next_steps=[],
                write_file_to_disk=not args.no_write,
            )
            fresh_generated = True
        except FileNotFoundError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1
    else:
        content = input_path.read_text(encoding="utf-8", errors="replace")
        extracted = extract_resume_prompt_from_handoff(content)
        if extracted:
            prompt_text = redactor.redact(extracted)
        else:
            # Fallback summary if user manually stripped the Resume Prompt block
            meta = parse_handoff_metadata(content) or {}
            repo_name = str(meta.get("repo_name") or repo.name)
            branch = str(meta.get("branch") or "unknown")
            head_short = str(meta.get("head_short") or "unknown")
            prompt_text = (
                f"Continue work on `{repo_name}` (branch `{branch}` @ `{head_short}`). "
                f"Read `{input_path.name}` for full context and proceed with the Next Steps checklist."
            )

    if args.json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "source": str(input_path),
                    "fresh_generated": fresh_generated,
                    "prompt": prompt_text,
                },
                indent=2,
            )
        )
    else:
        print(prompt_text)
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    input_path = Path(args.input).resolve() if args.input else (repo / "HANDOFF.md")

    fresh, report = check_handoff_freshness(
        repo=repo,
        input_path=input_path,
        max_age_hours=args.max_age_hours,
    )

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        if fresh:
            rec = report["recorded"]
            if rec.get("is_git_repo"):
                print(
                    f"[FRESH] {input_path.name} matches {rec['branch']}@{rec['head_short']} "
                    f"(fingerprint {rec['working_tree_fingerprint']})"
                )
            else:
                print(f"[FRESH] {input_path.name} is valid (non-git workspace)")
        else:
            print(f"[STALE] {input_path.name} requires refresh:")
            for r in report["reasons"]:
                print(f"  - [{r['code']}] {r['message']}")
    return 0 if fresh else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="session_handoff.py",
        description="Pack compact, secret-safe HANDOFF.md snapshots and resume prompts for AI coding sessions.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {TOOL_VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    # pack
    p_pack = sub.add_parser("pack", help="Generate a compact, secret-safe HANDOFF.md snapshot.")
    p_pack.add_argument("--repo", default=".", help="Target repository or workspace directory (default: .)")
    p_pack.add_argument("--output", default=None, help="Output file path (default: <repo>/HANDOFF.md)")
    p_pack.add_argument("--commits", type=int, default=5, help="Number of recent commits to include (default: 5)")
    p_pack.add_argument("--max-todos", type=int, default=25, help="Max TODO/FIXME hits to include (default: 25)")
    p_pack.add_argument("--max-diff-lines", type=int, default=30, help="Max redacted diff excerpt lines (default: 30)")
    p_pack.add_argument("--test-cmd", default=None, help="Optional test command (requires --allow-test-cmd)")
    p_pack.add_argument(
        "--allow-test-cmd",
        action="store_true",
        help="Explicit opt-in required to execute --test-cmd",
    )
    p_pack.add_argument("--test-timeout", type=int, default=60, help="Timeout in seconds for --test-cmd (default: 60)")
    p_pack.add_argument("--test-tail-lines", type=int, default=30, help="Max tail lines captured from test output (default: 30)")
    p_pack.add_argument("--goal", default=None, help="Optional one-line current session goal")
    p_pack.add_argument("--next-step", action="append", default=None, help="Next step item (repeatable)")
    p_pack.add_argument("--stdout", action="store_true", help="Print HANDOFF.md to stdout instead of writing file")
    p_pack.add_argument("--json", action="store_true", help="Emit structured JSON summary")
    p_pack.set_defaults(func=cmd_pack)

    # resume-prompt
    p_res = sub.add_parser("resume-prompt", help="Print a ready-to-paste prompt for starting a fresh AI session.")
    p_res.add_argument("--repo", default=".", help="Target repository or workspace directory (default: .)")
    p_res.add_argument("--input", default=None, help="Path to existing HANDOFF.md (default: <repo>/HANDOFF.md)")
    p_res.add_argument("--fresh", action="store_true", help="Regenerate HANDOFF.md before printing prompt")
    p_res.add_argument("--no-write", action="store_true", help="When regenerating, do not write HANDOFF.md to disk")
    p_res.add_argument("--commits", type=int, default=5, help="Recent commits to include when generating fresh")
    p_res.add_argument("--goal", default=None, help="Optional goal text when generating fresh")
    p_res.add_argument("--json", action="store_true", help="Emit JSON output")
    p_res.set_defaults(func=cmd_resume_prompt)

    # check
    p_chk = sub.add_parser("check", help="Verify HANDOFF.md freshness against current git HEAD and working tree.")
    p_chk.add_argument("--repo", default=".", help="Target repository or workspace directory (default: .)")
    p_chk.add_argument("--input", default=None, help="Path to HANDOFF.md (default: <repo>/HANDOFF.md)")
    p_chk.add_argument("--max-age-hours", type=float, default=None, help="Optional max handoff age in hours")
    p_chk.add_argument("--json", action="store_true", help="Emit JSON report")
    p_chk.set_defaults(func=cmd_check)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
