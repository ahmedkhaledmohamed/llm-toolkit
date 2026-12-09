#!/usr/bin/env python3
"""Export pinned code, install offline, and prepare disabled workspace bindings."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

from core import ReviewError, repository
from settings import load
from capture import hook_preview

ENGINE = ["activity_review.py", "capture.py", "core.py", "proposals.py", "settings.py", "sources.py", "worktrees.py", "setup_activity_review.py", "README.md", "example.json"]


def encoded(value):
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def safe(path):
    path = Path(path).expanduser().absolute()
    if ".." in path.parts:
        raise ReviewError("Use a normalized destination path")
    for parent in [path, *path.parents]:
        if parent.is_symlink():
            raise ReviewError("Symlink installation/configuration targets are refused")
    return path


def write_plan(files, apply=False):
    # Preflight every file before making any destination changes.
    changes = []
    for path, (data, mode) in files.items():
        safe(path)
        if path.exists():
            if not path.is_file() or path.read_bytes() != data or path.stat().st_mode & 0o777 != mode:
                raise ReviewError("Existing file differs; preserve and review it: " + str(path))
        else:
            changes.append(str(path))
    if apply:
        for path, (data, mode) in files.items():
            if path.exists():
                continue
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Exclusive creation protects against replacement between preflight and write.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            with os.fdopen(fd, "wb") as output:
                os.fchmod(output.fileno(), mode)
                output.write(data)
    return {"status": "applied" if apply else "preview", "new_files": changes, "activation": "none"}


def git(source, *args):
    result = subprocess.run(["git", "-C", str(source), *args], capture_output=True, timeout=30)
    if result.returncode:
        raise ReviewError("Pinned source is unavailable; source access must be prepared separately")
    return result.stdout


def export_files(source, revision, prefix):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ReviewError("Choose an exact reviewed Git commit")
    git(source, "cat-file", "-e", revision + "^{commit}")
    origin = repository(git(source, "remote", "get-url", "origin").decode().strip())
    result = {}
    for row in git(source, "ls-tree", "-rz", revision, "--", prefix).split(b"\0"):
        if not row:
            continue
        metadata, raw_path = row.split(b"\t", 1)
        mode, kind, _object = metadata.decode().split()
        path = raw_path.decode()
        if kind != "blob" or mode not in {"100644", "100755"} or not path.startswith(prefix):
            raise ReviewError("Export only regular committed source files")
        result[path[len(prefix):]] = git(source, "show", revision + ":" + path)
    return {"repository": origin, "revision": revision}, result


def bundle(args):
    source, data = export_files(args.source, args.revision, "tools/activity-review/")
    if any(name not in data for name in ENGINE):
        raise ReviewError("The pinned revision does not contain the complete installer and engine")
    selected = {name: data[name] for name in ENGINE}
    provenance = {"engine": source}
    if bool(args.skill_source) != bool(args.skill_revision):
        raise ReviewError("Provide both the skill source and its exact revision")
    if args.skill_source:
        provenance["skill"], skill = export_files(args.skill_source, args.skill_revision, "skills/activity-review/")
        if "SKILL.md" not in skill:
            raise ReviewError("The pinned skill revision has no activity-review workflow")
        selected.update({"skill/activity-review/" + name: value for name, value in skill.items()})
    manifest = {"format": "activity-review-bundle-v1", "sources": provenance,
                "files": {name: sha(value) for name, value in sorted(selected.items())}}
    manifest_data = encoded(manifest)
    root = safe(args.output)
    files = {root / name: (value, 0o644) for name, value in selected.items()}
    files[root / "bundle.json"] = (manifest_data, 0o644)
    return {**write_plan(files, args.apply), "bundle_checksum": sha(manifest_data), "sources": provenance}


def verified_bundle(root, checksum):
    root = safe(root)
    raw = (root / "bundle.json").read_bytes()
    if sha(raw) != checksum:
        raise ReviewError("Bundle manifest checksum differs from the reviewed checksum")
    manifest = json.loads(raw)
    if manifest.get("format") != "activity-review-bundle-v1" or not set(ENGINE) <= set(manifest.get("files", {})):
        raise ReviewError("Incomplete activity-review bundle")
    files = {}
    for name, expected in manifest["files"].items():
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or "\\" in name or not relative.parts:
            raise ReviewError("Unsafe bundle path")
        if name not in ENGINE and not name.startswith("skill/activity-review/"):
            raise ReviewError("Unexpected bundle resource")
        path = safe(root / name)
        if not path.is_file() or sha(path.read_bytes()) != expected:
            raise ReviewError("Bundle file differs from its reviewed hash: " + name)
        files[name] = path.read_bytes()
    return raw, manifest, files


def install(args):
    raw, manifest, contents = verified_bundle(args.bundle, args.checksum)
    root = safe(args.destination)
    files = {root / name: (data, 0o644) for name, data in contents.items()}
    files[root / "bundle.json"] = (raw, 0o644)
    files[root / "installation.json"] = (encoded({"checksum": args.checksum}), 0o600)
    return {**write_plan(files, args.apply), "sources": manifest["sources"]}


def bind(args):
    root = Path(__file__).resolve().parent
    config = safe(args.config)
    state = safe(args.state_directory)
    if args.runtime not in {"cursor", "codex"}:
        raise ReviewError("Capture previews support Cursor and Codex; no other runtime adapter is installed")
    if any((parent / ".git").exists() for location in [state, config] for parent in [location, *location.parents]):
        raise ReviewError("Queue state and private configuration must remain outside Git checkouts")
    value = {"version": 1, "enabled": False, "workspace": {"id": args.workspace_id, "roots": [str(Path(args.workspace_root).resolve(strict=True))]},
             "domain": args.domain, "owner": args.owner, "source_hosts": args.source_host, "state_directory": str(state),
             "repositories": [], "destinations": {}, "schedule": {"enabled": False, "timezone": args.timezone, "time": args.review_time}}
    if args.workhub_owner:
        value["workhub_owner"] = args.workhub_owner
    with tempfile.TemporaryDirectory() as directory:
        temporary = Path(directory) / "config.json"
        temporary.write_bytes(encoded(value))
        settings = load(temporary)
        settings["config_path"] = str(config)
        previews = {args.runtime + "-hooks.preview.json": encoded(hook_preview(settings, args.runtime, str(root / "activity_review.py")))}
        job = {"Label": "local.activity-review." + args.workspace_id,
               "ProgramArguments": [sys.executable, str(root / "activity_review.py"), "--config", str(config), "tick", "--notify"],
               "StartInterval": 300, "RunAtLoad": True}
        previews["launchd.preview.plist"] = plistlib.dumps(job)
    files = {config: (encoded(value), 0o600), **{config.parent / name: (data, 0o600) for name, data in previews.items()}}
    skill = root / "skill/activity-review"
    if skill.exists():
        layouts = {"cursor": ".cursor/skills", "codex": ".agents/skills", "claude": ".claude/skills"}
        for path in skill.rglob("*"):
            if path.is_symlink():
                raise ReviewError("Skill resources cannot be symlinks")
            if path.is_file():
                files[Path(args.workspace_root).resolve() / layouts[args.runtime] / "activity-review" / path.relative_to(skill)] = (path.read_bytes(), 0o644)
    return {**write_plan(files, args.apply), "workspace": args.workspace_id, "runtime": args.runtime,
            "hooks": "previews only; trust and native event verification are separate", "skill": "included" if skill.exists() else "not bundled"}


def install_hooks(args):
    """Install capture only, preserving unrelated gates and versioned project files."""
    settings = load(args.config)
    workspace = safe(args.workspace_root).resolve(strict=True)
    from core import require_workspace
    require_workspace(settings, [str(workspace)])
    path = safe(workspace / (".codex" if args.runtime == "codex" else ".cursor") / "hooks.json")
    if path.exists() and not path.is_file():
        raise ReviewError("Hook configuration is not a regular file")
    original = path.read_bytes() if path.exists() else None
    current = json.loads(original) if original else ({"hooks": {}} if args.runtime == "codex" else {"version": 1, "hooks": {}})
    if not isinstance(current, dict) or not isinstance(current.get("hooks"), dict):
        raise ReviewError("Preserve and review the existing hook schema")
    preview = hook_preview(settings, args.runtime)
    def ours(command):
        try:
            words = shlex.split(command)
            return (any(Path(word).name == "activity_review.py" for word in words) and any(a in words for a in ["hook", "session-start"])
                    and words[words.index("--config") + 1] == settings["config_path"])
        except (ValueError, IndexError, TypeError):
            return False
    for event, additions in preview["hooks"].items():
        if event == "beforeShellExecution":
            continue  # Capture installation never enables another blocking guard.
        existing = current["hooks"].get(event, [])
        if not isinstance(existing, list):
            raise ReviewError("Preserve and review the existing hook event")
        preserved = []
        for entry in existing:
            if not isinstance(entry, dict):
                raise ReviewError("Preserve and review the existing hook entry")
            if args.runtime == "codex" and isinstance(entry, dict):
                handlers = entry.get("hooks")
                if not isinstance(handlers, list) or any(not isinstance(h, dict) for h in handlers):
                    raise ReviewError("Preserve and review the existing Codex handler schema")
                remaining = [h for h in handlers if not ours(h.get("command"))]
                if remaining:
                    preserved.append({**entry, "hooks": remaining})
            elif isinstance(entry, dict) and not ours(entry.get("command")):
                preserved.append(entry)
        current["hooks"][event] = preserved + additions
    data = encoded(current)
    files = {path: (data, 0o600)}
    exclude_edit = None
    probe = subprocess.run(["git", "-C", str(workspace), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if probe.returncode == 0:
        repository_root = Path(probe.stdout.strip()).resolve(strict=True)
        relative = str(path.relative_to(repository_root))
        tracked = subprocess.run(["git", "-C", str(repository_root), "ls-files", "--error-unmatch", "--", relative], capture_output=True)
        if tracked.returncode == 0:
            raise ReviewError("Do not rewrite tracked project hooks; review an additive source change separately")
        exclusion = Path(subprocess.check_output(["git", "-C", str(repository_root), "rev-parse", "--git-path", "info/exclude"], text=True).strip())
        exclusion = safe(exclusion if exclusion.is_absolute() else repository_root / exclusion)
        before = exclusion.read_bytes() if exclusion.exists() else b""
        pattern = "/" + relative
        after = before if pattern in before.decode().splitlines() else before + (b"\n" if before and not before.endswith(b"\n") else b"") + (pattern + "\n").encode()
        exclude_edit = (exclusion, before, after)
    # Prepare a complete additive diff; never silently replace a concurrent edit.
    result = {"status": "applied" if args.apply else "preview", "path": str(path),
              "before": json.loads(original) if original else None, "after": current,
              "trust": "Review the exact definition in Codex /hooks or Settings > Hooks" if args.runtime == "codex" else "Verify a native event in the selected Cursor window",
              "capture_enabled": settings.get("enabled") is True, "schedule": "unchanged"}
    if args.apply:
        if (path.read_bytes() if path.exists() else None) != original:
            raise ReviewError("Hook configuration changed during preflight")
        if exclude_edit and (exclude_edit[0].read_bytes() if exclude_edit[0].exists() else b"") != exclude_edit[1]:
            raise ReviewError("Local Git exclusions changed during preflight")
        if original:
            backup = safe(Path(settings["state_directory"]) / "hook-backups")
            if any((p / ".git").exists() for p in [backup, *backup.parents]):
                raise ReviewError("Hook backups must stay outside Git")
            backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if backup.parent.stat().st_mode & 0o077:
                raise ReviewError("Hook backup state directory must have mode 0700")
            backup.mkdir(exist_ok=True, mode=0o700)
            if backup.stat().st_mode & 0o077:
                raise ReviewError("Hook backups must have mode 0700")
            backup_file = backup / (args.runtime + "-" + sha(original) + ".json")
            if not backup_file.exists():
                write_plan({backup_file: (original, 0o600)}, True)
        if exclude_edit:
            exclude_edit[0].parent.mkdir(parents=True, exist_ok=True)
            exclude_edit[0].write_bytes(exclude_edit[2])
        path.parent.mkdir(parents=True, exist_ok=True)
        if original is None:
            write_plan(files, True)
        else:
            fd, temporary = tempfile.mkstemp(dir=path.parent)
            try:
                with os.fdopen(fd, "wb") as output:
                    output.write(data)
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
    return result


def doctor(args):
    root = safe(args.installation)
    checksum = json.loads((root / "installation.json").read_text())["checksum"]
    _raw, manifest, _files = verified_bundle(root, checksum)
    missing = [name for name in ["git", "gh", "python3"] if not shutil.which(name)]
    value = load(args.config) if args.config else None
    return {"status": "dependencies missing" if missing else "files verified", "sources": manifest["sources"], "missing": missing,
            "workspace": value["workspace"]["id"] if value else None, "capture_enabled": value.get("enabled", False) if value else None,
            "schedule_enabled": value.get("schedule", {}).get("enabled", False) if value else None,
            "verification": "Offline files/config only; authenticate accounts and verify native events separately"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    package = commands.add_parser("bundle")
    for name in ["source", "revision", "output"]:
        package.add_argument("--" + name, required=True)
    package.add_argument("--skill-source")
    package.add_argument("--skill-revision")
    package.add_argument("--apply", action="store_true")
    installer = commands.add_parser("install")
    for name in ["bundle", "checksum", "destination"]:
        installer.add_argument("--" + name, required=True)
    installer.add_argument("--apply", action="store_true")
    binding = commands.add_parser("bind")
    for name in ["workspace-root", "workspace-id", "owner", "config", "state-directory"]:
        binding.add_argument("--" + name, required=True)
    binding.add_argument("--domain", required=True, choices=["work", "personal"])
    binding.add_argument("--source-host", action="append", required=True)
    binding.add_argument("--runtime", choices=["cursor", "codex", "claude"], default="cursor")
    binding.add_argument("--workhub-owner")
    binding.add_argument("--timezone", default="America/Toronto")
    binding.add_argument("--review-time", default="16:30")
    binding.add_argument("--apply", action="store_true")
    diagnostic = commands.add_parser("doctor")
    diagnostic.add_argument("--installation", required=True)
    diagnostic.add_argument("--config")
    hooks = commands.add_parser("hooks")
    hooks.add_argument("--config", required=True)
    hooks.add_argument("--workspace-root", required=True)
    hooks.add_argument("--runtime", required=True, choices=["cursor", "codex"])
    hooks.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps({"bundle": bundle, "install": install, "bind": bind, "doctor": doctor, "hooks": install_hooks}[args.command](args), indent=2))
        return 0
    except (ReviewError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc, ReviewError) else "Setup input or dependency unavailable"}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
