"""Offline boundary and end-to-end checks; no external source or destination writes."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from activity_review import due, tick
from core import Queue, ReviewError, require_workspace, source_version
from proposals import apply, approve, export_work, propose
from settings import load
from sources import GitHub, hook_urls, reconcile


URL = "https://code.example.invalid/dev/project/pull/7"
KEY = "code.example.invalid/dev/project"


def payload(**changes):
    return {"url": URL, "repository": KEY, "number": 7, "title": "Example change", "head": "a" * 40,
            "state": "open", "draft": False, "updated_at": "2026-12-08T20:00:00Z", **changes}


class Provider:
    def __init__(self, value=None, fail=False):
        self.value, self.fail = value or payload(), fail

    def pull(self, url):
        if self.fail:
            raise ReviewError("Fixture unavailable")
        return self.value

    def changed(self, source, since):
        return [self.pull(URL)]


class ActivityReviewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="activity-review-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.config = {"version": 1, "enabled": True, "domain": "personal", "owner": "dev",
                       "state_directory": str(self.root / "private"),
                       "workspace": {"id": "example-workspace", "roots": [str(self.root)]}, "source_hosts": [],
                       "repositories": [{"url": "https://code.example.invalid/dev/project", "domain": "personal", "destinations": []}],
                       "destinations": {}, "schedule": {"enabled": True, "timezone": "America/Toronto", "time": "16:30"}}

    def settings(self):
        path = self.root / "settings.json"
        path.write_text(json.dumps(self.config))
        return load(path)

    def queue(self):
        queue = Queue(self.settings())
        self.addCleanup(queue.close)
        queue.observe(URL, [str(self.root)])
        return queue

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.root / "repo", check=True, capture_output=True, text=True).stdout.strip()

    def markdown(self, public=False, feature=True):
        repo = self.root / "repo"
        repo.mkdir()
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("remote", "add", "origin", "https://code.example.invalid/dev/project")
        (repo / "notes.md").write_text("Existing decision.\n")
        self.git("add", "notes.md")
        self.git("commit", "-m", "Fixture")
        target = self.root / "feature" if feature else repo
        if feature:
            self.git("worktree", "add", "-b", "review-fixture", str(target))
        self.config["destinations"]["notes"] = {"kind": "markdown", "domain": "personal", "visibility": "public" if public else "personal-private",
                                                 "account": "dev", "root": str(target), "path": "notes.md", "repository": "https://code.example.invalid/dev/project"}
        self.config["repositories"][0]["destinations"] = ["notes"]
        return target / "notes.md"

    def test_config_rejects_cross_domain_public_work_and_traversal(self):
        for mutate in [lambda c: c["repositories"][0].update(domain="work"),
                       lambda c: c.update(state_directory=str(self.root / ".." / "unsafe"))]:
            before = deepcopy(self.config)
            mutate(self.config)
            with self.assertRaises(ReviewError):
                self.settings()
            self.config = before
        self.markdown(public=True)
        self.config["domain"] = self.config["repositories"][0]["domain"] = self.config["destinations"]["notes"]["domain"] = "work"
        with self.assertRaises(ReviewError):
            self.settings()

    def test_state_identity_permissions_and_allowlist(self):
        queue = self.queue()
        self.assertEqual(queue.root.stat().st_mode & 0o777, 0o700)
        self.assertEqual((queue.root / "queue.sqlite").stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ReviewError):
            queue.observe("https://code.example.invalid/other/project/pull/7", [str(self.root)])
        self.config["owner"] = "another"
        with self.assertRaises(ReviewError):
            Queue(self.settings())
        self.config["state_directory"] = str(self.root / "linked")
        (self.root / "linked").symlink_to(queue.root)
        with self.assertRaises(ReviewError):
            Queue(self.settings())

    def test_hook_is_partial_success_only_and_capture_deduplicates(self):
        command = " ".join(["gh", "pr", "create"])
        event = {"hook_event_name": "afterShellExecution", "workspace_roots": [str(self.root)], "command": command, "output": URL, "exit_code": 0}
        self.assertEqual(hook_urls(event), [URL])
        queue = self.queue()
        identifier = queue.observe(URL, [str(self.root)])
        self.assertEqual(identifier, queue.observe(URL, [str(self.root)]))
        self.assertEqual(queue.db.execute("SELECT count(*) FROM events").fetchone()[0], 1)
        self.assertIsNone(queue.db.execute("SELECT payload FROM events").fetchone()[0])
        event["exit_code"] = 1
        self.assertEqual(hook_urls(event), [])
        event["exit_code"] = 0
        event["command"] += "; unsafe"
        self.assertEqual(hook_urls(event), [])

    def test_account_verification_precedes_fixed_get_requests(self):
        calls = []
        def execute(args):
            calls.append(args)
            if args[-1] == ".login":
                return "wrong-user"
            raise AssertionError("Must not read source after identity mismatch")
        with self.assertRaises(ReviewError):
            GitHub(self.settings(), execute).pull(URL)
        self.assertEqual(len(calls), 1)

    def test_reconcile_failure_preserves_watermark_and_evidence(self):
        queue = self.queue()
        self.assertEqual(reconcile(queue, Provider())[0]["status"], "ok")
        before = queue.event(queue.db.execute("SELECT id FROM events").fetchone()[0])["payload"]
        self.assertEqual(reconcile(queue, Provider(fail=True))[0]["status"], "failed")
        self.assertEqual(queue.event(queue.db.execute("SELECT id FROM events").fetchone()[0])["payload"], before)
        self.assertIsNone(queue.meta("watermark:" + KEY))
        self.assertEqual(queue.db.execute("SELECT count(*) FROM events").fetchone()[0], 1)

    def test_exact_approval_then_local_feature_apply_and_no_retry(self):
        path = self.markdown()
        queue = self.queue()
        event = queue.record(payload())
        identifier = propose(queue, event, "notes")
        row = queue.proposal(identifier)
        with self.assertRaises(ReviewError):
            apply(queue, identifier, row["version"], Provider())
        approve(queue, identifier, row["version"])
        apply(queue, identifier, row["version"], Provider(payload(updated_at="2026-12-08T21:00:00Z")))
        self.assertIn("PR open", path.read_text())
        self.assertEqual(queue.proposal(identifier)["status"], "applied")
        self.assertEqual(propose(queue, event, "notes"), identifier)
        with self.assertRaises(ReviewError):
            apply(queue, identifier, row["version"], Provider())
        self.assertEqual(self.git("status", "--short", cwd=path.parent), "M notes.md")

    def test_source_target_and_mapping_changes_invalidate_approval(self):
        path = self.markdown()
        queue = self.queue()
        event = queue.record(payload())
        identifier = propose(queue, event, "notes")
        row = queue.proposal(identifier)
        approve(queue, identifier, row["version"])
        with self.assertRaises(ReviewError):
            apply(queue, identifier, row["version"], Provider(payload(head="d" * 40)))
        self.assertEqual(queue.proposal(identifier)["status"], "stale")
        identifier = propose(queue, event, "notes")
        row = queue.proposal(identifier)
        approve(queue, identifier, row["version"])
        path.write_text("Concurrent decision")
        with self.assertRaises(ReviewError):
            apply(queue, identifier, row["version"], Provider(payload(head="d" * 40)))
        self.assertEqual(path.read_text(), "Concurrent decision")

    def test_custom_drafts_survive_daily_preparation_but_edits_reset_approval(self):
        self.markdown()
        queue = self.queue()
        event = queue.record(payload())
        identifier = propose(queue, event, "notes", "My custom complete notes")
        row = queue.proposal(identifier)
        approve(queue, identifier, row["version"])
        propose(queue, event, "notes")
        self.assertEqual(queue.proposal(identifier)["version"], row["version"])
        self.assertEqual(queue.proposal(identifier)["status"], "approved")
        propose(queue, event, "notes", "Updated complete notes")
        self.assertEqual(queue.proposal(identifier)["status"], "pending")
        self.assertNotEqual(queue.proposal(identifier)["version"], row["version"])

    def test_main_worktree_and_public_export_require_review(self):
        path = self.markdown(public=True, feature=False)
        queue = self.queue()
        identifier = propose(queue, queue.record(payload()), "notes")
        row = queue.proposal(identifier)
        with self.assertRaises(ReviewError):
            approve(queue, identifier, row["version"])
        approve(queue, identifier, row["version"], public_reviewed=True)
        with self.assertRaises(ReviewError):
            apply(queue, identifier, row["version"], Provider())
        self.assertEqual(path.read_text(), "Existing decision.\n")
        with self.assertRaises(ReviewError):
            export_work(queue)

    def test_schedule_dst_weekdays_window_and_daily_claim(self):
        settings = self.settings()
        for stamp in ["2026-07-06T20:30:00+00:00", "2026-12-08T21:44:00+00:00"]:
            self.assertTrue(due(settings, datetime.fromisoformat(stamp)))
        for stamp in ["2026-12-08T21:45:00+00:00", "2026-12-12T21:30:00+00:00"]:
            self.assertIsNone(due(settings, datetime.fromisoformat(stamp)))
        queue = self.queue()
        instant = datetime.fromisoformat("2026-12-08T21:30:00+00:00")
        self.assertEqual(tick(queue, Provider(), instant)["unmapped"], 1)
        self.assertEqual(tick(queue, Provider(fail=True), instant)["status"], "not due")

    def test_timestamp_noise_does_not_change_source_facts(self):
        self.assertEqual(source_version(payload()), source_version(payload(updated_at="2026-12-09T01:00:00Z")))

    def test_disabled_cli_does_not_create_state_or_contact_sources(self):
        self.config["enabled"] = False
        settings = self.settings()
        result = subprocess.run([sys.executable, str(Path(__file__).parent / "activity_review.py"), "--config", settings["config_path"], "reconcile"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["status"], "disabled")
        self.assertFalse(Path(settings["state_directory"]).exists())

    def test_work_export_contains_only_explicit_topic_proposals(self):
        self.config["domain"] = self.config["repositories"][0]["domain"] = "work"
        self.config["workhub_owner"] = "dev@example.invalid"
        self.config["destinations"] = {"topic": {"kind": "workhub-topic", "domain": "work", "visibility": "work-private", "account": "dev", "topic_id": "TOPIC-1"}}
        self.config["repositories"][0]["destinations"] = ["topic"]
        queue = self.queue()
        propose(queue, queue.record(payload()), "topic")
        packet = export_work(queue)
        self.assertEqual(packet["owner"], "dev@example.invalid")
        self.assertEqual(packet["proposals"][0]["topicId"], "TOPIC-1")
        self.assertNotIn(str(self.root), json.dumps(packet))

    def test_unmapped_work_events_export_for_destination_selection_without_paths(self):
        self.config["domain"] = self.config["repositories"][0]["domain"] = "work"
        self.config["workhub_owner"] = "dev@example.invalid"
        queue = self.queue()
        self.assertEqual(export_work(queue)["proposals"], [])  # Unverified URL only.
        queue.record(payload())
        packet = export_work(queue)
        self.assertEqual(packet["workspace"], "example-workspace")
        self.assertIsNone(packet["proposals"][0]["topicId"])
        self.assertNotIn(str(self.root), json.dumps(packet))

    def test_reconciliation_reads_only_captured_prs_without_search(self):
        queue = self.queue()
        calls = []
        def execute(args):
            calls.append(args)
            if args[-1] == ".login":
                return "dev"
            self.assertIn("GET", args)
            self.assertEqual(args[-1], "repos/dev/project/pulls/7")
            return json.dumps({"html_url": URL, "user": {"login": "dev"}, "head": {"sha": "a" * 40}, "title": "Example change", "state": "open", "updated_at": "2026-12-08T20:00:00Z"})
        provider = GitHub(queue.settings, execute)
        self.assertEqual(reconcile(queue, provider)[0]["checked"], 1)
        self.assertEqual(len(calls), 2)
        empty = deepcopy(queue.settings)
        empty["state_directory"] = str(self.root / "empty")
        other = Queue(empty)
        self.addCleanup(other.close)
        calls.clear()
        self.assertEqual(reconcile(other, provider), [])
        self.assertEqual(calls, [])

    def test_exact_workspace_roots_required_even_for_same_source_account(self):
        settings = self.settings()
        other = self.root / "other"
        other.mkdir()
        for roots in [None, [], [str(other)], [str(self.root), str(other)], [str(self.root), str(self.root)], [str(self.root) + "-sibling"]]:
            with self.assertRaises((ReviewError, OSError)):
                require_workspace(settings, roots)
        require_workspace(settings, [str(self.root)])
        queue = self.queue()
        changed = deepcopy(settings)
        changed["workspace"] = {"id": "other-workspace", "roots": [str(other)]}
        with self.assertRaises(ReviewError):
            Queue(changed)
        with self.assertRaises(ReviewError):
            queue.observe(URL, [str(other)])

    def test_known_host_sources_need_no_repository_to_document_mapping(self):
        self.config["source_hosts"] = ["code.example.invalid"]
        self.config["repositories"] = []
        queue = self.queue()
        identifier = queue.record(payload())
        self.assertEqual(queue.event(identifier)["repository"], KEY)
        with self.assertRaises(ReviewError):
            queue.observe("https://other.example.invalid/dev/project/pull/7", [str(self.root)])
        with self.assertRaises(ReviewError):
            propose(queue, identifier, "unknown")

    def test_refresh_cannot_introduce_unobserved_prs(self):
        queue = self.queue()
        with self.assertRaises(ReviewError):
            queue.record(payload(url=URL.replace("/7", "/8"), number=8))

    def test_cursor_success_envelope_and_malformed_output(self):
        command = " ".join(["gh", "pr", "create"])
        event = {"hook_event_name": "postToolUse", "tool_name": "Shell", "tool_input": {"command": command},
                 "tool_output": json.dumps({"exitCode": 0, "stdout": URL})}
        self.assertEqual(hook_urls(event), [URL])
        event["tool_output"] = "unstructured output " + URL
        self.assertEqual(hook_urls(event), [])
        event["tool_name"] = "MCP:example"
        self.assertEqual(hook_urls(event), [])

    def test_wrong_workspace_hook_creates_no_queue_and_fails_open(self):
        settings = self.settings()
        event = {"hook_event_name": "afterShellExecution", "workspace_roots": [str(self.root.parent)],
                 "command": " ".join(["gh", "pr", "create"]), "output": URL}
        result = subprocess.run([sys.executable, str(Path(__file__).parent / "activity_review.py"), "--config", settings["config_path"], "hook"], input=json.dumps(event), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {})
        self.assertFalse(Path(settings["state_directory"]).exists())


if __name__ == "__main__":
    unittest.main()
