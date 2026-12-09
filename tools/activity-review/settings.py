"""Explicit single-domain source/destination configuration; never credentials."""
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from core import ReviewError, repository


def load(path):
    path = Path(path).expanduser().resolve()
    value = json.loads(path.read_text())
    allowed = {"version", "enabled", "workspace", "source_hosts", "domain", "owner", "state_directory", "repositories", "destinations", "schedule", "workhub_owner"}
    if set(value) - allowed or value.get("version") != 1 or value.get("domain") not in {"work", "personal"}:
        raise ReviewError("Use a single-domain version-1 config without credentials")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", value.get("owner", "")):
        raise ReviewError("Set the intended source account login")
    workspace = value.get("workspace", {})
    if (set(workspace) != {"id", "roots"} or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", workspace.get("id", ""))
            or not isinstance(workspace.get("roots"), list) or not 1 <= len(workspace["roots"]) <= 20):
        raise ReviewError("Choose one workspace identity and its exact root set")
    resolved = []
    for root in workspace["roots"]:
        root_path = Path(root).expanduser()
        if not root_path.is_absolute() or not root_path.is_dir():
            raise ReviewError("Workspace roots must be existing absolute directories")
        resolved.append(str(root_path.resolve(strict=True)))
    if len(set(resolved)) != len(resolved):
        raise ReviewError("Duplicate workspace root")
    workspace["roots"] = sorted(resolved)
    hosts = value.get("source_hosts", [])
    if not isinstance(hosts, list) or any(not isinstance(h, str) or not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", h) for h in hosts):
        raise ReviewError("Choose explicit source hosts for this domain and account")
    roots = value.get("repositories", [])
    if not isinstance(roots, list) or len(roots) > 100:
        raise ReviewError("Select at most 100 explicit repositories")
    keys = set()
    for source in roots:
        if set(source) - {"url", "domain", "destinations"} or source.get("domain") != value["domain"]:
            raise ReviewError("Repository classification must match this queue")
        source["key"] = repository(source["url"])
        if source["key"] in keys:
            raise ReviewError("Duplicate repository mapping")
        keys.add(source["key"])
    targets = value.get("destinations", {})
    if not isinstance(targets, dict):
        raise ReviewError("Name destinations explicitly")
    for name, target in targets.items():
        if (not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name)
                or set(target) - {"kind", "domain", "visibility", "account", "root", "path", "repository", "topic_id"}
                or target.get("domain") != value["domain"] or target.get("account") != value["owner"]):
            raise ReviewError("Destination identity and domain must match the queue")
        visibility = {"work-private"} if value["domain"] == "work" else {"personal-private", "public"}
        if target.get("visibility") not in visibility:
            raise ReviewError("Destination crosses the queue's publication boundary")
        if target.get("kind") == "workhub-topic":
            if value["domain"] != "work" or not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{1,63}", target.get("topic_id", "")):
                raise ReviewError("Work Hub topics require a work queue and stable topic ID")
        elif target.get("kind") == "markdown":
            repository(target.get("repository", ""))
            relative = Path(target.get("path", ""))
            if relative.is_absolute() or ".." in relative.parts or not relative.parts or relative.suffix != ".md":
                raise ReviewError("Markdown targets need a relative .md path")
            if not Path(target.get("root", "")).expanduser().is_absolute():
                raise ReviewError("Choose an absolute destination worktree root")
        else:
            raise ReviewError("Unsupported destination kind")
    for source in roots:
        if any(name not in targets for name in source.get("destinations", [])):
            raise ReviewError("Unknown destination mapping")
    value["repositories"], value["destinations"] = roots, targets
    schedule = value.get("schedule", {})
    if set(schedule) - {"enabled", "timezone", "time"}:
        raise ReviewError("Unsupported schedule setting")
    ZoneInfo(schedule.get("timezone", "America/Toronto"))
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", schedule.get("time", "16:30")):
        raise ReviewError("Use HH:MM for the daily review time")
    state = Path(value["state_directory"]).expanduser()
    if not state.is_absolute() or ".." in state.parts:
        raise ReviewError("Use an absolute private state directory")
    value["state_directory"], value["config_path"] = str(state.absolute()), str(path)
    return value
