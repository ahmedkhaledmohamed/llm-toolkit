"""Runtime-contract, workspace isolation and artifact receipt integration checks."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from capture import artifact_review, artifact_url, consume, hook_preview, session_context
from core import Queue, ReviewError
from settings import load
from setup_activity_review import install_hooks
from worktrees import add_worktree


DOC_ID = "DocumentFixture123456789"
DOC = "https://docs.google.com/document/d/" + DOC_ID + "/edit"
PR = "https://code.example.invalid/dev/repo/pull/17"
WRITE = "mcp__workspace__execute_write"
READ = "mcp__workspace__execute_read"


class RuntimeCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.work, self.personal = self.root / "work", self.root / "personal"
        self.work.mkdir()
        self.personal.mkdir()
        self.config = self.root / "config.json"
        self.value = {"version": 1, "enabled": True, "domain": "work", "owner": "dev",
                      "workspace": {"id": "work", "roots": [str(self.work)]},
                      "source_hosts": ["code.example.invalid"], "state_directory": str(self.root / "state"),
                      "repositories": [], "destinations": {}, "schedule": {"enabled": False},
                      "artifact_sources": [{"kind": "google-doc", "domain": "work", "account": "dev@company.example",
                                            "hosts": ["docs.google.com"], "mcp_tools": [WRITE]},
                                           {"kind": "web", "domain": "work", "account": "dev@company.example",
                                            "hosts": ["hub.company.example"], "mcp_tools": []}]}

    def settings(self):
        self.config.write_text(json.dumps(self.value))
        return load(self.config)

    def queue(self):
        q = Queue(self.settings())
        self.addCleanup(q.close)
        return q

    def mcp(self, operation="gdocs.update_document", response=None, runtime="codex", **changes):
        arguments = {"name": operation, "args": {"document_id": DOC_ID, "edits": [{"find": "SECRET_EDIT_BODY"}]}}
        response = response if response is not None else {"documentId": DOC_ID, "status": "complete", "editResults": [{"status": "applied"}]}
        if runtime == "codex":
            value = {"hook_event_name": "PostToolUse", "cwd": str(self.work), "tool_name": READ if operation == "gmail.get_profile" else WRITE,
                     "tool_input": arguments, "tool_response": {"content": [{"type": "text", "text": json.dumps(response)}]},
                     "tool_use_id": "SECRET_TOOL_IDENTIFIER", "session_id": "SECRET_SESSION", "transcript_path": "/NEVER_READ_TRANSCRIPT"}
        else:
            value = {"hook_event_name": "afterMCPExecution", "workspace_roots": [str(self.work)], "mcp_server_name": "workspace",
                     "tool_name": "execute_read" if operation == "gmail.get_profile" else "execute_write",
                     "tool_input": json.dumps(arguments), "result_json": json.dumps({"structuredContent": response})}
        return {**value, **changes}

    def identify(self, runtime="codex", email="dev@company.example"):
        consume(self.settings(), self.mcp("gmail.get_profile", {"email": email}, runtime), runtime)

    def cli(self, *args, event=None):
        self.settings()
        return subprocess.run([sys.executable, str(Path(__file__).with_name("activity_review.py")), "--config", str(self.config), *args],
                              input=json.dumps(event) if isinstance(event, dict) else event, capture_output=True, text=True)

    def test_codex_document_receipt_requires_recent_same_connection_identity(self):
        settings = self.settings()
        consume(settings, self.mcp(), "codex")
        q = self.queue()
        self.assertEqual(artifact_review(q), [])
        self.assertIn("identity missing", q.meta("hook-health:codex")["last_reason"])
        self.identify()
        consume(settings, self.mcp(), "codex")
        self.assertEqual(artifact_review(q)[0]["url"], DOC)
        self.assertIn("review source", artifact_review(q)[0]["verification"])
        with q.db:
            q.set_meta("artifact-identity:" + READ, {"account": "dev@company.example", "at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()})
        consume(settings, self.mcp(tool_use_id="ANOTHER_ID"), "codex")
        self.assertEqual(artifact_review(q)[0]["observations"], 1)

    def test_wrong_or_failed_identity_invalidates_previous_receipt(self):
        self.identify()
        self.identify(email="personal@example.invalid")
        consume(self.settings(), self.mcp(), "codex")
        q = self.queue()
        self.assertEqual(artifact_review(q), [])
        self.identify()
        consume(self.settings(), self.mcp("gmail.get_profile", tool_name=READ, tool_response={"isError": True}), "codex")
        consume(self.settings(), self.mcp(), "codex")
        self.assertEqual(artifact_review(q), [])

    def test_cursor_mcp_contract_and_no_raw_payload_persistence(self):
        self.identify("cursor")
        with patch("subprocess.run", side_effect=AssertionError("Capture must not execute network/tools")):
            consume(self.settings(), self.mcp(runtime="cursor"), "cursor")
        q = self.queue()
        items = artifact_review(q)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["actions"], ["updated"])
        contents = "\n".join(q.db.iterdump())
        for secret in ["SECRET_EDIT_BODY", "SECRET_TOOL_IDENTIFIER", "SECRET_SESSION", "NEVER_READ_TRANSCRIPT", "tool_response"]:
            self.assertNotIn(secret, contents)

    def test_duplicates_and_distinct_writes_aggregate_without_overcount(self):
        self.identify()
        consume(self.settings(), self.mcp(), "codex")
        q = self.queue()
        observed = artifact_review(q)[0]["last_observed"]
        consume(self.settings(), self.mcp(), "codex")
        self.assertEqual(artifact_review(q)[0]["observations"], 1)
        self.assertNotEqual(artifact_review(q)[0]["last_observed"], observed)
        consume(self.settings(), self.mcp(tool_use_id="SECOND_EVENT"), "codex")
        self.assertEqual(len(artifact_review(q)), 1)
        self.assertEqual(artifact_review(q)[0]["observations"], 2)

    def test_partial_failed_noop_read_and_mismatched_document_are_excluded(self):
        self.identify()
        for response in [{"documentId": DOC_ID, "status": "partial", "editResults": [{"status": "applied"}]},
                         {"documentId": DOC_ID, "status": "complete", "editResults": [{"status": "no_match"}]},
                         {"documentId": "SomeOtherDocument98765", "status": "complete", "editResults": [{"status": "applied"}]}]:
            consume(self.settings(), self.mcp(response=response), "codex")
        consume(self.settings(), self.mcp(tool_response={"isError": True}), "codex")
        consume(self.settings(), self.mcp("gdocs.get_document"), "codex")
        self.assertEqual(artifact_review(self.queue()), [])

    def test_no_cross_workspace_state_identity_or_health_writes(self):
        for event in [self.mcp(cwd=str(self.personal)), self.mcp(runtime="cursor", workspace_roots=[str(self.personal)]),
                      self.mcp(runtime="cursor", workspace_roots=[str(self.work), str(self.personal)])]:
            runtime = "codex" if "cwd" in event else "cursor"
            with self.assertRaises(ReviewError):
                consume(self.settings(), event, runtime)
            self.assertFalse((self.root / "state").exists())

    def test_codex_pr_capture_including_merge_without_output_url(self):
        command = " ".join(["gh", "pr", "merge", "17", "--repo", "code.example.invalid/dev/repo"])
        event = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "cwd": str(self.work),
                 "tool_input": {"command": command}, "tool_response": {"exit_code": 0, "output": ""}}
        consume(self.settings(), event, "codex")
        q = self.queue()
        self.assertEqual(q.db.execute("SELECT url FROM events").fetchone()[0], PR)
        self.assertIsNone(q.db.execute("SELECT payload FROM events").fetchone()[0])
        event["tool_response"]["exit_code"] = 1
        event["tool_input"]["command"] = command.replace("17", "18")
        consume(self.settings(), event, "codex")
        self.assertEqual(q.db.execute("SELECT count(*) FROM events").fetchone()[0], 1)

    def test_cursor_merge_explicit_url_and_ordinary_shell_health(self):
        event = {"hook_event_name": "afterShellExecution", "workspace_roots": [str(self.work)],
                 "command": " ".join(["gh", "pr", "merge", PR]), "output": ""}
        consume(self.settings(), event, "cursor")
        q = self.queue()
        self.assertEqual(q.db.execute("SELECT url FROM events").fetchone()[0], PR)
        event["command"] = "git status"
        consume(self.settings(), event, "cursor")
        self.assertEqual(q.meta("hook-health:cursor")["received"], 2)
        self.assertEqual(q.meta("hook-health:cursor")["accepted"], 1)
        self.assertEqual(sum(q.meta("hook-health:cursor")["reasons"].values()), 2)

    def test_status_reads_existing_state_without_migration_or_provider(self):
        self.identify()
        database = self.root / "state/queue.sqlite"
        before = database.read_bytes()
        result = self.cli("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["hook_health"]["codex"]["received"], 1)
        self.assertEqual(report["artifact_outcomes"], 0)
        self.assertEqual(database.read_bytes(), before)
        readonly = Queue(self.settings(), read_only=True)
        self.addCleanup(readonly.close)
        with self.assertRaises(sqlite3.OperationalError):
            readonly.db.execute("CREATE TABLE forbidden_write(value)")

    def test_status_does_not_initialize_missing_state(self):
        result = self.cli("status")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not initialized", result.stderr)
        self.assertFalse((self.root / "state").exists())

    def test_status_refuses_wrong_identity_and_does_not_migrate_old_schema(self):
        q = self.queue()
        q.close()
        database = self.root / "state/queue.sqlite"
        with sqlite3.connect(database) as db:
            db.execute("DROP TABLE artifact_events")
        before = database.read_bytes()
        self.assertEqual(self.cli("status").returncode, 1)
        self.assertEqual(database.read_bytes(), before)
        self.value["owner"] = "other-user"
        result = self.cli("status")
        self.assertEqual(result.returncode, 1)
        self.assertIn("another workspace", result.stderr)

    def test_cli_document_and_browser_handoff_are_observed_not_approved(self):
        args = ["record-outcome", "--kind", "web", "--url", "https://hub.company.example/#topics/TOPIC-1?ignored", "--account", "dev@company.example",
                "--action", "updated", "--receipt", "browser-readback-one", "--workspace-root", str(self.work)]
        args[args.index("--url") + 1] = "https://hub.company.example/?token=SECRET_TOKEN#topics/TOPIC-1"
        for _ in range(2):
            result = self.cli(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("review")
        item = json.loads(result.stdout)["artifact_outcomes"][0]
        self.assertEqual(item["url"], "https://hub.company.example/#topics/TOPIC-1")
        self.assertEqual(item["observations"], 1)
        self.assertNotIn("SECRET_TOKEN", result.stdout)
        self.assertEqual(json.loads(result.stdout)["proposals"], [])

    def test_disabled_malformed_cli_and_cross_account_bindings(self):
        self.value["enabled"] = False
        result = self.cli("hook", "--runtime", "codex", event=self.mcp())
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {})
        self.assertFalse((self.root / "state").exists())
        self.value["enabled"] = True
        result = self.cli("hook", "--runtime", "codex", event="malformed")
        self.assertEqual(json.loads(result.stdout), {})
        self.assertFalse((self.root / "state").exists())
        self.value["artifact_sources"][0]["domain"] = "personal"
        with self.assertRaises(ReviewError):
            self.settings()
        with self.assertRaises(ReviewError):
            artifact_url("google-doc", "https://docs.google.com.evil.invalid/document/d/" + DOC_ID)

    def test_hook_previews_use_native_contracts_and_preserve_ordered_identity(self):
        codex = hook_preview(self.settings(), "codex")
        self.assertNotIn("version", codex)
        self.assertEqual(codex["hooks"]["PostToolUse"][0]["matcher"], "^Bash$")
        self.assertTrue(codex["hooks"]["PostToolUse"][0]["hooks"][0]["async"])
        self.assertNotIn("async", codex["hooks"]["PostToolUse"][1]["hooks"][0])
        self.assertIn(READ, codex["hooks"]["PostToolUse"][1]["matcher"])
        cursor = hook_preview(self.settings(), "cursor")
        self.assertIn("afterMCPExecution", cursor["hooks"])
        self.assertFalse(cursor["hooks"]["afterMCPExecution"][0]["failClosed"])

    def test_additive_hook_install_preserves_existing_gates_and_requires_trust(self):
        path = self.work / ".codex/hooks.json"
        path.parent.mkdir()
        gate = {"matcher": "Bash", "hooks": [{"type": "command", "command": "existing-gate"}]}
        path.write_text(json.dumps({"hooks": {"PreToolUse": [gate]}}))
        self.settings()
        args = argparse.Namespace(config=str(self.config), workspace_root=str(self.work), runtime="codex", apply=False)
        report = install_hooks(args)
        self.assertIn("Review", report["trust"])
        self.assertEqual(json.loads(path.read_text())["hooks"], {"PreToolUse": [gate]})
        args.apply = True
        install_hooks(args)
        first = path.read_bytes()
        install_hooks(args)
        self.assertEqual(path.read_bytes(), first)
        self.assertEqual(json.loads(first)["hooks"]["PreToolUse"], [gate])
        self.assertTrue(list((self.root / "state/hook-backups").glob("codex-*.json")))
        self.assertEqual((self.root / "state").stat().st_mode & 0o777, 0o700)

    def test_startup_handoff_is_scoped_and_never_claims_native_delivery(self):
        event = {"hook_event_name": "SessionStart", "cwd": str(self.work), "prompt": "SECRET_PROMPT"}
        context = session_context(self.settings(), event, "codex")
        text = context["hookSpecificOutput"]["additionalContext"]
        self.assertIn("record-outcome", text)
        self.assertIn("configuration alone is not proof", text)
        self.assertNotIn("SECRET_PROMPT", text)
        event["cwd"] = str(self.personal)
        with self.assertRaises(ReviewError):
            session_context(self.settings(), event, "codex")

    def test_real_nested_worktree_install_is_ignored_and_keeps_main_unchanged(self):
        source = self.root / "source"
        source.mkdir()
        def git(*args, cwd=source):
            return subprocess.check_output(["git", *args], cwd=cwd, stderr=subprocess.DEVNULL).decode().strip()
        git("init", "-b", "main")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-m", "Fixture")
        tree = self.work / ".worktrees/project/task"
        tree.parent.mkdir(parents=True)
        git("worktree", "add", "-b", "feature/test", str(tree))
        self.settings()
        for runtime in ["cursor", "codex"]:
            install_hooks(argparse.Namespace(config=str(self.config), workspace_root=str(tree), runtime=runtime, apply=True))
            self.assertTrue((tree / (".cursor" if runtime == "cursor" else ".codex") / "hooks.json").is_file())
        self.assertEqual(git("status", "--porcelain", cwd=tree), "")
        self.assertEqual(git("status", "--porcelain"), "")
        consume(self.settings(), self.mcp(cwd=str(tree)), "codex")
        self.assertEqual(self.queue().meta("hook-health:codex")["received"], 1)

    def test_tracked_project_hooks_are_refused_without_changes(self):
        subprocess.run(["git", "init", "-b", "main"], cwd=self.work, capture_output=True, check=True)
        path = self.work / ".cursor/hooks.json"
        path.parent.mkdir()
        original = '{"version":1,"hooks":{}}'
        path.write_text(original)
        subprocess.run(["git", "add", ".cursor/hooks.json"], cwd=self.work, check=True, capture_output=True)
        self.settings()
        args = argparse.Namespace(config=str(self.config), workspace_root=str(self.work), runtime="cursor", apply=True)
        with self.assertRaises(ReviewError):
            install_hooks(args)
        self.assertEqual(path.read_text(), original)

    def test_helper_opt_in_prepares_both_worktree_hook_files_without_source_edits(self):
        source = self.root / "origin"
        source.mkdir()
        for arguments in [["init", "-b", "main"],
                          ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-m", "Fixture"],
                          ["remote", "add", "origin", str(source)]]:
            subprocess.run(["git", *arguments], cwd=source, check=True, capture_output=True)
        self.value["capture_runtimes"] = ["cursor", "codex"]
        tree = Path(add_worktree(self.settings(), str(source), "fixture", "capture", "feature/capture", "main", str(self.work)))
        self.assertTrue((tree / ".cursor/hooks.json").is_file())
        self.assertTrue((tree / ".codex/hooks.json").is_file())
        status = subprocess.check_output(["git", "status", "--porcelain"], cwd=tree).decode()
        self.assertEqual(status, "")
        codex = json.loads((tree / ".codex/hooks.json").read_text())
        self.assertNotIn("state", codex["hooks"])

    def test_codex_bind_produces_codex_preview_not_cursor_envelope(self):
        config = self.root / "binding/config.json"
        args = [sys.executable, str(Path(__file__).with_name("setup_activity_review.py")), "bind", "--workspace-root", str(self.work),
                "--workspace-id", "work", "--domain", "work", "--owner", "dev", "--source-host", "code.example.invalid",
                "--config", str(config), "--state-directory", str(self.root / "binding-state"), "--runtime", "codex", "--apply"]
        r = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        preview = json.loads((config.parent / "codex-hooks.preview.json").read_text())
        self.assertIn("PostToolUse", preview["hooks"])
        self.assertFalse((config.parent / "cursor-hooks.preview.json").exists())
        self.assertFalse((self.work / ".codex/hooks.json").exists())

    def test_hook_database_contention_fails_open_with_bounded_wait(self):
        q = self.queue()
        q.db.execute("BEGIN IMMEDIATE")
        try:
            started = time.monotonic()
            result = self.cli("hook", "--runtime", "codex", event=self.mcp())
            elapsed = time.monotonic() - started
        finally:
            q.db.rollback()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {})
        self.assertLess(elapsed, 4)
        self.assertEqual(artifact_review(q), [])

    def test_explicit_subfolder_workspace_uses_repository_relative_git_exclusion(self):
        subprocess.run(["git", "init", "-b", "main"], cwd=self.work, check=True, capture_output=True)
        folder = self.work / "nested-root"
        folder.mkdir()
        self.value["workspace"]["roots"] = [str(folder)]
        self.settings()
        install_hooks(argparse.Namespace(config=str(self.config), workspace_root=str(folder), runtime="cursor", apply=True))
        ignored = subprocess.run(["git", "check-ignore", "nested-root/.cursor/hooks.json"], cwd=self.work, capture_output=True)
        self.assertEqual(ignored.returncode, 0)
        self.assertEqual(subprocess.check_output(["git", "status", "--porcelain"], cwd=self.work).decode(), "")


if __name__ == "__main__":
    unittest.main()
