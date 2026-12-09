"""Workspace-local Personal/Work bindings for the existing restore engine."""
import json
from pathlib import Path
import plistlib
import re
import shlex
import subprocess
import sys


def encoded(value):
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def prepare_activity(args, profile, root, workspace, files, safe, error):
    environment, options = profile["workspace"], profile["activity_review"]
    if options.get("domain") not in {"personal", "work"}:
        raise error("An activity profile must declare its domain")
    config = safe(root, ".local/activity-review.json")
    if config.exists():
        activity = json.loads(config.read_text())
        if activity.get("owner") == "unconfigured" and not activity.get("source_hosts") and args.activity_owner and args.activity_host:
            profile.setdefault("_edits", {})[config] = config.read_bytes()
            profile["_binding_update"] = True
            activity["owner"], activity["source_hosts"] = args.activity_owner, args.activity_host
            if args.workhub_owner:
                activity["workhub_owner"] = args.workhub_owner
        if (activity.get("domain") != options["domain"] or activity.get("workspace") != {"id": environment, "roots": [str(workspace)]}
                or (args.activity_owner and args.activity_owner != activity.get("owner"))
                or (args.activity_host and args.activity_host != activity.get("source_hosts"))
                or (args.workhub_owner and args.workhub_owner != activity.get("workhub_owner"))):
            raise error("Existing activity bindings differ; preserve them and review the intended profile")
    else:
        activity = {"version": 1, "enabled": False, "workspace": {"id": environment, "roots": [str(workspace)]},
                    "domain": options["domain"], "owner": args.activity_owner or options.get("owner", "unconfigured"),
                    "source_hosts": args.activity_host or options.get("source_hosts", []),
                    "state_directory": str(root / ".local/activity-queue"), "repositories": [], "destinations": {},
                    "schedule": {"enabled": False, "timezone": options.get("timezone", "UTC"), "time": options.get("time", "16:30")}}
        if args.workhub_owner:
            activity["workhub_owner"] = args.workhub_owner
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", activity.get("owner", ""))
            or not isinstance(activity.get("source_hosts"), list)
            or any(not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", host) for host in activity["source_hosts"])):
        raise error("Activity source login and hosts must be explicit metadata, never credentials")
    files[config] = (encoded(activity), 0o600)
    tool = root / "tools/activity-review/activity_review.py"
    command = lambda action: shlex.join([sys.executable, str(tool), "--config", str(config), action])
    hooks = {"version": 1, "hooks": {
        "afterShellExecution": [{"command": command("hook"), "matcher": r"^\s*gh\s+pr\s+(create|merge)(\s|$)", "timeout": 5, "failClosed": False}],
        "beforeShellExecution": [
            {"command": command("guard-worktree"), "matcher": "git.*worktree.*add", "timeout": 5, "failClosed": True},
        ]}}
    if profile.get("contribution_gate"):
        hooks["hooks"]["beforeShellExecution"].insert(0, {"command": shlex.join([sys.executable, str(safe(root, profile["contribution_gate"])), "cursor"]), "matcher": "git.*push|gh.*pr.*create|gh.*api.*pulls", "timeout": 10, "failClosed": True})
    files[safe(root, ".local/cursor-hooks.preview.json")] = (encoded(hooks), 0o600)
    job = {"Label": "local.activity-review." + environment, "ProgramArguments": [sys.executable, str(tool), "--config", str(config), "tick", "--notify"], "StartInterval": 300, "RunAtLoad": True}
    files[safe(root, ".local/launchd.preview.plist")] = (plistlib.dumps(job), 0o600)


def prepare_environment(args, profile, root, home, workspace, files, safe, error):
    environment = profile["workspace"]
    if profile.get("activity_review"):
        prepare_activity(args, profile, root, workspace, files, safe, error)
    marker = root / ".workspace-restore.json"
    managed = json.loads(marker.read_text()).get("files", {}) if marker.exists() else {}
    if not (workspace / "WORKSPACE.md").exists() or str(workspace / "WORKSPACE.md") in managed:
        files[safe(workspace, "WORKSPACE.md")] = (("# " + environment.capitalize() + " workspace\n\nRead the named task and applicable repository instructions. Local source bindings and component paths are in the separate environment installation's routes.json and .local/sources.json. Setup does not copy private source content or authenticate services. Keep task handoffs in existing working documents.\n").encode(), 0o644)
    if not (workspace / "AGENTS.md").exists() or str(workspace / "AGENTS.md") in managed:
        files[safe(workspace, "AGENTS.md")] = (("# Workspace instructions\n\nRead WORKSPACE.md, then only the selected task and source route. Follow the applicable workspace/repository instructions and contribution requirements. Human approval is required before applying updates or publishing; setup does not grant that authority.\n").encode(), 0o644)
    # Keep derived local skills/rules and nested worktrees out of the parent Git repo.
    if workspace.exists():
        probe = subprocess.run(["git", "-C", str(workspace), "rev-parse", "--git-path", "info/exclude"], capture_output=True, text=True)
        if probe.returncode == 0:
            exclude = Path(probe.stdout.strip())
            if not exclude.is_absolute():
                exclude = workspace / exclude
            exclude = exclude.absolute()
            for parent in [exclude, *exclude.parents]:
                if parent.is_symlink():
                    raise error("Do not replace a symlinked local Git exclusion file")
            before = exclude.read_bytes() if exclude.exists() else b""
            lines = before.decode().splitlines()
            patterns = ["/.worktrees/"]
            for path in files:
                if workspace in path.parents:
                    relative = path.relative_to(workspace).parts
                    if len(relative) >= 3 and relative[:2] == (".cursor", "skills"):
                        patterns.append("/.cursor/skills/" + relative[2] + "/")
                    elif len(relative) >= 3 and relative[:2] == (".cursor", "rules"):
                        patterns.append("/" + "/".join(relative))
            additions = sorted(set(patterns) - set(lines))
            if additions:
                after = before + (b"\n" if before and not before.endswith(b"\n") else b"") + ("\n".join(additions) + "\n").encode()
                profile.setdefault("_edits", {})[exclude] = before
            else:
                after = before
            files[exclude] = (after, (exclude.stat().st_mode & 0o777) if exclude.exists() else 0o644)


def environment_findings(profile, root, accounts=False):
    findings = []
    if not profile.get("activity_review"):
        return findings
    config = root / ".local/activity-review.json"
    if not config.is_file():
        return ["Activity source bindings not installed"]
    activity = json.loads(config.read_text())
    if activity.get("owner") == "unconfigured" or not activity.get("source_hosts"):
        findings.append("Activity source account/hosts remain unconfigured; capture and schedules stay disabled")
    if accounts and activity.get("owner") != "unconfigured":
        for host in activity.get("source_hosts", []):
            result = subprocess.run(["gh", "api", "--hostname", host, "user", "--jq", ".login"], capture_output=True, text=True)
            if result.returncode or result.stdout.strip() != activity["owner"]:
                findings.append("Activity source identity is not verified for " + host)
    return findings
