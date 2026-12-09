"""Explicit GET requests and conservative parsing of successful local events."""
from datetime import datetime
import json
import re
import shlex
import subprocess

from core import ReviewError, now, pr_url, run, source_for


class GitHub:
    def __init__(self, settings, execute=run):
        self.settings, self.execute, self.authenticated = settings, execute, set()

    def api(self, host, path):
        if host not in self.authenticated:
            actor = self.execute(["gh", "api", "--hostname", host, "user", "--jq", ".login"])
            if actor.lower() != self.settings["owner"].lower():
                raise ReviewError("Source account does not match the queue owner")
            self.authenticated.add(host)
        return json.loads(self.execute(["gh", "api", "--hostname", host, "-X", "GET", path]))

    def pull(self, url):
        key, number = pr_url(url)
        source_for(self.settings, key)
        host, owner, repo = key.split("/")
        value = self.api(host, f"repos/{owner}/{repo}/pulls/{number}")
        if value.get("user", {}).get("login", "").lower() != self.settings["owner"].lower():
            raise ReviewError("Pull request belongs to another author")
        head = value["head"]["sha"]
        if pr_url(value["html_url"]) != (key, number) or len(head) not in {40, 64} or set(head) - set("0123456789abcdef"):
            raise ReviewError("Source returned mismatched metadata")
        if not isinstance(value["title"], str) or not 0 < len(value["title"]) <= 500 or value["state"] not in {"open", "closed"}:
            raise ReviewError("Invalid pull request metadata")
        datetime.fromisoformat(value["updated_at"].replace("Z", "+00:00"))
        return {"url": "https://" + key + "/pull/" + str(number), "repository": key,
                "number": number, "title": value["title"], "head": head,
                "state": "merged" if value.get("merged_at") else value["state"],
                "draft": bool(value.get("draft")), "updated_at": value["updated_at"]}

def reconcile(queue, provider):
    """Refresh only PRs observed in this workspace; never discover account activity."""
    results = []
    keys = [row[0] for row in queue.db.execute("SELECT DISTINCT repository FROM events")]
    for key in keys:
        source_for(queue.settings, key)
        rows = queue.db.execute("SELECT url FROM events WHERE repository=?", (key,)).fetchall()
        checked, failed = 0, 0
        for row in rows:
            try:
                queue.record(provider.pull(row[0]))
                checked += 1
            except (ReviewError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                failed += 1
        status = "failed" if failed else "ok"
        with queue.db:
            queue.set_meta("source:" + key, {"status": status, "attempted_at": now(), "checked": checked, "failed": failed})
        results.append({"repository": key, "status": status, "checked": checked, "failed": failed})
    return results


def hook_urls(event):
    """Cursor candidates only. No transcripts, MCP results or arbitrary commands."""
    if not isinstance(event, dict):
        return []
    kind = event.get("hook_event_name")
    if kind == "afterShellExecution":
        command, output = event.get("command"), event.get("output")
        # This event has no guaranteed exit code. URLs are unverified candidates.
        if event.get("exit_code", event.get("exitCode", 0)) != 0:
            return []
    elif kind == "postToolUse" and event.get("tool_name") == "Shell":
        tool_input = event.get("tool_input")
        if not isinstance(tool_input, dict):
            return []
        command = tool_input.get("command")
        response = event.get("tool_output")
        if isinstance(response, str):
            try:
                response = json.loads(response)
            except ValueError:
                return []
        if not isinstance(response, dict) or response.get("exitCode") != 0:
            return []
        output = response.get("stdout")
    else:
        return []
    if not isinstance(command, str) or any(c in command for c in ["\n", ";", "|", "&", "`", "$("]):
        return []
    try:
        words = shlex.split(command)
    except ValueError:
        return []
    if len(words) < 3 or words[:3] not in [["gh", "pr", "create"], ["gh", "pr", "merge"]]:
        return []
    if not isinstance(output, str) or len(output) > 65536:
        return []
    return sorted(set(re.findall(r"https://[A-Za-z0-9.-]+/[\w.-]+/[\w.-]+/pull/[1-9][0-9]*\b", output)))
