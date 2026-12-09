"""Review, approval and narrowly scoped local document publication."""
import difflib
import json
import os
from pathlib import Path
import re
import tempfile

from core import ReviewError, binding_hash, digest, encoded, now, repository, run, source_for, source_version


def markdown_target(settings, name, require_feature=False):
    target = settings["destinations"][name]
    root = Path(target["root"]).expanduser().resolve()
    if Path(run(["git", "rev-parse", "--show-toplevel"], cwd=root)).resolve() != root:
        raise ReviewError("Destination must be the configured repository root")
    if repository(run(["git", "remote", "get-url", "origin"], cwd=root)) != repository(target["repository"]):
        raise ReviewError("Destination repository does not match its mapping")
    if require_feature:
        branch = run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"], cwd=root)
        if branch in {"main", "master"} or not (root / ".git").is_file():
            raise ReviewError("Apply only in an isolated feature worktree")
    path = root / target["path"]
    if path.resolve() != path.absolute() or not path.is_file() or path.stat().st_size > 262144:
        raise ReviewError("Choose an existing non-symlink Markdown file below 256 KiB")
    content = path.read_text()
    if "\x00" in content:
        raise ReviewError("Destination is not a text document")
    return path, content


def fact_line(payload):
    title = payload["title"].replace("\n", " ").replace("[", "\\[").replace("]", "\\]")
    return f"- {payload['updated_at'][:10]}: [{title}]({payload['url']}) — PR {payload['state']}; head `{payload['head'][:12]}`.\n"


def propose(queue, event_id, destination, replacement=None):
    event = queue.event(event_id)
    if destination not in source_for(queue.settings, event["repository"]).get("destinations", []):
        raise ReviewError("Source is not mapped to that destination")
    target, source = queue.settings["destinations"][destination], json.loads(event["payload"])
    identifier = digest([event_id, destination])
    prior = queue.db.execute("SELECT version,status,payload FROM proposals WHERE id=?", (identifier,)).fetchone()
    if prior and prior[1] in {"applying", "uncertain"}:
        raise ReviewError("Interrupted apply needs reconciliation")
    if prior and replacement is None and prior[1] in {"applied", "rejected"} and json.loads(prior[2])["source_version"] == event["version"]:
        return identifier
    before, after = None, replacement if replacement is not None else fact_line(source)
    if target["kind"] == "markdown":
        _, before = markdown_target(queue.settings, destination)
        marker = f"<!-- activity-review:{event_id}:{event['version']} -->"
        if replacement is None:
            if marker in before:
                return None
            after = before.rstrip() + "\n\n" + after + marker + "\n"
    if prior and replacement is None and prior[1] in {"pending", "approved", "snoozed"}:
        previous = json.loads(prior[2])
        if (previous["source_version"] == event["version"] and previous["before"] == before
                and previous["binding"] == binding_hash(queue.settings)):
            return identifier
    if not isinstance(after, str) or not after.strip() or len(after) > 262144:
        raise ReviewError("Proposed text is empty or oversized")
    payload = {"domain": queue.settings["domain"], "owner": queue.settings["owner"],
               "binding": binding_hash(queue.settings), "source": source, "source_version": event["version"],
               "destination": {"id": destination, **target}, "before": before, "after": after}
    version = digest(payload)
    if prior and prior[0] == version:
        return identifier
    with queue.db:
        queue.db.execute("INSERT OR REPLACE INTO proposals VALUES (?,?,?,?,?,'pending',NULL,?,NULL)", (identifier, event_id, destination, encoded(payload), version, now()))
    return identifier


def approve(queue, identifier, version, public_reviewed=False):
    row = queue.proposal(identifier)
    payload = json.loads(row["payload"])
    if row["version"] != version or row["status"] not in {"pending", "snoozed"}:
        raise ReviewError("Review the current pending proposal version")
    if payload["destination"]["visibility"] == "public" and not public_reviewed:
        raise ReviewError("Public export needs explicit sanitization review")
    if payload["binding"] != binding_hash(queue.settings):
        raise ReviewError("Mapping changed; prepare a new proposal")
    with queue.db:
        queue.db.execute("UPDATE proposals SET status='approved',approved_at=?,updated_at=? WHERE id=? AND version=?", (now(), now(), identifier, version))
        queue.receipt(identifier, version, "approved", "public-export-reviewed" if public_reviewed else "private-destination")


