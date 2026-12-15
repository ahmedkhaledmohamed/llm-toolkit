"""Runtime adapters and metadata-only artifact receipts. Never read transcripts."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import sys
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from core import Queue, ReviewError, digest, encoded, now, pr_url, require_workspace
from sources import hook_urls


LIMIT = 1048576


def object_value(value):
    if isinstance(value, str):
        if len(value) > LIMIT:
            return None
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def result_value(value):
    """Unwrap the documented MCP result; do not inspect free-form tool text."""
    value = object_value(value)
    for _ in range(4):
        if value is None or value.get("isError") is True or value.get("is_error") is True:
            return None
        if isinstance(value.get("structuredContent"), dict):
            value = value["structuredContent"]
        elif isinstance(value.get("content"), list):
            texts = [x.get("text") for x in value["content"] if isinstance(x, dict) and x.get("type") == "text"]
            if len(texts) != 1:
                return None
            value = object_value(texts[0])
        else:
            return value
    return None


def tool_event(event, runtime):
    kind = event.get("hook_event_name")
    if runtime == "codex" and kind == "PostToolUse":
        return event.get("tool_name"), object_value(event.get("tool_input")), event.get("tool_response")
    if runtime == "cursor" and kind == "afterMCPExecution":
        name, server = event.get("tool_name"), event.get("mcp_server_name")
        if isinstance(name, str) and not name.startswith("mcp__") and isinstance(server, str):
            name = "mcp__" + server + "__" + name
        return name, object_value(event.get("tool_input")), event.get("result_json")
    return None, None, None


def shell_event(event, runtime):
    if runtime != "codex":
        return event
    if event.get("hook_event_name") != "PostToolUse" or event.get("tool_name") != "Bash":
        return {}
    arguments, response = object_value(event.get("tool_input")), object_value(event.get("tool_response"))
    if not arguments or not response or type(response.get("exit_code")) is not int:
        return {}
    return {"hook_event_name": "afterShellExecution", "command": arguments.get("command"),
            "output": response.get("output", response.get("aggregated_output", response.get("stdout", ""))),
            "exit_code": response["exit_code"]}


def shell_urls(event, settings):
    """Include an explicit merge URL or numeric PR plus explicit host/repo."""
    if event.get("hook_event_name") == "postToolUse":
        # Keep the original Cursor Shell envelope supported.
        return hook_urls(event)
    if event.get("hook_event_name") != "afterShellExecution" or event.get("exit_code", event.get("exitCode", 0)) != 0:
        return []
    command = event.get("command")
    if not isinstance(command, str) or any(x in command for x in ["\n", ";", "|", "&", "`", "$("]):
        return []
    try:
        words = shlex.split(command)
    except ValueError:
        return []
    if len(words) < 3 or words[:3] not in [["gh", "pr", "create"], ["gh", "pr", "merge"]]:
        return []
    urls = set(hook_urls(event))
    if words[2] == "merge":
        for word in words[3:]:
            try:
                pr_url(word)
                urls.add(word)
            except (ReviewError, ValueError):
                pass
        if len(words) > 3 and re.fullmatch(r"[1-9][0-9]*", words[3]):
            for index, word in enumerate(words[4:], 4):
                repo = words[index + 1] if word in {"--repo", "-R"} and index + 1 < len(words) else word.removeprefix("--repo=") if word.startswith("--repo=") else ""
                parts = repo.split("/")
                if len(parts) == 3 and parts[0] in settings.get("source_hosts", []):
                    urls.add("https://" + repo + "/pull/" + words[3])
    return sorted(urls)


def artifact_url(kind, value):
    if not isinstance(value, str) or len(value) > 2048:
        raise ReviewError("Choose a canonical artifact URL")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.port:
        raise ReviewError("Choose a credential-free HTTPS artifact URL")
    if kind == "google-doc":
        match = re.fullmatch(r"/document/d/([A-Za-z0-9_-]{10,200})(?:/(?:edit|view|preview))?/?", parsed.path)
        if parsed.hostname != "docs.google.com" or not match:
            raise ReviewError("Choose a Google Docs document URL")
        return "https://docs.google.com/document/d/" + match[1] + "/edit"
    if kind != "web" or not re.fullmatch(r"/[A-Za-z0-9_./-]*", parsed.path) or ".." in parsed.path.split("/") or not re.fullmatch(r"[A-Za-z0-9_./-]*", parsed.fragment):
        raise ReviewError("Choose a safe configured web artifact URL")
    # Query strings are never retained: they may contain authentication material.
    return "https://" + parsed.hostname.lower() + (parsed.path or "/") + ("#" + parsed.fragment if parsed.fragment else "")


def sources(settings):
    return settings.get("artifact_sources", [])


def identity_tool(tool):
    return tool.removesuffix("execute_write") + "execute_read"


def artifact_source(settings, kind, url, account=None, tool=None):
    host = urlsplit(url).hostname
    matches = [s for s in sources(settings) if s["kind"] == kind and host in s["hosts"]
               and (account is None or s["account"] == account) and (tool is None or tool in s["mcp_tools"])]
    if len(matches) != 1:
        raise ReviewError("Artifact source account/domain is not uniquely configured")
    return matches[0]


def remember_identity(queue, name, arguments, response):
    if not arguments or arguments.get("name") != "gmail.get_profile":
        return False
    matching = [s for s in sources(queue.settings) if any(identity_tool(t) == name for t in s["mcp_tools"])]
    if not matching:
        return False
    value = result_value(response)
    email = value.get("email") if value else None
    # A mismatched/failed receipt also invalidates any prior proof for this connection.
    proof = {"account": email if any(s["account"] == email for s in matching) else None, "at": now()}
    with queue.db:
        queue.set_meta("artifact-identity:" + name, proof)
    return True


def document_receipt(queue, name, arguments, response):
    if not arguments or arguments.get("name") not in {"gdocs.update_document", "gdocs.create_document"}:
        return None, "not a supported document mutation"
    if not any(name in s["mcp_tools"] for s in sources(queue.settings)):
        return None, "unconfigured document tool"
    value = result_value(response)
    if not value or value.get("status") != "complete":
        return None, "document result incomplete or failed"
    results = value.get("editResults")
    if arguments["name"] == "gdocs.update_document" and (not isinstance(results, list) or not any(x.get("status") == "applied" for x in results if isinstance(x, dict))):
        return None, "no applied document edit"
    identifier = value.get("documentId")
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", identifier):
        return None, "document result has no canonical identity"
    url = artifact_url("google-doc", "https://docs.google.com/document/d/" + identifier + "/edit")
    if arguments["name"] == "gdocs.update_document":
        args = arguments.get("args")
        supplied = args.get("document_id") if isinstance(args, dict) else None
        if isinstance(supplied, str) and re.fullmatch(r"[A-Za-z0-9_-]{10,200}", supplied):
            supplied = "https://docs.google.com/document/d/" + supplied + "/edit"
        if artifact_url("google-doc", supplied) != url:
            return None, "document result identity mismatch"
    source = artifact_source(queue.settings, "google-doc", url, tool=name)
    proof = queue.meta("artifact-identity:" + identity_tool(name), {})
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(proof["at"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        age = -1
    if proof.get("account") != source["account"] or not 0 <= age <= 3600:
        return None, "source identity missing stale or mismatched"
    # Do not retain edit text, title arguments, MCP responses, prompts or identifiers of sessions/tools.
    return {"kind": "google-doc", "url": url, "account": source["account"],
            "action": "updated" if arguments["name"].endswith("update_document") else "created",
            "evidence": "successful tool result after connection identity receipt"}, "document captured"


def record_artifact(queue, item, receipt_key):
    source = artifact_source(queue.settings, item["kind"], item["url"], account=item["account"])
    item = {k: item[k] for k in ["kind", "url", "account", "action", "evidence"]}
    item["domain"] = source["domain"]
    stamp = now()
    day = datetime.now(ZoneInfo(queue.settings.get("schedule", {}).get("timezone", "UTC"))).date().isoformat()
    identifier = digest([item["kind"], item["url"], item["account"], day])
    receipt = digest([identifier, receipt_key])
    with queue.db:
        if queue.db.execute("SELECT 1 FROM artifact_receipts WHERE id=?", (receipt,)).fetchone():
            queue.db.execute("UPDATE artifact_events SET last_observed=? WHERE id=?", (stamp, identifier))
            return identifier
        queue.db.execute("INSERT INTO artifact_receipts VALUES (?,?)", (receipt, identifier))
        prior = queue.db.execute("SELECT payload FROM artifact_events WHERE id=?", (identifier,)).fetchone()
        actions = sorted(set(json.loads(prior[0])["actions"] if prior else []) | {item["action"]})
        item.pop("action")
        item["actions"] = actions
        # Observation is not an independently verified source revision or approval.
        item["verification"] = "observed; review source before publication"
        queue.db.execute("""INSERT INTO artifact_events VALUES (?,?,?,?,1)
            ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,last_observed=excluded.last_observed,observations=observations+1""",
                         (identifier, encoded(item), stamp, stamp))
    return identifier


def health(queue, runtime, accepted, reason):
    value = queue.meta("hook-health:" + runtime, {"received": 0, "accepted": 0})
    reasons = value.setdefault("reasons", {})
    reasons[reason] = reasons.get(reason, 0) + 1
    value.update(received=value["received"] + 1, accepted=value["accepted"] + accepted, last_seen=now(), last_reason=reason)
    with queue.db:
        queue.set_meta("hook-health:" + runtime, value)


def consume(settings, event, runtime):
    if settings.get("enabled") is not True:
        return
    roots = [event.get("cwd")] if runtime == "codex" else event.get("workspace_roots")
    require_workspace(settings, roots)  # Reject other workspaces before any state/health write.
    with_queue = Queue(settings, timeout=0.2)
    try:
        accepted, reason = 0, "no supported outcome"
        shell = shell_event(event, runtime)
        if runtime == "codex" and event.get("tool_name") == "Bash" and not shell:
            reason = "unsupported shell result shape"
        for url in shell_urls(shell, settings):
            try:
                with_queue.observe(url, roots)
                accepted += 1
                reason = "PR candidate captured"
            except (ReviewError, ValueError):
                reason = "PR outside source policy"
        name, arguments, response = tool_event(event, runtime)
        if name and name != "Bash":
            if remember_identity(with_queue, name, arguments, response):
                reason = "source identity receipt checked"
            else:
                try:
                    item, reason = document_receipt(with_queue, name, arguments, response)
                    if item:
                        key = event.get("tool_use_id") or event.get("tool_call_id") or digest(item)
                        record_artifact(with_queue, item, str(key))
                        accepted += 1
                except (ReviewError, ValueError):
                    reason = "artifact outside source policy"
        health(with_queue, runtime, accepted, reason)
    finally:
        with_queue.close()


def artifact_review(queue):
    return [{"id": r["id"], **json.loads(r["payload"]), "first_observed": r["first_observed"],
             "last_observed": r["last_observed"], "observations": r["observations"]}
            for r in queue.db.execute("SELECT * FROM artifact_events ORDER BY last_observed DESC")]


def session_context(settings, event, runtime):
    if settings.get("enabled") is not True or not isinstance(event, dict):
        return {}
    expected = "SessionStart" if runtime == "codex" else "sessionStart"
    if event.get("hook_event_name") != expected:
        return {}
    roots = [event.get("cwd")] if runtime == "codex" else event.get("workspace_roots") or [os.environ.get("CURSOR_PROJECT_DIR")]
    require_workspace(settings, roots)
    command = shlex.join([sys.executable, str(Path(__file__).with_name("activity_review.py").resolve()), "--config", settings["config_path"]])
    context = ("Workspace activity capture is local and metadata-only. Use " + command + " status to check actual hook delivery; configuration alone is not proof. "
               "Before supported Google Docs writes, verify the intended account with gmail.get_profile on the same configured Workspace connection; native capture requires a matching receipt within one hour. "
               "After a successful authorized browser-driven artifact update and its readback, record an explicit receipt using " + command +
               " record-outcome --kind <google-doc|web> --url <canonical-URL> --account <configured-account> --action updated --receipt <unique-key> --workspace-root <actual-originating-root>. "
               "Use only an explicitly configured artifact source. Do not record merely discussed work, failed writes, another workspace's work or private document content. "
               "A receipt does not approve, apply or transfer anything. Document/web receipts are local review metadata, not Work Hub PR-only imports. "
               "New independently opened worktrees need their own project hook installation and native trust review.")
    return ({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
            if runtime == "codex" else {"additional_context": context})


def hook_preview(settings, runtime, tool=None):
    tool = tool or str(Path(__file__).with_name("activity_review.py").resolve())
    command = shlex.join([sys.executable, tool, "--config", settings["config_path"], "hook", "--runtime", runtime])
    guard = shlex.join([sys.executable, tool, "--config", settings["config_path"], "guard-worktree"])
    startup = shlex.join([sys.executable, tool, "--config", settings["config_path"], "session-start", "--runtime", runtime])
    tools = sorted({t for source in sources(settings) for t in source["mcp_tools"]} | {identity_tool(t) for source in sources(settings) for t in source["mcp_tools"]})
    if runtime == "codex":
        handler = {"type": "command", "command": command, "timeout": 5, "statusMessage": "Recording workspace activity metadata"}
        rules = [{"matcher": "^Bash$", "hooks": [{**handler, "async": True}]}]
        if tools:
            # Keep account receipt and the following write ordered; shell capture can be async.
            rules.append({"matcher": "^(?:" + "|".join(re.escape(t) for t in tools) + ")$", "hooks": [handler]})
        return {"hooks": {"PostToolUse": rules, "SessionStart": [{"hooks": [{"type": "command", "command": startup, "timeout": 5}]}]}}
    return {"version": 1, "hooks": {"sessionStart": [{"command": startup, "timeout": 5, "failClosed": False}],
            "afterShellExecution": [{"command": command, "matcher": r"^\s*gh\s+pr\s+(create|merge)(\s|$)", "timeout": 5, "failClosed": False}],
            **({"afterMCPExecution": [{"command": command, "timeout": 5, "failClosed": False}]} if tools else {}),
            "beforeShellExecution": [{"command": guard, "matcher": "git.*worktree.*add", "timeout": 5, "failClosed": True}]}}
