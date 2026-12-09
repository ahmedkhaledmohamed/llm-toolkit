"""A different user's direct setup path, with no private bootstrap repository."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).parent / "workspace_setup.py"


class SharedSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="other-user-setup-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.profile = self.root / "local-config/personal.json"
        self.home = self.root / "new-home"
        self.install = self.root / "installation"
        self.workspace = self.root / "Alex workspace"

    def call(self, *args, expected=0):
        result = subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True,
                                env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def test_new_user_gets_a_local_git_project_without_a_preexisting_or_remote_repo(self):
        self.call("init", "--profile", str(self.profile))
        self.assertFalse(self.profile.exists())
        self.call("init", "--profile", str(self.profile), "--write")
        self.assertTrue(self.profile.exists())
        self.assertTrue((self.profile.parent / ".git").is_dir())
        remotes = subprocess.check_output(["git", "remote"], cwd=self.profile.parent, text=True).strip()
        self.assertEqual(remotes, "")
        staged = subprocess.check_output(["git", "diff", "--cached", "--name-only"], cwd=self.profile.parent, text=True)
        self.assertIn("personal.json", staged)
        self.assertIn("installer.lock.json", staged)
        self.assertTrue((self.profile.parent / "SETUP.md").exists())
        self.assertIn(".local/", (self.profile.parent / ".gitignore").read_text())
        value = json.loads(self.profile.read_text())
        self.assertEqual(value["repositories"], [])
        self.assertNotIn("default_git_identity", value)
        for action in ["plan", "apply", "apply", "doctor"]:
            args = [action, "--profile", str(self.profile), "--root", str(self.install), "--workspace-root", str(self.workspace), "--home", str(self.home)]
            if action == "apply":
                # This test checks deterministic setup rather than external app installation.
                value["executables"] = [{"name": "python3"}, {"name": "git"}]
                self.profile.write_text(json.dumps(value))
            self.call(*args)
        self.assertTrue((self.workspace / "WORKSPACE.md").exists())
        self.assertFalse((self.home / ".codex").exists())
        self.assertFalse((self.install / ".local/activity-review.json").exists())

    def test_another_users_public_preset_uses_their_identity_not_the_authors(self):
        self.call("init", "--profile", str(self.profile), "--preset", "pm", "--with-activity",
                  "--account-user", "alex-example", "--git-name", "Alex Example", "--git-email", "alex@example.invalid", "--write")
        value = json.loads(self.profile.read_text())
        self.assertEqual(value["account_user"], "alex-example")
        self.assertEqual(value["default_git_identity"]["name"], "Alex Example")
        self.assertEqual(value["activity_review"]["owner"], "alex-example")
        self.assertEqual(value["skills"][0]["prefix"], "plugin/skills/")
        self.assertNotIn("agent-skills", [repo["id"] for repo in value["repositories"]])

    def test_installs_another_users_own_pinned_repo_and_complete_skill_without_private_assets(self):
        source = self.root / "own-skill-source"
        source.mkdir()
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=source, stderr=subprocess.DEVNULL, text=True).strip()
        git("init", "-b", "main")
        git("remote", "add", "origin", "https://code.example.invalid/alex/skills")
        skill = source / "skills/example"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: example\ndescription: Fictional workflow.\n---\nUse the selected source.\n")
        (skill / "reference.txt").write_text("Keep the complete directory.\n")
        git("add", ".")
        git("-c", "user.name=Alex Example", "-c", "user.email=alex@example.invalid", "commit", "-m", "Fixture source")
        value = {"version": 1, "name": "alex", "workspace": "personal", "home_policy": "isolated", "runtime": "cursor",
                 "repositories": [{"id": "own-skills", "url": "https://code.example.invalid/alex/skills", "revision": git("rev-parse", "HEAD"), "git_identity": {"name": "Alex Example", "email": "alex@example.invalid"}}],
                 "skills": [{"repository": "own-skills", "name": "example"}], "files": [], "executables": [{"name": "git"}, {"name": "python3"}]}
        self.profile.parent.mkdir()
        self.profile.write_text(json.dumps(value))
        for action in ["apply", "apply", "doctor"]:
            self.call(action, "--profile", str(self.profile), "--root", str(self.install), "--workspace-root", str(self.workspace), "--home", str(self.home), "--source", "own-skills=" + str(source))
        self.assertTrue((self.workspace / ".cursor/skills/example/reference.txt").exists())
        identity = subprocess.check_output(["git", "config", "user.email"], cwd=self.install / "repos/own-skills", text=True).strip()
        self.assertEqual(identity, "alex@example.invalid")
        self.assertFalse((self.install / "hooks/pre-push").exists())

    def test_missing_identity_never_falls_back_to_another_person(self):
        value = {"version": 1, "name": "bad", "workspace": "personal", "home_policy": "isolated", "runtime": "cursor", "repositories": [{"id": "source", "url": "https://code.example.invalid/alex/project", "revision": "a" * 40}], "skills": [], "files": [], "executables": []}
        self.profile.parent.mkdir()
        self.profile.write_text(json.dumps(value))
        result = self.call("plan", "--profile", str(self.profile), "--root", str(self.install), "--workspace-root", str(self.workspace), expected=2)
        self.assertIn("identity must be explicit", result.stderr)
        self.assertFalse(self.install.exists())

    def test_explicit_project_supports_optional_remote_without_push_or_commit(self):
        project = self.root / "my-agent-setup"
        self.call("init", "--project", str(project), "--remote", "https://code.example.invalid/alex/setup", "--write")
        self.assertTrue((project / "profiles/personal.json").exists())
        origin = subprocess.check_output(["git", "remote", "get-url", "origin"], cwd=project, text=True).strip()
        self.assertEqual(origin, "https://code.example.invalid/alex/setup")
        head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=project, capture_output=True)
        self.assertNotEqual(head.returncode, 0)

    def test_existing_project_keeps_branch_remote_and_staging(self):
        project = self.root / "existing-setup"
        project.mkdir()
        subprocess.run(["git", "init", "-b", "existing"], cwd=project, check=True, capture_output=True)
        subprocess.run(["git", "remote", "add", "origin", "https://code.example.invalid/alex/existing"], cwd=project, check=True)
        (project / "keep.txt").write_text("Existing file")
        self.call("init", "--project", str(project), "--write")
        branch = subprocess.check_output(["git", "symbolic-ref", "--short", "HEAD"], cwd=project, text=True).strip()
        self.assertEqual(branch, "existing")
        self.assertEqual(subprocess.check_output(["git", "diff", "--cached", "--name-only"], cwd=project, text=True), "")
        self.assertEqual((project / "keep.txt").read_text(), "Existing file")


if __name__ == "__main__":
    unittest.main()