def atomic_document(path, content):
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as output:
            output.write(content)
        os.chmod(temporary, path.stat().st_mode & 0o777)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def apply(queue, identifier, version, provider):
    row = queue.proposal(identifier)
    payload = json.loads(row["payload"])
    if row["status"] != "approved" or row["version"] != version:
        raise ReviewError("Apply needs approval of this exact version")
    if payload["destination"]["kind"] != "markdown":
        raise ReviewError("Review topic proposals in the signed-in Work Hub")
    if payload["binding"] != binding_hash(queue.settings):
        raise ReviewError("Configuration changed; prepare and review again")
    fresh = provider.pull(payload["source"]["url"])
    queue.record(fresh)
    if source_version(fresh) != payload["source_version"]:
        raise ReviewError("Source changed; prior approval is stale")
    path, current = markdown_target(queue.settings, row["destination"], require_feature=True)
    if current != payload["before"]:
        with queue.db:
            queue.db.execute("UPDATE proposals SET status='stale',approved_at=NULL WHERE id=?", (identifier,))
        raise ReviewError("Destination changed; approval is stale")
    with queue.db:
        if not queue.db.execute("UPDATE proposals SET status='applying' WHERE id=? AND status='approved' AND version=?", (identifier, version)).rowcount:
            raise ReviewError("Another writer claimed this approval")
    written = False
    try:
        backup = queue.root / "backups"
        backup.mkdir(mode=0o700, exist_ok=True)
        previous = os.umask(0o077)
        try:
            (backup / (version + ".md")).write_text(current)
        finally:
            os.umask(previous)
        if path.read_text() != current:
            raise ReviewError("Destination changed during apply")
        atomic_document(path, payload["after"])
        written = True
        with queue.db:
            queue.db.execute("UPDATE proposals SET status='applied',updated_at=? WHERE id=?", (now(), identifier))
            queue.receipt(identifier, version, "applied", "Local worktree only; no commit, push or merge")
    except Exception:
        with queue.db:
            queue.db.execute("UPDATE proposals SET status=? WHERE id=?", ("uncertain" if written else "stale", identifier))
        raise


def show(queue, identifier=None):
    rows = [queue.proposal(identifier)] if identifier else [dict(r) for r in queue.db.execute("SELECT * FROM proposals ORDER BY updated_at DESC")]
    result = []
    for row in rows:
        payload = json.loads(row["payload"])
        item = {"id": row["id"], "version": row["version"], "status": row["status"], "snooze_until": row["snooze_until"], **payload}
        item["diff"] = "".join(difflib.unified_diff((payload["before"] or "").splitlines(True), payload["after"].splitlines(True), fromfile="current", tofile="proposed"))
        result.append(item)
    keys = {r[0] for r in queue.db.execute("SELECT DISTINCT repository FROM events")}
    return {"workspace": queue.settings["workspace"]["id"], "domain": queue.settings["domain"], "proposals": result,
            "events": [{"id": r["id"], "url": r["url"], "needs_refresh": bool(r["needs_refresh"]), "mapped": bool(source_for(queue.settings, r["repository"]).get("destinations"))} for r in queue.db.execute("SELECT * FROM events")],
            "source_checks": {key: queue.meta("source:" + key, {"status": "not checked"}) for key in sorted(keys)}}


def export_work(queue, offset=0):
    if not isinstance(offset, int) or offset < 0:
        raise ReviewError("Export offset must be a non-negative number")
    if queue.settings["domain"] != "work":
        raise ReviewError("Personal activity cannot be exported to Work Hub")
    owner = queue.settings.get("workhub_owner", "")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+", owner):
        raise ReviewError("Set the intended Work Hub sign-in identity")
    proposals = []
    for row in queue.db.execute("SELECT * FROM proposals WHERE status IN ('pending','approved','snoozed') ORDER BY id"):
        payload = json.loads(row["payload"])
        if payload["destination"]["kind"] == "workhub-topic":
            proposals.append({"id": row["id"], "version": row["version"], "source": payload["source"], "topicId": payload["destination"]["topic_id"], "text": payload["after"]})
    for row in queue.db.execute("SELECT * FROM events WHERE payload IS NOT NULL ORDER BY id"):
        if not source_for(queue.settings, row["repository"]).get("destinations"):
            source = json.loads(row["payload"])
            proposals.append({"id": digest([row["id"], "unmapped"]), "version": digest([queue.settings["workspace"]["id"], row["version"], "unmapped"]),
                              "source": source, "topicId": None, "text": fact_line(source)})
    return {"format": "activity-review-v1", "workspace": queue.settings["workspace"]["id"], "domain": "work", "owner": owner.lower(), "generatedAt": now(), "proposals": proposals[offset:offset + 100]}
