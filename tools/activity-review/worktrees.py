"""Workspace-local worktree targets and a guard for ordinary Git shell commands."""
from pathlib import Path
import argparse
import json
import re
import shlex
import sys

from core import ReviewError, require_workspace, run


def within(path, root):
    return path == root or root in path.parents


def checked_target(settings, path, cwd=None):
    if not isinstance(path, str) or not path or any(c in path for c in ["$", "`", "\x00"]):
        raise ReviewError("Use a literal worktree path inside this workspace")
    target = Path(path).expanduser()
    if not target.is_absolute():
        if not cwd or not Path(cwd).is_absolute():
            raise ReviewError("Relative worktree paths need the command's absolute working directory")
        target = Path(cwd) / target
    target = target.resolve()
    if not any(within(target, Path(root)) and target != Path(root) for root in settings["workspace"]["roots"]):
        raise ReviewError("Create worktrees inside the originating workspace directory")
    return target


def planned_target(settings, repository_name, task, workspace_root):
    require_workspace(settings, [workspace_root])
    for value in [repository_name, task]:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", value) or value in {".", ".."}:
            raise ReviewError("Use simple repository and task names")
    roots = settings["workspace"]["roots"]
    root = next(Path(p) for p in roots if within(Path(workspace_root).resolve(), Path(p)))
    return checked_target(settings, str(root / ".worktrees" / repository_name / task))


def add_worktree(settings, source_root, repository_name, task, branch, base, workspace_root):
    target = planned_target(settings, repository_name, task, workspace_root)
    if branch in {"main", "master"} or branch.startswith("-"):
        raise ReviewError("Choose a feature branch")
    run(["git", "check-ref-format", "--branch", branch])
    if base not in {"main", "master"}:
        raise ReviewError("Choose the repository's main or master target branch")
    source = Path(source_root).expanduser().resolve(strict=True)
    if Path(run(["git", "rev-parse", "--show-toplevel"], cwd=source)).resolve() != source:
        raise ReviewError("Choose the repository root explicitly")
    for root in settings["workspace"]["roots"]:
        workspace = Path(root)
        if (workspace / ".git").exists() and within(target, workspace):
            try:
                run(["git", "check-ignore", str(target)], cwd=workspace)
            except ReviewError:
                raise ReviewError("Ignore .worktrees/ in the parent Git checkout before creating nested worktrees") from None
    # Fetch before selecting the base; no reset, checkout or edits to the source tree.
    run(["git", "fetch", "origin", "refs/heads/" + base + ":refs/remotes/origin/" + base], cwd=source)
    if target.exists():
        raise ReviewError("The proposed worktree target already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    checked_target(settings, str(target))
    run(["git", "worktree", "add", "-b", branch, str(target), "origin/" + base], cwd=source)
    if settings.get("capture_runtimes"):
        from setup_activity_review import install_hooks
        for runtime in settings["capture_runtimes"]:
            try:
                install_hooks(argparse.Namespace(config=settings["config_path"], workspace_root=str(target), runtime=runtime, apply=True))
            except (ReviewError, OSError, ValueError) as exc:
                # Preserve the valid new worktree even when tracked/custom hooks need review.
                print(json.dumps({"worktree": str(target), "runtime": runtime, "capture": "needs separate hook review", "reason": str(exc)}), file=sys.stderr)
    return str(target)


def guard_worktree(settings, event):
    """Guard direct Git and simple shell compound commands, not arbitrary code."""
    if not isinstance(event, dict) or not isinstance(event.get("command"), str):
        raise ReviewError("Cannot verify the worktree command")
    lexer = shlex.shlex(event["command"], posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    segments, segment = [], []
    for word in lexer:
        if word and all(c in ";&|()\n" for c in word):
            segments.append(segment)
            segment = []
        else:
            segment.append(word)
    segments.append(segment)
    for words in segments:
        if words and words[0] in {"command", "exec"}:
            words = words[1:]
        if not words or Path(words[0]).name != "git":
            continue
        try:
            at = next(i for i in range(1, len(words) - 1) if words[i:i + 2] == ["worktree", "add"])
        except StopIteration:
            continue
        require_workspace(settings, event.get("workspace_roots"))
        cwd, index = event.get("cwd"), 1
        while index < at:
            flag = words[index]
            if flag == "-C" and index + 1 < at:
                directory = Path(words[index + 1]).expanduser()
                if not directory.is_absolute():
                    if not cwd:
                        raise ReviewError("Cannot resolve Git's relative working directory")
                    directory = Path(cwd) / directory
                cwd, index = str(directory.resolve()), index + 2
            elif flag in {"-c", "--git-dir", "--work-tree"} and index + 1 < at:
                index += 2
            elif flag in {"--no-pager", "--bare"} or flag.startswith(("--git-dir=", "--work-tree=")):
                index += 1
            else:
                raise ReviewError("Use the workspace worktree-add helper for this Git command")
        args, index, target = words[at + 2:], 0, None
        while index < len(args):
            flag = args[index]
            if flag == "--":
                target = args[index + 1] if index + 1 < len(args) else None
                break
            if flag in {"-b", "-B", "--reason"}:
                index += 2
            elif flag in {"-f", "--force", "--detach", "-d", "--lock", "--checkout", "--no-checkout", "--guess-remote", "--no-guess-remote", "--track", "--no-track", "-q", "--quiet"} or flag.startswith("--track="):
                index += 1
            elif flag.startswith("-"):
                raise ReviewError("Use the workspace worktree-add helper for unsupported options")
            else:
                target = flag
                break
        checked_target(settings, target, cwd)
    return {"permission": "allow"}
