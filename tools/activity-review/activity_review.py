#!/usr/bin/env python3
"""Capture locally, prepare proposals and publish only an explicitly approved version."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import sys
from zoneinfo import ZoneInfo

from core import Queue, ReviewError, require_workspace, run, source_for
from proposals import apply, approve, export_work, propose, show
from settings import load
from sources import GitHub, reconcile
from worktrees import add_worktree, guard_worktree
from capture import artifact_review, artifact_source, artifact_url, consume, hook_preview, record_artifact, session_context, LIMIT


def due(settings, instant):
    schedule = settings.get("schedule", {})
    local = instant.astimezone(ZoneInfo(schedule.get("timezone", "America/Toronto")))
    hour, minute = map(int, schedule.get("time", "16:30").split(":"))
    delta = local.hour * 60 + local.minute - (hour * 60 + minute)
    return local.date().isoformat() if schedule.get("enabled") is True and local.weekday() < 5 and 0 <= delta < 15 else None


def tick(queue, provider, instant=None, notify=False):
    instant = instant or datetime.now(timezone.utc)
    day = due(queue.settings, instant)
    if not day or queue.meta("review-date") == day:
        return {"status": "not due"}
    queue.db.execute("BEGIN IMMEDIATE")
    if queue.meta("review-date") == day:
        queue.db.rollback()
        return {"status": "not due"}
    queue.set_meta("review-date", day)
    queue.db.commit()
    sources = reconcile(queue, provider)
    preparation_failures = 0
    for event in queue.db.execute("SELECT id,repository FROM events WHERE payload IS NOT NULL").fetchall():
        for destination in source_for(queue.settings, event["repository"]).get("destinations", []):
            try:
                propose(queue, event["id"], destination)
            except (ReviewError, OSError, ValueError, subprocess.SubprocessError):
                preparation_failures += 1
    pending = sum(1 for r in queue.db.execute("SELECT status,snooze_until FROM proposals") if r[0] in {"pending", "approved", "stale"} or (r[0] == "snoozed" and r[1] <= instant.isoformat()))
    unmapped = sum(not source_for(queue.settings, r[0]).get("destinations") for r in queue.db.execute("SELECT repository FROM events"))
    failed = sum(s["status"] != "ok" for s in sources)
    attention = pending + unmapped + failed + preparation_failures
    if notify and attention and sys.platform == "darwin":
        message = f'{pending} proposals, {unmapped} unmapped events, {failed} incomplete checks, {preparation_failures} draft failures.'
        run(["osascript", "-e", f'display notification "{message}" with title "Activity review ({queue.settings["workspace"]["id"]})"'])
    return {"status": "review ready" if attention else "no pending updates", "pending": pending, "unmapped": unmapped, "sources": sources, "preparation_failures": preparation_failures, "publication": "none"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ["guard-worktree", "reconcile", "schedule-preview", "status"]:
        commands.add_parser(name)
    for name in ["hook", "hook-preview", "session-start"]:
        commands.add_parser(name).add_argument("--runtime", choices=["cursor", "codex"], default="cursor")
    artifact = commands.add_parser("record-outcome")
    artifact.add_argument("--kind", choices=["google-doc", "web"], required=True)
    artifact.add_argument("--url", required=True)
    artifact.add_argument("--account", required=True)
    artifact.add_argument("--action", choices=["created", "updated", "reviewed", "completed"], required=True)
    artifact.add_argument("--receipt", required=True, help="Local idempotency key, stored only as a hash")
    artifact.add_argument("--workspace-root", action="append", required=True)
    export = commands.add_parser("export-work")
    export.add_argument("--offset", type=int, default=0)
    worktree = commands.add_parser("worktree-add")
    for name in ["repository-root", "repository-name", "task", "branch", "workspace-root"]:
        worktree.add_argument("--" + name, required=True)
    worktree.add_argument("--base", choices=["main", "master"], default="main")
    for name in ["capture", "outcome"]:
        capture = commands.add_parser(name)
        capture.add_argument("url")
        capture.add_argument("--workspace-root", action="append", required=True)
    commands.add_parser("review").add_argument("--id")
    proposal = commands.add_parser("propose")
    proposal.add_argument("event")
    proposal.add_argument("destination")
    proposal.add_argument("--text-file")
    for name in ["approve", "apply", "reject", "snooze"]:
        child = commands.add_parser(name)
        child.add_argument("id")
        child.add_argument("--version", required=True)
        if name == "approve":
            child.add_argument("--public-reviewed", action="store_true")
        if name == "snooze":
            child.add_argument("--until", required=True)
    commands.add_parser("tick").add_argument("--notify", action="store_true")
    args, queue = parser.parse_args(), None
    try:
        settings = load(args.config)
        if args.command == "hook-preview":
            print(json.dumps(hook_preview(settings, args.runtime), indent=2))
            return 0
        if args.command == "schedule-preview":
            print(plistlib.dumps({"Label": "local.activity-review." + settings["workspace"]["id"], "ProgramArguments": [sys.executable, str(Path(__file__).resolve()), "--config", settings["config_path"], "tick", "--notify"], "StartInterval": 300, "RunAtLoad": True}).decode())
            return 0
        if args.command == "session-start":
            event = json.loads(sys.stdin.read(LIMIT))
            print(json.dumps(session_context(settings, event, args.runtime)))
            return 0
        if args.command in {"hook", "tick", "capture", "outcome", "record-outcome", "reconcile", "apply"} and settings.get("enabled") is not True:
            print("{}" if args.command == "hook" else json.dumps({"status": "disabled", "publication": "none"}))
            return 0
        if args.command == "guard-worktree":
            event = json.loads(sys.stdin.read(131072))
            print(json.dumps(guard_worktree(settings, event)))
            return 0
        if args.command == "worktree-add":
            print(json.dumps({"worktree": add_worktree(settings, args.repository_root, args.repository_name, args.task, args.branch, args.base, args.workspace_root)}))
            return 0
        event = None
        if args.command == "hook":
            event = json.loads(sys.stdin.read(LIMIT))
            if not isinstance(event, dict):
                raise ReviewError("Malformed workspace event")
            consume(settings, event, args.runtime)
            print("{}")
            return 0
        elif args.command in {"capture", "outcome", "record-outcome"}:
            require_workspace(settings, args.workspace_root)
        queue = Queue(settings, read_only=args.command == "status")
        provider = None if args.command == "status" else GitHub(settings)
        if args.command in {"capture", "outcome"}:
            queue.observe(args.url, args.workspace_root)
            output = {"event": queue.record(provider.pull(args.url))}
        elif args.command == "reconcile":
            output = {"sources": reconcile(queue, provider)}
        elif args.command == "review":
            output = show(queue, args.id)
            output["artifact_outcomes"] = artifact_review(queue)
            output["artifact_publication"] = "Metadata observations only; not approved or included in Work Hub PR-only packets"
        elif args.command == "record-outcome":
            url = artifact_url(args.kind, args.url)
            artifact_source(settings, args.kind, url, account=args.account)
            if not 1 <= len(args.receipt) <= 200 or any(c in args.receipt for c in "\r\n"):
                raise ReviewError("Choose a short idempotency key")
            output = {"artifact": record_artifact(queue, {"kind": args.kind, "url": url, "account": args.account,
                      "action": args.action, "evidence": "explicit agent receipt after readback"}, args.receipt), "publication": "none"}
        elif args.command == "status":
            output = {"workspace": settings["workspace"]["id"], "capture_enabled": settings.get("enabled") is True,
                      "schedule_enabled": settings.get("schedule", {}).get("enabled") is True,
                      "hook_health": {runtime: queue.meta("hook-health:" + runtime) for runtime in ["cursor", "codex"]},
                      "PR_candidates": queue.db.execute("SELECT count(*) FROM events").fetchone()[0],
                      "artifact_outcomes": queue.db.execute("SELECT count(*) FROM artifact_events").fetchone()[0],
                      "publication": "none"}
        elif args.command == "propose":
            output = {"proposal": propose(queue, args.event, args.destination, Path(args.text_file).read_text() if args.text_file else None)}
        elif args.command == "approve":
            approve(queue, args.id, args.version, args.public_reviewed)
            output = {"status": "approved", "publication": "none"}
        elif args.command == "apply":
            apply(queue, args.id, args.version, provider)
            output = {"status": "applied to local feature worktree", "commit_push_merge": "not performed"}
        elif args.command in {"reject", "snooze"}:
            row = queue.proposal(args.id)
            if row["version"] != args.version or row["status"] in {"applied", "applying", "uncertain"}:
                raise ReviewError("Reload before changing this decision")
            until = None
            if args.command == "snooze":
                until = datetime.fromisoformat(args.until)
                if until.tzinfo is None or until <= datetime.now(timezone.utc):
                    raise ReviewError("Snooze needs a future timestamp with timezone")
                until = until.astimezone(timezone.utc).isoformat()
            with queue.db:
                queue.db.execute("UPDATE proposals SET status=?,approved_at=NULL,snooze_until=? WHERE id=?", ("rejected" if args.command == "reject" else "snoozed", until, args.id))
                queue.receipt(args.id, args.version, args.command)
            output = {"status": "rejected" if args.command == "reject" else "snoozed"}
        elif args.command == "export-work":
            output = export_work(queue, args.offset)
        else:
            output = tick(queue, provider, notify=args.notify)
        print(json.dumps(output, indent=2, ensure_ascii=False))
        return 0
    except (ReviewError, OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        if args.command == "guard-worktree":
            print(json.dumps({"permission": "deny", "user_message": str(exc) if isinstance(exc, ReviewError) else "Cannot verify worktree location; use the workspace worktree-add helper."}))
            return 0
        if args.command in {"hook", "session-start"}:
            print("{}")
            return 0
        print(json.dumps({"error": str(exc) if isinstance(exc, ReviewError) else "Input or dependency unavailable; no publication confirmed"}), file=sys.stderr)
        return 1
    finally:
        if queue:
            queue.close()


if __name__ == "__main__":
    raise SystemExit(main())
