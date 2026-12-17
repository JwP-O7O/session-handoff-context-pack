#!/usr/bin/env python3
"""Unit tests for scripts/session_handoff.py."""

from __future__ import annotations

import ast
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import session_handoff as sh  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _init_temp_git_repo(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test Dev")
    _git(repo, "config", "user.email", "dev@example.test")
    (repo / "app.py").write_text(
        "def greet(name: str) -> str:\n    return f'hello {name}'\n",
        encoding="utf-8",
    )
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "Initial commit")


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(err_buf):
        rc = sh.main(argv)
    return rc, out_buf.getvalue(), err_buf.getvalue()


class SessionHandoffTests(unittest.TestCase):
    def test_pack_basic_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_temp_git_repo(repo)

            # Second commit
            (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            _git(repo, "commit", "-m", "Add README")

            # Staged change
            (repo / "staged.py").write_text("# TODO: wire metrics\nx = 1\n", encoding="utf-8")
            _git(repo, "add", "staged.py")

            # Unstaged change
            (repo / "app.py").write_text(
                "def greet(name: str) -> str:\n"
                "    # FIXME: handle empty name\n"
                "    return f'hi {name}'\n",
                encoding="utf-8",
            )

            # Untracked file
            (repo / "notes.txt").write_text("HACK: temporary note\n", encoding="utf-8")

            rc, out, err = _run_cli(
                [
                    "pack",
                    "--repo",
                    str(repo),
                    "--commits",
                    "5",
                    "--goal",
                    "Ship greeting refactor",
                    "--next-step",
                    "Add empty-name validation",
                ]
            )
            self.assertEqual(rc, 0, msg=err)
            self.assertIn("Wrote", out)

            handoff = (repo / "HANDOFF.md").read_text(encoding="utf-8")
            self.assertIn("# Session Handoff Context Pack", handoff)
            self.assertIn("`main`", handoff)
            self.assertIn("Add README", handoff)
            self.assertIn("Initial commit", handoff)
            self.assertIn("`staged.py`", handoff)
            self.assertIn("`app.py`", handoff)
            self.assertIn("`notes.txt`", handoff)
            self.assertIn("TODO: wire metrics", handoff)
            self.assertIn("FIXME: handle empty name", handoff)
            self.assertIn("Ship greeting refactor", handoff)
            self.assertIn("- [ ] Add empty-name validation", handoff)
            self.assertIn("## Resume Prompt", handoff)

            meta = sh.parse_handoff_metadata(handoff)
            self.assertIsNotNone(meta)
            assert meta is not None
            self.assertTrue(meta["is_git_repo"])
            self.assertEqual(meta["branch"], "main")
            self.assertEqual(meta["staged_count"], 1)
            self.assertEqual(meta["unstaged_count"], 1)
            self.assertEqual(meta["untracked_count"], 1)
            self.assertGreaterEqual(meta["todo_count"], 3)

    def test_resume_prompt_existing_missing_and_fresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_temp_git_repo(repo)

            # Missing HANDOFF.md -> generates fresh automatically
            rc1, out1, _ = _run_cli(["resume-prompt", "--repo", str(repo)])
            self.assertEqual(rc1, 0)
            self.assertIn("Continue work on", out1)
            self.assertTrue((repo / "HANDOFF.md").is_file())

            # Existing HANDOFF.md -> reads without regenerating
            rc2, out2, _ = _run_cli(["resume-prompt", "--repo", str(repo), "--json"])
            self.assertEqual(rc2, 0)
            payload2 = json.loads(out2)
            self.assertFalse(payload2["fresh_generated"])
            self.assertIn("Continue work on", payload2["prompt"])

            # Make a new change and invoke --fresh
            (repo / "new_module.py").write_text("val = 42\n", encoding="utf-8")
            rc3, out3, _ = _run_cli(["resume-prompt", "--repo", str(repo), "--fresh", "--json"])
            self.assertEqual(rc3, 0)
            payload3 = json.loads(out3)
            self.assertTrue(payload3["fresh_generated"])
            self.assertIn("new_module.py", payload3["prompt"])

    def test_check_fresh_then_stale_after_new_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_temp_git_repo(repo)

            rc_pack, _, _ = _run_cli(["pack", "--repo", str(repo)])
            self.assertEqual(rc_pack, 0)

            # Immediately after pack, check MUST be fresh (HANDOFF.md excludes itself)
            rc_chk1, out_chk1, _ = _run_cli(["check", "--repo", str(repo)])
            self.assertEqual(rc_chk1, 0, msg=out_chk1)
            self.assertIn("[FRESH]", out_chk1)

            # Create a new commit -> check MUST fail with HEAD_CHANGED
            (repo / "extra.py").write_text("x = 2\n", encoding="utf-8")
            _git(repo, "add", "extra.py")
            _git(repo, "commit", "-m", "Add extra")

            rc_chk2, out_chk2, _ = _run_cli(["check", "--repo", str(repo), "--json"])
            self.assertEqual(rc_chk2, 1)
            report = json.loads(out_chk2)
            self.assertFalse(report["fresh"])
            codes = {r["code"] for r in report["reasons"]}
            self.assertIn("HEAD_CHANGED", codes)

    def test_check_stale_after_working_tree_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_temp_git_repo(repo)

            rc_pack, _, _ = _run_cli(["pack", "--repo", str(repo)])
            self.assertEqual(rc_pack, 0)

            # Modify tracked file without committing
            (repo / "app.py").write_text("def greet(name: str) -> str:\n    return name\n", encoding="utf-8")
            rc_chk, out_chk, _ = _run_cli(["check", "--repo", str(repo), "--json"])
            self.assertEqual(rc_chk, 1)
            report = json.loads(out_chk)
            codes = {r["code"] for r in report["reasons"]}
            self.assertIn("WORKING_TREE_DRIFT", codes)

    def test_check_missing_and_invalid_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_temp_git_repo(repo)

            # Missing HANDOFF.md
            rc_miss, out_miss, _ = _run_cli(["check", "--repo", str(repo), "--json"])
            self.assertEqual(rc_miss, 1)
            self.assertEqual(json.loads(out_miss)["reasons"][0]["code"], "MISSING_FILE")

            # Corrupted HANDOFF.md
            (repo / "HANDOFF.md").write_text("# Broken handoff without metadata\n", encoding="utf-8")
            rc_bad, out_bad, _ = _run_cli(["check", "--repo", str(repo), "--json"])
            self.assertEqual(rc_bad, 1)
            self.assertEqual(json.loads(out_bad)["reasons"][0]["code"], "INVALID_METADATA")

    def test_secret_redaction_in_diffs_commits_todos_and_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_temp_git_repo(repo)

            # Build synthetic fixture tokens dynamically so static scanners do not flag test code
            fake_ghp = "ghp" + "_" + "1234567890abcdef1234567890"
            fake_sk = "sk" + "-proj-" + "AbCdEf1234567890XyZ987"
            fake_aws = "AK" + "IA" + "IOSFODNN7EXAMPLE"
            fake_google = "AI" + "za" + "SyDummyKey1234567890abcdefGHIJ"
            fake_slack = "xoxb" + "-" + "1234567890-abcdef123456"
            jwt_stub = "eyJ" + "hbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
            fake_bearer = "Bearer " + jwt_stub + ".payload.sig"
            fake_pem_hdr = ("-" * 5) + "BEGIN RSA PRIVATE KEY" + ("-" * 5)

            # Commit message containing a token
            (repo / "commit_marker.txt").write_text("ok\n", encoding="utf-8")
            _git(repo, "add", "commit_marker.txt")
            _git(repo, "commit", "-m", f"Rotate token {fake_ghp}")

            # Unstaged diff + TODO comments containing secrets
            (repo / "app.py").write_text(
                f"# TODO: remove hardcoded {fake_sk} and {fake_aws}\n"
                f"GOOGLE_KEY = '{fake_google}'\n"
                f"SLACK = '{fake_slack}'\n"
                f"AUTH = '{fake_bearer}'\n"
                f"PEM = '{fake_pem_hdr}'\n",
                encoding="utf-8",
            )

            test_cmd = f"python3 -c \"print('leak {fake_ghp} {fake_sk}')\""
            rc, _, err = _run_cli(
                [
                    "pack",
                    "--repo",
                    str(repo),
                    "--test-cmd",
                    test_cmd,
                    "--allow-test-cmd",
                ]
            )
            self.assertEqual(rc, 0, msg=err)

            handoff = (repo / "HANDOFF.md").read_text(encoding="utf-8")
            for secret in (
                fake_ghp,
                fake_sk,
                fake_aws,
                fake_google,
                fake_slack,
                jwt_stub,
                fake_pem_hdr,
            ):
                self.assertNotIn(secret, handoff, msg=f"Secret leaked into HANDOFF.md: {secret}")

            self.assertIn("[REDACTED]", handoff)
            meta = sh.parse_handoff_metadata(handoff)
            assert meta is not None
            self.assertGreaterEqual(meta["redactions_applied"], 6)

    def test_sensitive_files_never_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_temp_git_repo(repo)

            canaries = {
                ".env": "TODO: CANARY_DOT_ENV_NEVER_READ=alpha123\n",
                ".env.production": "FIXME: CANARY_DOT_ENV_PROD=beta456\n",
                "server.key": "TODO: CANARY_KEY_FILE=gamma789\n",
                "cert.pem": "TODO: CANARY_PEM_FILE=delta012\n",
                "secrets.yaml": "TODO: CANARY_SECRETS_YAML=epsilon345\n",
                "id_rsa": "TODO: CANARY_ID_RSA=zeta678\n",
                "credentials.json": '{"todo": "TODO: CANARY_CREDS_JSON"}\n',
            }
            for fname, body in canaries.items():
                (repo / fname).write_text(body, encoding="utf-8")

            # Even if a sensitive file were tracked and modified, never read/diff it
            (repo / "secrets.env").write_text("CANARY_TRACKED_SECRET=omega999\n", encoding="utf-8")
            _git(repo, "add", "-f", "secrets.env")
            _git(repo, "commit", "-m", "Add fixture file")
            (repo / "secrets.env").write_text(
                "TODO: CANARY_TRACKED_SECRET_MODIFIED=omega000\n", encoding="utf-8"
            )

            rc, _, err = _run_cli(["pack", "--repo", str(repo)])
            self.assertEqual(rc, 0, msg=err)

            handoff = (repo / "HANDOFF.md").read_text(encoding="utf-8")
            for canary in (
                "CANARY_DOT_ENV_NEVER_READ",
                "CANARY_DOT_ENV_PROD",
                "CANARY_KEY_FILE",
                "CANARY_PEM_FILE",
                "CANARY_SECRETS_YAML",
                "CANARY_ID_RSA",
                "CANARY_CREDS_JSON",
                "CANARY_TRACKED_SECRET_MODIFIED",
            ):
                self.assertNotIn(canary, handoff, msg=f"Sensitive file content leaked: {canary}")

            meta = sh.parse_handoff_metadata(handoff)
            assert meta is not None
            self.assertGreaterEqual(meta["sensitive_files_skipped"], 8)

    def test_test_cmd_refused_without_allow_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_temp_git_repo(repo)
            marker = repo / "should_not_exist.txt"

            cmd = f"python3 -c \"open('{marker.as_posix()}', 'w').write('ran')\""
            rc, _, err = _run_cli(["pack", "--repo", str(repo), "--test-cmd", cmd])
            self.assertEqual(rc, 2)
            self.assertIn("--allow-test-cmd", err)
            self.assertFalse(marker.exists(), "Command executed despite missing --allow-test-cmd")
            self.assertFalse((repo / "HANDOFF.md").exists())

    def test_test_cmd_allowed_and_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_temp_git_repo(repo)

            # Successful test run
            rc1, _, err1 = _run_cli(
                [
                    "pack",
                    "--repo",
                    str(repo),
                    "--test-cmd",
                    "python3 -c \"print('line1'); print('ALL TESTS OK')\"",
                    "--allow-test-cmd",
                    "--test-timeout",
                    "10",
                ]
            )
            self.assertEqual(rc1, 0, msg=err1)
            handoff1 = (repo / "HANDOFF.md").read_text(encoding="utf-8")
            self.assertIn("PASS (exit 0)", handoff1)
            self.assertIn("ALL TESTS OK", handoff1)
            rc_chk, out_chk, _ = _run_cli(["check", "--repo", str(repo)])
            self.assertEqual(rc_chk, 0, msg=out_chk)

            # Timeout handling
            rc2, _, err2 = _run_cli(
                [
                    "pack",
                    "--repo",
                    str(repo),
                    "--test-cmd",
                    "python3 -c \"import time; time.sleep(5)\"",
                    "--allow-test-cmd",
                    "--test-timeout",
                    "1",
                ]
            )
            self.assertEqual(rc2, 0, msg=err2)
            handoff2 = (repo / "HANDOFF.md").read_text(encoding="utf-8")
            self.assertIn("TIMED OUT", handoff2)
            meta2 = sh.parse_handoff_metadata(handoff2)
            assert meta2 is not None
            self.assertTrue(meta2["test_timed_out"])

    def test_workboard_parsing_json_and_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_temp_git_repo(repo)

            wb = repo / ".agents" / "workboard"
            wb.mkdir(parents=True)
            (wb / "tasks.json").write_text(
                json.dumps(
                    {
                        "tasks": [
                            {"id": "WB-1", "status": "IN_PROGRESS", "title": "Implement rate limiter"},
                            {"id": "WB-2", "status": "READY", "title": "Add integration tests"},
                            {"id": "WB-3", "status": "DONE", "title": "Completed setup task"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            (wb / "KANBAN.md").write_text(
                "## READY\n"
                "- [ ] `MD-10`: Document rollback runbook\n"
                "## DONE\n"
                "- [ ] `MD-99`: Should be skipped under DONE\n",
                encoding="utf-8",
            )

            rc, _, err = _run_cli(["pack", "--repo", str(repo)])
            self.assertEqual(rc, 0, msg=err)
            handoff = (repo / "HANDOFF.md").read_text(encoding="utf-8")

            self.assertIn("WB-1", handoff)
            self.assertIn("Implement rate limiter", handoff)
            self.assertIn("WB-2", handoff)
            self.assertIn("MD-10", handoff)
            self.assertIn("Document rollback runbook", handoff)
            self.assertNotIn("WB-3", handoff)
            self.assertNotIn("Completed setup task", handoff)
            self.assertNotIn("MD-99", handoff)

    def test_atomic_write_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "HANDOFF.md"
            sh.atomic_write_text(target, "version 1\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "version 1\n")
            self.assertEqual(list(root.glob(".*.tmp")), [])

            # Simulate failure during os.replace -> original file preserved & temp cleaned up
            with mock.patch("session_handoff.os.replace", side_effect=OSError("disk error")):
                with self.assertRaises(OSError):
                    sh.atomic_write_text(target, "version 2\n")

            self.assertEqual(target.read_text(encoding="utf-8"), "version 1\n")
            self.assertEqual(list(root.glob(".*.tmp")), [])

    def test_non_git_directory_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "script.py").write_text("# TODO: port to async\nprint('hi')\n", encoding="utf-8")
            (workspace / ".env").write_text("TODO: SECRET_ENV_VALUE=nope\n", encoding="utf-8")

            rc_pack, out_pack, err_pack = _run_cli(["pack", "--repo", str(workspace)])
            self.assertEqual(rc_pack, 0, msg=err_pack)
            self.assertIn("non-git", out_pack)

            handoff = (workspace / "HANDOFF.md").read_text(encoding="utf-8")
            self.assertIn("Non-Git Workspace", handoff)
            self.assertIn("TODO: port to async", handoff)
            self.assertNotIn("SECRET_ENV_VALUE", handoff)

            rc_chk, out_chk, _ = _run_cli(["check", "--repo", str(workspace)])
            self.assertEqual(rc_chk, 0, msg=out_chk)
            self.assertIn("[FRESH]", out_chk)

            # Initialize git later -> check detects REPO_MODE_CHANGED
            _init_temp_git_repo(workspace)
            rc_chk2, out_chk2, _ = _run_cli(["check", "--repo", str(workspace), "--json"])
            self.assertEqual(rc_chk2, 1)
            codes = {r["code"] for r in json.loads(out_chk2)["reasons"]}
            self.assertIn("REPO_MODE_CHANGED", codes)

    def test_zero_network_imports_and_no_shell_true(self) -> None:
        src = (SCRIPTS_DIR / "session_handoff.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        forbidden_modules = {"urllib", "http", "socket", "requests", "httpx", "aiohttp", "ftplib", "smtplib"}
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertEqual(imported & forbidden_modules, set())
        self.assertNotIn("shell=True", src)


if __name__ == "__main__":
    unittest.main()
