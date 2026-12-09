#!/usr/bin/env python3
"""Restore a reviewed workspace profile. Standard library; Python 3.9+."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import platform
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit




class SetupError(Exception):
    pass


def run(args, cwd=None, check=True, **kwargs):
    result = subprocess.run([str(x) for x in args], cwd=cwd, capture_output=True, **kwargs)
    if check and result.returncode:
        # Do not echo remote URLs, credentials or arbitrary subprocess output.
        raise SetupError("Command failed: " + " ".join(str(x) for x in args[:2]))
    return result


def git(repo, *args, check=True):
    return run(["git", "-C", repo, *args], check=check).stdout.decode().strip()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(data):
    return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()


def safe(base, relative):
    part = Path(relative)
    if part.is_absolute() or not part.parts or ".." in part.parts:
        raise SetupError("Invalid relative destination")
    result = base / part
    current = result
    while current != base:
        if current.is_symlink():
            raise SetupError("Symlink destination refused: " + str(current))
        current = current.parent
    return result


def remote_slug(value):
    ssh = re.fullmatch(r"git@([\w.-]+):([\w.-]+/[\w.-]+?)(?:\.git)?", value)
    if ssh:
        return (ssh[1] + "/" + ssh[2]).lower()
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username or url.password
            or url.query or url.fragment or url.port
            or not re.fullmatch(r"/[\w.-]+/[\w.-]+(?:\.git)?", url.path)):
        raise SetupError("Expected a credential-free HTTPS or Git SSH repository remote")
    return (url.hostname + url.path.removesuffix(".git")).lower()


def repo_identity(repo):
    identity = repo.get("git_identity", {})
    if (not identity.get("name") or "\n" in identity["name"]
            or not re.fullmatch(r"[^\s<>{}]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", identity.get("email", ""))):
        raise SetupError("Repository identity must be explicit")
    return identity


def render(data, variables):
    text = data.decode()
    for key, value in variables.items():
        text = text.replace("{{" + key + "}}", str(value))
    if re.search(r"\{\{[A-Z_]+\}\}", text):
        raise SetupError("Unresolved template variable")
    return text.encode()


def load_profile(path):
    profile = json.loads(path.read_text())
    if profile.get("version") != 1:
        raise SetupError("Unsupported profile version")
    if not re.fullmatch(r"[a-z][a-z0-9-]*", profile.get("workspace", "personal")):
        raise SetupError("Invalid workspace name")
    if profile.get("home_policy") not in ["restore", "inherit", "isolated"]:
        raise SetupError("Invalid home policy")
    ids = [r["id"] for r in profile["repositories"]]
    if len(set(ids)) != len(ids) or any(not re.fullmatch(r"[a-z][a-z0-9-]*", n) for n in ids):
        raise SetupError("Invalid repository identifiers")
    for repo in profile["repositories"]:
        slug = remote_slug(repo["url"])
        scope = profile.get("default_identity_scope")
        if "git_identity" not in repo and scope and slug.startswith(scope):
            repo["git_identity"] = profile.get("default_git_identity", {})
        repo_identity(repo)
        if repo["revision"] != "self" and not re.fullmatch(r"[0-9a-f]{40}", repo["revision"]):
            raise SetupError("Repository revisions must be exact commits")
    return profile


def source_for(repo, revision, supplied, destination, fetch, temporary):
    """Read sources from a verified checkout, or explicitly fetch into temporary storage."""
    candidate = supplied.get(repo["id"])
    if candidate is None and destination.exists():
        candidate = destination
    if candidate is not None:
        candidate = Path(candidate).expanduser().resolve()
        if remote_slug(git(candidate, "remote", "get-url", "origin")) != remote_slug(repo["url"]):
            raise SetupError("Source remote mismatch: " + repo["id"])
        if not run(["git", "-C", candidate, "cat-file", "-e", revision + "^{commit}"], check=False).returncode:
            return candidate
        if not fetch:
            return None
    if not fetch:
        return None
    target = temporary / repo["id"]
    run(["git", "-c", "core.hooksPath=/dev/null", "clone", "--no-checkout", repo["url"], target])
    run(["git", "-C", target, "cat-file", "-e", revision + "^{commit}"])
    return target


def verify_fetch_accounts(profile):
    """Require the intended CLI account before any explicitly requested source fetch."""
    checked = set()
    for repo in profile["repositories"]:
        host = remote_slug(repo["url"]).split("/", 1)[0]
        default_host = profile.get("account_host", "github.com")
        expected = repo.get("account_user")
        if expected is None and host == default_host:
            expected = profile.get("account_user")
        if not expected:
            raise SetupError("Set an expected account_user for every source host before fetching")
        if (host, expected) in checked:
            continue
        if not shutil.which("gh"):
            raise SetupError("GitHub CLI authentication is required before fetching")
        identity = run(["gh", "api", "--hostname", host, "user", "--jq", ".login"], check=False)
        if identity.returncode or identity.stdout.decode().strip() != expected:
            raise SetupError("Source host is not authenticated as the profile's expected account")
        checked.add((host, expected))


def tracked_files(repo, revision, prefix, require_skill=True):
    prefix = Path(prefix).as_posix().rstrip("/") + "/"
    if prefix.startswith("/") or ".." in Path(prefix).parts:
        raise SetupError("Invalid skill source")
    output = run(["git", "-C", repo, "ls-tree", "-rz", revision, "--", prefix]).stdout
    files = {}
    for record in output.split(b"\0"):
        if not record:
            continue
        metadata, name = record.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise SetupError("Skill symlinks and submodules are not exported")
        data = run(["git", "-C", repo, "cat-file", "blob", oid.decode()]).stdout
        relative = name.decode()[len(prefix):]
        files[relative] = (data, int(mode[-3:], 8))
    if require_skill and "SKILL.md" not in files:
        raise SetupError("Skill has no pinned SKILL.md: " + prefix)
    return files


def build(args, temporary):
    path = Path(args.profile).expanduser().resolve()
    profile = load_profile(path)
    bootstrap_root = Path(args.bootstrap_root).resolve() if args.bootstrap_root else None
    if profile.get("home_policy") == "isolated" and args.command == "apply":
        missing = [item["name"] for item in profile["executables"] if not shutil.which(item["name"])]
        if missing:
            raise SetupError("Install required tools before setup: " + ", ".join(missing))
        for item in profile["executables"]:
            if item.get("minimum_major"):
                version = run([item["name"], "--version"], check=False)
                match = re.search(r"v?(\d+)\.", version.stdout.decode())
                if version.returncode or not match or int(match[1]) < item["minimum_major"]:
                    raise SetupError("Update " + item["name"] + " before setup; minimum major " + str(item["minimum_major"]))
    if args.fetch:
        verify_fetch_accounts(profile)
    root, home = Path(args.root).expanduser().resolve(), Path(args.home).expanduser().resolve()
    existing_marker = root / ".workspace-restore.json"
    if profile.get("home_policy") == "isolated" and existing_marker.is_file():
        if json.loads(existing_marker.read_text()).get("profile") != profile["name"]:
            raise SetupError("This install root belongs to a different environment profile")
    if root == home or home.is_relative_to(root):
        raise SetupError("Workspace root must not contain the destination home")
    existing_parent = root
    while not existing_parent.exists():
        existing_parent = existing_parent.parent
    if run(["git", "-C", existing_parent, "rev-parse", "--show-toplevel"], check=False).returncode == 0:
        raise SetupError("Choose a destination outside an existing Git checkout")
    supplied = {}
    for source in args.source:
        key, separator, value = source.partition("=")
        if not separator:
            raise SetupError("--source requires repository=checkout")
        supplied[key] = Path(value)
    workspace = profile.get("workspace", "personal")
    isolated = profile.get("home_policy") == "isolated"
    workspace_directory = root / workspace
    if isolated:
        selected = getattr(args, "workspace_root", None)
        if not selected:
            marker = root / ".workspace-restore.json"
            if marker.is_file():
                selected = json.loads(marker.read_text()).get("workspace_directory")
        if not selected and profile.get("default_workspace") == "bootstrap" and bootstrap_root:
            selected = str(bootstrap_root)
        if not selected:
            raise SetupError("This profile requires an explicit --workspace-root")
        workspace_directory = Path(selected).expanduser().resolve()
        if profile.get("protect_bootstrap_checkout") and bootstrap_root and (workspace_directory == bootstrap_root or bootstrap_root in workspace_directory.parents):
            raise SetupError("This profile cannot target the bootstrap source checkout")
        other = root.parent / ("work" if workspace == "personal" else "personal") / ".workspace-restore.json"
        if other.is_file():
            other_workspace = Path(json.loads(other.read_text())["workspace_directory"])
            if (workspace_directory == other_workspace or workspace_directory in other_workspace.parents
                    or other_workspace in workspace_directory.parents):
                raise SetupError("Personal and Work workspace roots must not overlap")
    profile["_workspace_directory"] = workspace_directory
    variables = {"ROOT": root, "HOME": home, "ROOT_SHELL": shlex.quote(str(root)),
                 "HOME_SHELL": shlex.quote(str(home)),
                 "LAUNCH_COMMAND": shlex.join(["codex", "-C", str(workspace_directory)])}
    files, repositories, problems = {}, [], []
    bindings = {"version": 1, "sources": []}
    binding_path = Path(args.bindings).expanduser() if args.bindings else safe(root, ".local/sources.json")
    if args.bindings and not binding_path.is_file():
        raise SetupError("Bindings file does not exist")
    if binding_path.is_file():
        bindings = json.loads(binding_path.read_text())
        if (not isinstance(bindings, dict) or bindings.get("version") != 1
                or set(bindings) - {"version", "sources"} or not isinstance(bindings.get("sources"), list)):
            raise SetupError("Bindings accept only version and source locations; credentials are not setup inputs")
        for binding in bindings.get("sources", []):
            if (not isinstance(binding, dict) or set(binding) - {"name", "location", "authority"}
                    or not isinstance(binding.get("name"), str) or not binding["name"]
                    or not isinstance(binding.get("location"), str) or not binding["location"]
                    or ("authority" in binding and not isinstance(binding["authority"], str))):
                raise SetupError("A source binding needs a name and location, with optional authority")
            location = str(binding["location"])
            if "://" in location:
                url = urlsplit(location)
                if url.username or url.password or url.query or url.fragment:
                    raise SetupError("Source bindings cannot contain URL credentials or query parameters")
    files[safe(root, ".local/sources.json")] = (encoded(bindings), 0o600)
    files[safe(root, ".gitignore")] = (b".local/\n.workspace-restore.json\nroutes.json\n", 0o644)
    self_revision = None
    if any(r["revision"] == "self" for r in profile["repositories"]):
        if not bootstrap_root:
            raise SetupError("Self revision needs an explicitly bound bootstrap checkout")
        self_revision = git(bootstrap_root, "rev-parse", "HEAD")
    for repo in profile["repositories"]:
        revision = self_revision if repo["revision"] == "self" else repo["revision"]
        destination = safe(root, "repos/" + repo["id"])
        source = source_for(repo, revision, supplied, destination, args.fetch, temporary)
        if source is None:
            problems.append("Source unavailable: " + repo["id"] + "; provide --source or use apply --fetch")
        repositories.append(dict(repo, revision=revision, destination=destination, source=source, _hooks_path=str(root / "hooks") if not isolated or profile.get("contribution_gate") else None))
    by_id = {r["id"]: r for r in repositories}
    for asset in profile["files"]:
        if profile.get("home_policy") in {"inherit", "isolated"} and asset["scope"] == "home":
            raise SetupError("An inherited-home profile cannot install home files")
        data = safe(path.parent, asset["source"]).read_bytes()
        if digest(data) != asset["sha256"]:
            raise SetupError("Reviewed asset hash mismatch: " + asset["source"])
        base = {"root": root, "home": home, "workspace": workspace_directory}[asset["scope"]]
        destination = safe(base, asset["target"])
        if destination in files:
            raise SetupError("Duplicate destination")
        files[destination] = (render(data, variables) if asset.get("template") else data, asset.get("mode", 0o644))
    for selection in profile["skills"]:
        repo = by_id[selection["repository"]]
        if repo["source"] is None:
            continue
        name = selection["name"]
        if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
            raise SetupError("Invalid skill name")
        # Local skills avoid overwriting unrelated global installations.
        for relative, content in tracked_files(repo["source"], repo["revision"], selection.get("prefix", "skills/") + name).items():
            layout = ".cursor/skills" if profile.get("runtime") == "cursor" else ".agents/skills"
            destination = safe(workspace_directory, layout + "/" + name + "/" + relative)
            if destination in files:
                raise SetupError("Duplicate skill destination")
            files[destination] = content
    for export in profile.get("exports", []):
        repo = by_id[export["repository"]]
        if repo["source"] is None:
            continue
        contents = tracked_files(repo["source"], repo["revision"], export["prefix"], require_skill=False)
        for name in export["include"]:
            if name not in contents:
                raise SetupError("Pinned tool file unavailable: " + name)
            destination = safe(root, export["target"] + "/" + name)
            if destination in files:
                raise SetupError("Duplicate exported tool destination")
            files[destination] = contents[name]
    # Generated path values are JSON/shell encoded rather than interpolated into executable code.
    gate = safe(root, profile["contribution_gate"]) if isolated and profile.get("contribution_gate") else (None if isolated else home / ".cursor/hooks/thinking-trail-gate.py")
    prehook = home / ".codex/hooks/pre_pr_thinking_trail.py"
    session = home / ".codex/hooks/session_start_global_instructions.py"
    hook_command = lambda p: shlex.join(["python3", str(p)])
    hooks = {"hooks": {
        "SessionStart": [{"matcher": "startup|resume|clear|compact", "hooks": [{"type": "command", "command": hook_command(session), "timeout": 5}]}],
        "PreToolUse": [{"hooks": [{"type": "command", "command": hook_command(prehook), "timeout": 20}]}]
    }}
    inherited = {}
    if profile.get("home_policy", "restore") == "restore":
        files[safe(home, ".codex/hooks.json")] = (encoded(hooks), 0o600)
    elif not isolated:
        for relative in [".codex/AGENTS.md", ".codex/hooks.json", ".codex/hooks/pre_pr_thinking_trail.py",
                         ".cursor/hooks/thinking-trail-gate.py"]:
            existing = safe(home, relative)
            if existing.is_file():
                inherited[str(existing)] = {"sha256": digest(existing.read_bytes())}
            else:
                problems.append("Inherited safeguard unavailable: " + relative)
    if gate:
        files[safe(root, "hooks/pre-push")] = (("#!/bin/sh\nexec " + shlex.join([sys.executable if isolated else "python3", str(gate), "pre-push"]) + ' "$@"\n').encode(), 0o755)
    if isolated:
        from workspace_profiles import prepare_environment
        prepare_environment(args, profile, root, home, workspace_directory, files, safe, SetupError)
    routes = {workspace: str(workspace_directory), "repositories": {r["id"]: str(r["destination"]) for r in repositories}}
    files[safe(root, "routes.json")] = (encoded(routes), 0o600)
    expected = {str(p): {"sha256": digest(data), "mode": mode} for p, (data, mode) in files.items()}
    state = {"version": 1, "profile": profile["name"], "workspace": workspace, "profile_sha256": digest(path.read_bytes()),
             "root": str(root), "home": str(home), "files": expected,
             "inherited_files": inherited,
             "repositories": {r["id"]: r["revision"] for r in repositories}}
    if isolated:
        state["workspace_directory"] = str(workspace_directory)
        state["runtime"] = profile["runtime"]
    if profile.get("_binding_update"):
        marker = safe(root, ".workspace-restore.json")
        if marker.exists():
            profile.setdefault("_edits", {})[marker] = marker.read_bytes()
    files[safe(root, ".workspace-restore.json")] = (encoded(state), 0o600)
    return profile, root, home, files, repositories, problems


def preflight(files, repositories, edits=None):
    changes, conflicts = [], []
    for path, (data, mode) in files.items():
        parent = path.parent
        while not parent.exists():
            parent = parent.parent
        if not parent.is_dir():
            conflicts.append(str(path) + ": parent is not a directory")
        elif path.exists():
            acceptable = [data] + ([edits[path]] if edits and path in edits else [])
            if not path.is_file() or path.read_bytes() not in acceptable or (path.stat().st_mode & 0o777) != mode:
                conflicts.append(str(path))
        else:
            changes.append(str(path))
    for repo in repositories:
        path = repo["destination"]
        if path.exists():
            if not (path / ".git").exists():
                conflicts.append(str(path) + ": not a managed checkout")
                continue
            if (remote_slug(git(path, "remote", "get-url", "origin")) != remote_slug(repo["url"])
                    or git(path, "rev-parse", "HEAD") != repo["revision"]
                    or git(path, "status", "--porcelain")):
                conflicts.append(str(path) + ": source, revision or local changes differ")
            identity = repo_identity(repo)
            expected = {"user.name": identity["name"], "user.email": identity["email"]}
            if repo.get("_hooks_path"):
                expected["core.hooksPath"] = repo["_hooks_path"]
            for key, value in expected.items():
                if git(path, "config", "--get", key, check=False) != value:
                    conflicts.append(str(path) + ": " + key + " differs")
        else:
            changes.append(str(path) + " @ " + repo["revision"])
    return changes, conflicts


def atomic_write(path, data, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(name, mode)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def apply(files, repositories, edits=None):
    if edits:
        for path, before in edits.items():
            if path.exists() and path.read_bytes() not in [before, files[path][0]]:
                raise SetupError("Local configuration changed after preview; re-run setup")
    for repo in repositories:
        destination = repo["destination"]
        if destination.exists():
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        run(["git", "-c", "core.hooksPath=/dev/null", "clone", "--no-hardlinks", "--no-checkout", repo["source"], destination])
        run(["git", "-C", destination, "-c", "core.hooksPath=/dev/null", "checkout", "--detach", repo["revision"]])
        identity = repo_identity(repo)
        config = {"remote.origin.url": repo["url"], "user.name": identity["name"], "user.email": identity["email"]}
        if repo.get("_hooks_path"):
            config["core.hooksPath"] = repo["_hooks_path"]
        for key, value in config.items():
            git(destination, "config", "--local", key, value)
    for path, (data, mode) in files.items():
        if edits and path in edits and path.exists() and path.read_bytes() not in [edits[path], data]:
            raise SetupError("Local configuration changed during installation; preserve it and re-run setup")
        if not path.exists() or (edits and path in edits and path.read_bytes() != data):
            atomic_write(path, data, mode)


def doctor(args, profile, root, home, files, repositories, problems):
    findings = list(problems)
    if profile.get("home_policy") == "isolated":
        from workspace_profiles import environment_findings
        findings.extend(environment_findings(profile, root, args.accounts and home == Path.home().resolve()))
    if profile.get("platform") and platform.system() != profile["platform"]:
        findings.append("Profile platform differs: expected " + profile["platform"])
    for path, (data, mode) in files.items():
        if not path.is_file() or path.read_bytes() != data or (path.stat().st_mode & 0o777) != mode:
            findings.append("Missing or locally modified: " + str(path))
    _, conflicts = preflight(files, repositories, profile.get("_edits"))
    findings.extend(conflicts)
    for exe in profile["executables"]:
        actual = shutil.which(exe["name"])
        if not actual:
            findings.append("Missing executable: " + exe["name"])
        elif exe.get("version"):
            result = run([actual, "--version"], check=False)
            if result.returncode or exe["version"] not in result.stdout.decode():
                findings.append("Version differs: " + exe["name"] + "; expected " + exe["version"])
        elif exe.get("minimum_major"):
            result = run([actual, "--version"], check=False)
            match = re.search(r"v?(\d+)\.", result.stdout.decode())
            if result.returncode or not match or int(match[1]) < exe["minimum_major"]:
                findings.append("Version below required minimum: " + exe["name"])
    accounts = "not checked (use doctor --accounts on the destination machine)"
    if args.accounts:
        if home != Path.home().resolve():
            findings.append("Account checks require the current user's destination home")
        else:
            accounts = {}
            account_host = profile.get("account_host", "github.com")
            if not re.fullmatch(r"[a-zA-Z0-9.-]+", account_host):
                raise SetupError("Invalid account host")
            commands = {"github": ["gh", "auth", "status", "--hostname", account_host]}
            if profile.get("runtime", "codex") == "codex":
                commands["codex"] = ["codex", "login", "status"]
            for name, command in commands.items():
                available = bool(shutil.which(command[0]))
                accounts[name] = "authenticated" if available and run(command, check=False).returncode == 0 else "sign-in required"
                if accounts[name] != "authenticated":
                    findings.append(name + ": sign-in required")
            if accounts.get("github") == "authenticated":
                expected_user = profile.get("account_user")
                identity = run(["gh", "api", "--hostname", account_host, "user", "--jq", ".login"], check=False)
                if not expected_user or identity.returncode or identity.stdout.decode().strip() != expected_user:
                    findings.append("Active GitHub identity is not verified against this profile's expected owner")
    # Readiness for work/plugins is not inferred from files or authentication success.
    print(json.dumps({"configuration": "ready" if not findings else "attention required",
                      "full_environment_verified": False,
                      "findings": findings, "accounts": accounts,
                      "external_requirements": profile.get("external_requirements", []),
                      "verification_limits": ["No model task, connector identity, repository freshness or second-machine test is verified by doctor.",
                                              "External requirements need their own checks; configuration ready does not mean every workflow is available."]}, indent=2))
    return 1 if findings else 0


def start(args, root, home):
    marker = safe(root, ".workspace-restore.json")
    if not marker.is_file():
        raise SetupError("Apply a profile before starting")
    state = json.loads(marker.read_text())
    directory = Path(state["workspace_directory"]) if state.get("workspace_directory") else safe(root, state.get("workspace", "personal"))
    if state.get("runtime") == "cursor":
        if args.launch:
            raise SetupError("Open the displayed workspace folder in Cursor; setup does not launch an editor")
        print(json.dumps({"workspace": str(directory), "runtime": "cursor", "prompt": "Read workspace context, then " + (args.focus or "resume " + str(args.task)), "launch": False}, indent=2))
        return 0
    if not (directory / "WORKSPACE.md").is_file():
        raise SetupError("Workspace entry point is missing")
    if state.get("root") != str(root) or state.get("home") != str(home):
        raise SetupError("Restoration belongs to a different root or home")
    for relative in [".codex/AGENTS.md", ".codex/hooks.json", ".codex/hooks/pre_pr_thinking_trail.py",
                     ".cursor/hooks/thinking-trail-gate.py"]:
        path = safe(home, relative)
        expected = {**state.get("inherited_files", {}), **state["files"]}.get(str(path), {}).get("sha256")
        if not path.is_file() or digest(path.read_bytes()) != expected:
            raise SetupError("Restore safeguard missing or modified: " + relative)
    if args.task:
        document = safe(root, args.task)
        if not document.is_file():
            raise SetupError("Task handoff does not exist")
        focus = "Resume the task from " + str(document) + ". Verify current sources and continue the approved next action."
    else:
        focus = "Read workspace for context, then focus on " + args.focus
    command = ["codex", "-C", str(directory), focus]
    print(json.dumps({"command": command, "codex_home": str(home / ".codex"), "launch": args.launch}, indent=2))
    if args.launch:
        if home != Path.home().resolve():
            raise SetupError("An alternate home is for isolated verification, not a live agent launch")
        if not shutil.which("codex"):
            raise SetupError("Install the locked Codex version first")
        environment = dict(os.environ, CODEX_HOME=str(home / ".codex"))
        return subprocess.call(command, env=environment)
    return 0


def inventory(args):
    """Read instruction metadata only; never import config values or repair a home."""
    profile = load_profile(Path(args.profile).expanduser().resolve())
    home = Path(args.home).expanduser().resolve()
    supplied = {}
    for item in args.source:
        name, separator, value = item.partition("=")
        if not separator or name in supplied:
            raise SetupError("--source requires unique repository=checkout entries")
        supplied[name] = Path(value).expanduser().resolve()
    source = supplied.get("agent-skills")
    declaration = next((r for r in profile["repositories"] if r["id"] == "agent-skills"), None)
    reference = None
    if source is not None:
        if not declaration or declaration["revision"] == "self":
            raise SetupError("Inventory comparison needs a pinned agent-skills source")
        if remote_slug(git(source, "remote", "get-url", "origin")) != remote_slug(declaration["url"]):
            raise SetupError("Source remote mismatch: agent-skills")
        reference = declaration["revision"]
        git(source, "cat-file", "-e", reference + "^{commit}")

    def directory_hash(files):
        return digest(encoded({name: digest(data) for name, data in sorted(files.items())}))

    expected = {}
    if source is not None:
        paths = git(source, "ls-tree", "-r", "--name-only", reference, "skills").splitlines()
        for path in paths:
            match = re.fullmatch(r"skills/([^/]+)/SKILL.md", path)
            if match:
                files = {name: data for name, (data, _) in tracked_files(source, reference, "skills/" + match[1]).items()}
                expected[match[1]] = (digest(files["SKILL.md"]), directory_hash(files))
    selected = {s["name"] for s in profile["skills"]}
    installations = []
    for runtime, relative in {"shared-user": ".agents/skills", "codex-user": ".codex/skills",
                              "claude-user": ".claude/skills", "cursor-user": ".cursor/skills"}.items():
        root = home / relative
        for entry in sorted(root.glob("*/SKILL.md")):
            name = entry.parent.name
            linked = entry.parent.is_symlink() or entry.is_symlink()
            files = {}
            if not linked:
                for path in entry.parent.rglob("*"):
                    if (path.is_file() and not path.is_symlink()
                            and not any(p in {".git", "__pycache__", ".DS_Store"} for p in path.relative_to(entry.parent).parts)):
                        files[path.relative_to(entry.parent).as_posix()] = path.read_bytes()
            instruction_hash = digest(entry.read_bytes())
            content_hash = directory_hash(files) if not linked else None
            comparison = "not-compared" if source is None else "local-or-external"
            if name in expected:
                comparison = "matches-source" if (instruction_hash, content_hash) == expected[name] else "differs-from-source"
            installations.append({"runtime": runtime, "name": name, "instruction_sha256": instruction_hash,
                                  "directory_sha256": content_hash, "linked": linked,
                                  "source_comparison": comparison, "selected_by_profile": name in selected,
                                  "restore_policy": profile.get("skill_notes", {}).get(name,
                                      "Pinned selection; preserve existing customisations before installation" if name in selected
                                      else "Review source, rights, dependencies and local purpose before restoring")})
    # Deliberately hash configuration, rather than serialize endpoints, commands,
    # environment values, account identifiers, tokens or permission settings.
    configuration = {}
    for relative in [".codex/AGENTS.md", ".codex/config.toml", ".codex/hooks.json", ".claude/CLAUDE.md",
                     ".claude/settings.json", ".cursor/hooks.json", ".cursor/mcp.json",
                     ".cursor/hooks/thinking-trail-gate.py", ".codex/references/workspaces.md"]:
        path = home / relative
        configuration[relative] = {"exists": path.is_file(), "sha256": digest(path.read_bytes()) if path.is_file() else None}
    commands = {p.relative_to(home).as_posix(): digest(p.read_bytes())
                for p in sorted((home / ".claude/commands").rglob("*.md")) if p.is_file()}
    installed = {i["name"] for i in installations}
    print(json.dumps({"version": 2, "observed_at": datetime.now(timezone.utc).isoformat(),
                      "profile": profile["name"], "comparison_revision": reference,
                      "scope": "Selected user skill directories and named config hashes; no configuration values, sessions or credentials exported.",
                      "skill_installations": installations, "configuration": configuration, "commands": commands,
                      "declared_optional_plugins": profile.get("optional_plugins", []),
                      "selected_skills_not_found_in_user_directories": sorted(selected - installed),
                      "verification_limits": ["Project and plugin skill discovery is not inspected; a missing user copy does not prove runtime absence.",
                                              "Hash differences require review, not automatic replacement. Linked skill directories are not traversed.",
                                              "No model, account, connector, scheduler or backup is exercised."]}, indent=2))
    return 0


def initialize_project(args, profile, path):
    if args.git_name or args.git_email:
        repo_identity({"git_identity": {"name": args.git_name, "email": args.git_email}})
    project = Path(args.project).expanduser().absolute() if args.project else path.parent
    if path != project and project not in path.parents:
        raise SetupError("The profile must be inside its setup project")
    for parent in [project, *project.parents]:
        if parent.is_symlink():
            raise SetupError("Do not initialize through symlink paths")
    if not shutil.which("git"):
        raise SetupError("Install Git before initializing a versioned setup project")
    probe_directory = project
    while not probe_directory.exists():
        probe_directory = probe_directory.parent
    probe = run(["git", "-C", probe_directory, "rev-parse", "--show-toplevel"], check=False)
    existing = bool(probe and probe.returncode == 0)
    git_root = Path(probe.stdout.decode().strip()).resolve() if existing else project
    if args.project and existing and git_root != project.resolve():
        raise SetupError("Choose a separate project directory; this target is nested in another Git repository")
    origin = ""
    if existing:
        origin = git(git_root, "remote", "get-url", "origin", check=False)
    if args.remote:
        requested = remote_slug(args.remote)
        if origin and remote_slug(origin) != requested:
            raise SetupError("Existing origin differs; setup will not replace it")
    ignore = safe(project, ".gitignore")
    before = ignore.read_bytes() if ignore.exists() else b""
    patterns = [".local/", ".cache/", "__pycache__/", ".env", ".env.*", "*.local.json", "queue.sqlite*", "backups/", "state/"]
    additions = [line for line in patterns if line not in before.decode().splitlines()]
    ignored = before + (b"\n" if before and not before.endswith(b"\n") else b"") + ("\n".join(additions) + ("\n" if additions else "")).encode()
    lock = {"format": "workspace-setup-lock-v1", "files": {name: digest((Path(__file__).parent / name).read_bytes()) for name in ["workspace_setup.py", "workspace_profiles.py"]}}
    instructions = ("# Local agent setup project\n\nProfiles and installer.lock.json are versioned setup inputs. Keep credentials, private source bindings, queues, backups and runtime state in ignored .local/ or the separate installation root. The installer lock records exact shared code hashes; apply refuses a different engine.\n\nUse the reviewed shared installer to plan, apply and diagnose this profile. The actual editor workspace is selected with --workspace-root and can be separate from this configuration project. Review the staged files before your first commit. No commit, push or remote is created automatically. A remote can be attached later with git remote add origin <your-url>; review visibility and content before pushing.\n").encode()
    files = {path: (encoded(profile), 0o600), safe(project, "installer.lock.json"): (encoded(lock), 0o644)}
    if not (project / "SETUP.md").exists():
        files[project / "SETUP.md"] = (instructions, 0o644)
    for target, (data, _mode) in files.items():
        safe(project, target.relative_to(project).as_posix())
        if target.exists() and target.read_bytes() != data:
            raise SetupError("Existing setup file differs; preserve and review it: " + str(target))
    if args.write:
        project.mkdir(parents=True, exist_ok=True)
        if not existing:
            run(["git", "init", "-b", "setup/initial", str(project)])
        for target, (data, mode) in files.items():
            if not target.exists():
                atomic_write(target, data, mode)
        if ignored != before or not ignore.exists():
            atomic_write(ignore, ignored, (ignore.stat().st_mode & 0o777) if ignore.exists() else 0o644)
        if not existing:
            if args.git_name and args.git_email:
                git(project, "config", "--local", "user.name", args.git_name)
                git(project, "config", "--local", "user.email", args.git_email)
            run(["git", "-C", project, "add", "--", *[str(p.relative_to(project)) for p in [*files, ignore]]])
        if args.remote and not origin:
            git(git_root, "remote", "add", "origin", args.remote)
    return {"project": str(project), "existing_repository_reused": existing, "local_git": "initialized" if args.write and not existing else "preserved" if existing else "planned",
            "commit_created": False, "remote": args.remote or origin or None, "pushed": False, "first_change": "staged for review" if args.write and not existing else "not staged automatically"}


def verify_installer_lock(path):
    for directory in [path.parent, path.parent.parent]:
        lock = directory / "installer.lock.json"
        if lock.is_file():
            value = json.loads(lock.read_text())
            if value.get("format") != "workspace-setup-lock-v1" or set(value.get("files", {})) != {"workspace_setup.py", "workspace_profiles.py"}:
                raise SetupError("Invalid setup-project installer lock")
            for name, expected in value["files"].items():
                if digest((Path(__file__).parent / name).read_bytes()) != expected:
                    raise SetupError("Shared installer differs from this project's reviewed lock")
            return


def init_profile(args):
    if args.project and not args.profile:
        args.profile = str(Path(args.project).expanduser() / "profiles" / (args.domain + ".json"))
    if not args.profile:
        raise SetupError("Choose --project for a new local Git setup project, or --profile inside an existing one")
    profile = {"version": 1, "name": "my-" + args.domain + "-cursor", "workspace": args.domain, "runtime": "cursor", "home_policy": "isolated",
               "repositories": [], "skills": [], "files": [], "exports": [],
               "executables": [{"name": name} for name in ["git", "python3", "gh", "cursor"]],
               "account_host": "github.com", "account_user": args.account_user,
               "external_requirements": [{"workflow": "Activation", "requirement": "Supply your own authorized sources and policy. Native runtime behavior, connectors and optional capture/scheduling require separate review."}]}
    if args.preset == "pm" or args.with_activity:
        if not args.account_user or not args.git_name or not args.git_email:
            raise SetupError("A repository preset needs your --account-user, --git-name and --git-email")
        profile["default_identity_scope"] = "github.com/"
        profile["default_git_identity"] = {"name": args.git_name, "email": args.git_email}
    if args.preset == "pm":
        profile["repositories"].append({"id": "framework", "url": "https://github.com/ahmedkhaledmohamed/PM-AI-Partner-Framework.git", "revision": "7a3f7c1059e2cc05db006cd00003ac1dc8de15be"})
        profile["skills"] = [{"name": name, "repository": "framework", "prefix": "plugin/skills/"} for name in ["workspace-context", "thought-partner", "writer"]]
        profile["executables"].append({"name": "node", "minimum_major": 18})
    if args.with_activity:
        profile["repositories"].append({"id": "llm-toolkit", "url": "https://github.com/ahmedkhaledmohamed/llm-toolkit.git", "revision": "b2a97f3579a6eae0b238c66c776359dd29212a9a"})
        profile["exports"].append({"repository": "llm-toolkit", "prefix": "tools/activity-review", "target": "tools/activity-review", "include": ["activity_review.py", "core.py", "settings.py", "sources.py", "proposals.py", "worktrees.py", "README.md", "example.json"]})
        profile["activity_review"] = {"domain": args.domain, "owner": args.account_user if args.domain == "personal" else "unconfigured", "source_hosts": ["github.com"] if args.domain == "personal" else [], "timezone": "UTC", "time": "16:30"}
    path = Path(args.profile).expanduser().absolute()
    for parent in [path, *path.parents]:
        if parent.is_symlink():
            raise SetupError("Do not write a profile through symlink paths")
    project = initialize_project(args, profile, path)
    print(json.dumps({"profile": str(path), "preexisting_repository_required": False, "remote_repository_required": False, "written": args.write, "selection": profile, **project}, indent=2))
    return 0


def main(argv=None, profile_directory=None, bootstrap_root=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init", "plan", "apply", "doctor", "start", "inventory"])
    parser.add_argument("--profile")
    parser.add_argument("--environment", choices=["personal", "work"], help="Workspace-local Cursor setup; default legacy profile remains available")
    parser.add_argument("--workspace-root", help="Actual editor workspace; Work must be separate from Personal")
    parser.add_argument("--activity-owner", help="Expected source login; supplied locally, never inferred for Work")
    parser.add_argument("--activity-host", action="append", help="Explicit source hosts for this environment")
    parser.add_argument("--workhub-owner", help="Intended private work inbox sign-in; does not establish authentication")
    parser.add_argument("--root", help="Destination workspace root; not used by inventory")
    parser.add_argument("--home", default=str(Path.home()), help="Destination home; alternate homes are for verification")
    parser.add_argument("--source", action="append", default=[], help="Verified offline source: repository=checkout")
    parser.add_argument("--bindings", help="Machine-local source locations; content is referenced, never imported")
    parser.add_argument("--fetch", action="store_true", help="Explicit network fetch, apply only")
    parser.add_argument("--accounts", action="store_true", help="Read-only account status, doctor only")
    parser.add_argument("--focus")
    parser.add_argument("--task", help="Existing handoff path relative to workspace root")
    parser.add_argument("--launch", action="store_true", help="Start the agent; start otherwise previews")
    parser.add_argument("--preset", choices=["minimal", "pm"], default="minimal", help="Optional profile initializer selection")
    parser.add_argument("--domain", choices=["personal", "work"], default="personal")
    parser.add_argument("--account-user", help="Your expected source login, for init")
    parser.add_argument("--git-name", help="Your Git identity, for init")
    parser.add_argument("--git-email", help="Your Git identity, for init")
    parser.add_argument("--with-activity", action="store_true", help="Include disabled activity tooling in the initialized profile")
    parser.add_argument("--write", action="store_true", help="Write the initialized local profile; init otherwise previews")
    parser.add_argument("--project", help="Local Git setup project to initialize; no pre-existing repository needed")
    parser.add_argument("--remote", help="Optional origin URL for init; never pushed automatically")
    args = parser.parse_args(argv)
    args.bootstrap_root = bootstrap_root
    try:
        if args.command == "init":
            if args.fetch or args.accounts or args.launch:
                raise SetupError("Profile initialization does not fetch, authenticate or launch anything")
            return init_profile(args)
        if args.write:
            raise SetupError("--write is for init only")
        if args.environment:
            if args.profile:
                raise SetupError("Choose --environment or --profile, not both")
            if not profile_directory:
                raise SetupError("Named environments need a supplied profile directory; otherwise use --profile")
            args.profile = str(Path(profile_directory) / (args.environment + ".json"))
            if not args.root:
                args.root = str(Path(args.home).expanduser() / ".local/share/agent-environments" / args.environment)
        else:
            if not args.profile:
                if not profile_directory:
                    raise SetupError("Supply your own --profile; no owner-specific defaults are bundled")
                args.profile = str(Path(profile_directory) / "profile.json")
        verify_installer_lock(Path(args.profile).expanduser().resolve())
        if args.fetch and args.command != "apply":
            raise SetupError("Only apply --fetch may access source remotes")
        if args.accounts and args.command != "doctor":
            raise SetupError("--accounts is doctor-only")
        if args.command == "inventory":
            if args.launch or args.focus or args.task or args.bindings or args.root:
                raise SetupError("Inventory accepts only --profile, --home and offline --source inputs")
            return inventory(args)
        if not args.root:
            raise SetupError("--root is required for this command")
        if args.command == "start":
            if bool(args.focus) == bool(args.task):
                raise SetupError("Choose exactly one of --focus or --task")
            return start(args, Path(args.root).expanduser().resolve(), Path(args.home).expanduser().resolve())
        if args.launch or args.focus or args.task:
            raise SetupError("Launch and task arguments are start-only")
        with tempfile.TemporaryDirectory(prefix="workspace-sources-") as temporary:
            profile, root, home, files, repositories, problems = build(args, Path(temporary))
            if args.command == "doctor":
                return doctor(args, profile, root, home, files, repositories, problems)
            changes, conflicts = preflight(files, repositories, profile.get("_edits"))
            report = {"profile": profile["name"], "changes": changes, "conflicts": conflicts,
                      "source_requirements": problems, "external_requirements": profile.get("external_requirements", []),
                      "local_configuration_updates": [str(p) for p in profile.get("_edits", {})]}
            print(json.dumps(report, indent=2))
            if conflicts or problems:
                return 2
            if args.command == "apply":
                apply(files, repositories, profile.get("_edits"))
            return 0
    except (SetupError, OSError, ValueError, KeyError, TypeError) as error:
        print("workspace-setup: " + str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
