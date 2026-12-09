"""Worktree creation boundaries, independent of capture and publication."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from core import Queue, ReviewError, require_workspace
from worktrees import add_worktree, checked_target, guard_worktree, planned_target


class WorktreeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="workspace-worktrees-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.settings = {"workspace": {"id": "example", "roots": [str(self.root)]}, "domain": "personal", "owner": "dev", "repositories": [], "destinations": {}, "state_directory": str(self.root / "state")}
        self.event = {"workspace_roots": [str(self.root)], "cwd": str(self.root)}

    def guard(self, command, **changes):
        return guard_worktree(self.settings, {**self.event, "command": command, **changes})

    def test_target_is_nested_and_path_escapes_are_rejected(self):
        self.assertEqual(planned_target(self.settings, "project", "task", str(self.root)), self.root / ".worktrees/project/task")
        for path in [str(self.root.parent / "outside"), "../outside", str(self.root) + "-sibling/task", "$HOME/worktrees/task"]:
            with self.assertRaises(ReviewError):
                checked_target(self.settings, path, str(self.root))
        external = self.root.parent / (self.root.name + "-external")
        external.mkdir()
        self.addCleanup(external.rmdir)
        (self.root / "link").symlink_to(external)
        with self.assertRaises(ReviewError):
            checked_target(self.settings, str(self.root / "link/task"))
        with self.assertRaises(ReviewError):
            planned_target(self.settings, "../escape", "task", str(self.root))

    def test_guard_catches_direct_relative_compound_and_git_c_targets(self):
        self.assertEqual(self.guard("git worktree add -b feature/test .worktrees/project/task origin/main"), {"permission": "allow"})
        self.assertEqual(self.guard("git worktree list"), {"permission": "allow"})
        self.assertEqual(self.guard("python3 -c 'print(123)'"), {"permission": "allow"})
        for command in ["git worktree add ../outside origin/main", "git status && git worktree add ../outside origin/main", "git -C .. worktree add outside origin/main", "git worktree add --unknown target", "git worktree add '$HOME/outside' origin/main"]:
            with self.assertRaises(ReviewError):
                self.guard(command)
        with self.assertRaises(ReviewError):
            self.guard("git worktree add .worktrees/project/task", workspace_roots=[str(self.root.parent)])

    def test_helper_fetches_then_creates_only_inside_workspace(self):
        source = self.root / "repo"
        source.mkdir()
        calls = []
        def execute(args, cwd=None):
            calls.append((args, cwd))
            return str(source) if "--show-toplevel" in args else ""
        with patch("worktrees.run", execute):
            target = add_worktree(self.settings, source, "project", "task", "feature/test", "main", str(self.root))
        self.assertEqual(target, str(self.root / ".worktrees/project/task"))
        self.assertEqual(calls[-2][0], ["git", "fetch", "origin", "refs/heads/main:refs/remotes/origin/main"])
        self.assertEqual(calls[-1][0], ["git", "worktree", "add", "-b", "feature/test", target, "origin/main"])
        with self.assertRaises(ReviewError):
            add_worktree(self.settings, source, "project", "task", "main", "main", str(self.root))

    def test_nested_real_worktree_is_same_workspace_but_ordinary_subfolder_is_not(self):
        source = self.root / "repo"
        source.mkdir()
        def git(*args):
            subprocess.run(["git", *args], cwd=source, check=True, capture_output=True)
        git("init", "-b", "main")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-m", "Fixture")
        nested = self.root / ".worktrees/project/task"
        nested.parent.mkdir(parents=True)
        git("worktree", "add", "-b", "feature/test", str(nested))
        require_workspace(self.settings, [str(nested)])
        child = self.root / "ordinary"
        child.mkdir()
        with self.assertRaises(ReviewError):
            require_workspace(self.settings, [str(child)])
        # Same repository/account in another workspace still cannot reuse state.
        queue = Queue(self.settings)
        self.addCleanup(queue.close)
        changed = deepcopy(self.settings)
        changed["workspace"]["id"] = "other"
        with self.assertRaises(ReviewError):
            Queue(changed)

    def test_cli_guard_denies_outside_target_without_creating_state(self):
        config = {**self.settings, "version": 1, "enabled": False}
        path = self.root / "config.json"
        path.write_text(json.dumps(config))
        event = {**self.event, "command": "git worktree add ../outside origin/main"}
        result = subprocess.run([sys.executable, str(Path(__file__).parent / "activity_review.py"), "--config", str(path), "guard-worktree"], input=json.dumps(event), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["permission"], "deny")
        self.assertFalse(Path(self.settings["state_directory"]).exists())


if __name__ == "__main__":
    unittest.main()
