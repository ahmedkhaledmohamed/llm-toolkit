"""Portable snapshot/install rehearsal with fictional sources and no live accounts."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

from core import ReviewError
from setup_activity_review import ENGINE, bundle, install, verified_bundle


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="activity-porting-", dir="/private/tmp" if Path("/private/tmp").exists() else None)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "fictional-source"
        directory = self.source / "tools/activity-review"
        directory.mkdir(parents=True)
        for name in ENGINE:
            shutil.copyfile(Path(__file__).parent / name, directory / name)
        skill = self.source / "skills/activity-review"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: activity-review\ndescription: Fictional fixture.\n---\nReview exact diffs before applying.\n")
        (skill / "references").mkdir()
        (skill / "references/example.md").write_text("A complete fixture resource.\n")
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.source, stderr=subprocess.DEVNULL).decode().strip()
        git("init", "-b", "main")
        git("remote", "add", "origin", "https://code.example.invalid/example/portable-tools")
        git("add", ".")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "Fixture candidate source")
        self.revision = git("rev-parse", "HEAD")
        self.export = self.root / "bundle"
        self.args = argparse.Namespace(source=self.source, revision=self.revision, output=self.export,
                                       skill_source=self.source, skill_revision=self.revision, apply=True)
        self.report = bundle(self.args)
        self.installation = self.root / "new environment's tools"

    def installer(self, apply=True):
        return argparse.Namespace(bundle=self.export, checksum=self.report["bundle_checksum"], destination=self.installation, apply=apply)

    def test_pinned_export_ignores_dirty_source_and_preserves_complete_skill(self):
        (self.source / "tools/activity-review/core.py").write_text("Unreviewed local edit")
        self.assertNotEqual((self.export / "core.py").read_text(), "Unreviewed local edit")
        manifest = json.loads((self.export / "bundle.json").read_text())
        self.assertEqual(manifest["sources"]["engine"]["revision"], self.revision)
        self.assertIn("skill/activity-review/references/example.md", manifest["files"])
        self.assertEqual(bundle(self.args)["new_files"], [])

    def test_preview_repeatability_and_conflicts_preserve_existing_files(self):
        self.assertEqual(install(self.installer(False))["status"], "preview")
        self.assertFalse(self.installation.exists())
        install(self.installer())
        self.assertEqual(install(self.installer())["new_files"], [])
        original = (self.installation / "core.py").read_bytes()
        (self.installation / "settings.py").write_text("Keep my customization")
        with self.assertRaises(ReviewError):
            install(self.installer())
        self.assertEqual((self.installation / "settings.py").read_text(), "Keep my customization")
        self.assertEqual((self.installation / "core.py").read_bytes(), original)

    def test_checksum_tampering_paths_and_symlinks_are_refused(self):
        with self.assertRaises(ReviewError):
            verified_bundle(self.export, "0" * 64)
        target = self.export / "core.py"
        content = target.read_bytes()
        target.write_bytes(content + b"\n# drift\n")
        with self.assertRaises(ReviewError):
            install(self.installer())
        self.assertFalse(self.installation.exists())
        target.write_bytes(content)
        target.unlink()
        target.symlink_to(self.source / "tools/activity-review/core.py")
        with self.assertRaises(ReviewError):
            install(self.installer())
        target.unlink()
        target.write_bytes(content)
        path = self.export / "bundle.json"
        value = json.loads(path.read_text())
        value["files"]["../escape"] = hashlib.sha256(b"escape").hexdigest()
        path.write_text(json.dumps(value))
        with self.assertRaises(ReviewError):
            verified_bundle(self.export, hashlib.sha256(path.read_bytes()).hexdigest())

    def test_relocated_offline_install_bind_and_native_cli_without_source_checkouts(self):
        relocated = self.root / "transported bundle"
        shutil.move(self.export, relocated)
        self.export = relocated
        shutil.rmtree(self.source)
        install(self.installer())
        workspace = self.root / "another machine's workspace"
        workspace.mkdir()
        config = self.root / "private profile's config/config.json"
        state = self.root / "private queue"
        setup = self.installation / "setup_activity_review.py"
        def execute(*args):
            p = subprocess.run([sys.executable, str(setup), *args], capture_output=True, text=True, env={**os.environ, "PATH": "/nonexistent"})
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        arguments = ["bind", "--workspace-root", str(workspace), "--workspace-id", "example-personal", "--domain", "personal", "--owner", "example", "--source-host", "code.example.invalid", "--config", str(config), "--state-directory", str(state)]
        self.assertEqual(execute(*arguments)["status"], "preview")
        self.assertFalse(config.exists())
        execute(*arguments, "--apply")
        self.assertEqual(execute(*arguments, "--apply")["new_files"], [])
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        settings = json.loads(config.read_text())
        self.assertEqual(settings["workspace"]["roots"], [str(workspace)])
        self.assertFalse(settings["enabled"])
        self.assertFalse(settings["schedule"]["enabled"])
        self.assertFalse(state.exists())
        self.assertFalse((workspace / ".cursor/hooks.json").exists())
        self.assertTrue((workspace / ".cursor/skills/activity-review/references/example.md").exists())
        hooks = json.loads((config.parent / "cursor-hooks.preview.json").read_text())
        command = shlex.split(hooks["hooks"]["afterShellExecution"][0]["command"])
        self.assertEqual(command[command.index("--config") + 1], str(config))
        self.assertIn("matcher", hooks["hooks"]["afterShellExecution"][0])
        diagnostic = execute("doctor", "--installation", str(self.installation), "--config", str(config))
        self.assertEqual(diagnostic["workspace"], "example-personal")
        self.assertFalse(diagnostic["capture_enabled"])
        self.assertIn("gh", diagnostic["missing"])


if __name__ == "__main__":
    unittest.main()
