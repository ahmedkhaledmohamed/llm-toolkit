"""Private, single-domain activity state and exact-version proposals."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from urllib.parse import urlsplit


class ReviewError(Exception):
    pass


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def source_version(payload):
    # Comments/labels can move updated_at without changing the reviewed PR facts.
    return digest({key: value for key, value in payload.items() if key != "updated_at"})


def now():
    return datetime.now(timezone.utc).isoformat()


def run(arguments, cwd=None):
    result = subprocess.run(arguments, cwd=cwd, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise ReviewError("Required command failed; inspect access separately")
    return result.stdout.strip()


def repository(value):
    parsed = urlsplit(re.sub(r"^git@([^:]+):", r"https://\1/", value))
    parts = parsed.path.removesuffix(".git").strip("/").split("/")
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.port or len(parts) != 2
            or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", p) or p in {".", ".."} for p in parts)):
        raise ReviewError("Use a credential-free repository URL")
    return parsed.hostname.lower() + "/" + "/".join(parts).lower()


def pr_url(value):
    parsed = urlsplit(value)
    match = re.fullmatch(r"/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)/?", parsed.path)
    if not match or parsed.query or parsed.fragment or parsed.scheme != "https":
        raise ReviewError("Use a canonical HTTPS pull request URL")
    return repository("https://" + parsed.netloc + "/" + match[1] + "/" + match[2]), int(match[3])


def source_for(settings, key):
    source = next((s for s in settings["repositories"] if s["key"] == key), None)
    if source is None and key.split("/")[0] in settings.get("source_hosts", []):
        source = {"key": key, "domain": settings["domain"], "destinations": []}
    if source is None:
        raise ReviewError("Unmapped repository; no activity was captured")
    return source


def require_workspace(settings, roots):
    if not isinstance(roots, list) or not roots or any(not isinstance(p, str) or not Path(p).is_absolute() for p in roots):
        raise ReviewError("Capture needs the originating workspace roots")
    actual = [str(Path(p).resolve(strict=True)) for p in roots]
    expected = settings["workspace"]["roots"]
    matched = set()
    for root in actual:
        for parent in expected:
            path, boundary = Path(root), Path(parent)
            if path == boundary:
                matched.add(parent)
                break
            if boundary in path.parents and (path / ".git").is_file():
                if Path(run(["git", "rev-parse", "--show-toplevel"], cwd=path)).resolve() == path:
                    matched.add(parent)
                    break
        else:
            raise ReviewError("Event belongs to another workspace or an unregistered nested root")
    if len(actual) != len(set(actual)) or matched != set(expected):
        raise ReviewError("Event belongs to another or ambiguous workspace")


def binding_hash(settings):
    return digest({k: v for k, v in settings.items() if k not in {"config_path", "enabled", "schedule"}})


class Queue:
    def __init__(self, settings, timeout=10, read_only=False):
        self.settings, self.root = settings, Path(settings["state_directory"])
        current = self.root
        while current != current.parent:
            if current.is_symlink() or (current / ".git").exists():
                raise ReviewError("Keep queues outside Git checkouts and symlink paths")
            current = current.parent
        if not read_only:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.root.exists() and self.root.stat().st_mode & 0o077:
            raise ReviewError("Queue directory must have mode 0700")
        database = self.root / "queue.sqlite"
        if database.is_symlink():
            raise ReviewError("Queue database cannot be a symlink")
        if database.exists() and database.stat().st_mode & 0o077:
            raise ReviewError("Queue database must have mode 0600")
        identity = encoded({"domain": settings["domain"], "owner": settings["owner"], "workspace": settings["workspace"]})
        if read_only:
            if not database.is_file():
                raise ReviewError("Queue is not initialized; status did not create state")
            self.db = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=timeout)
            self.db.row_factory = sqlite3.Row
            try:
                self.db.execute("PRAGMA query_only=ON")
                self.db.execute("BEGIN")
                row = self.db.execute("SELECT value FROM metadata WHERE key='identity'").fetchone()
                if row is None or row[0] != identity:
                    raise ReviewError("State directory belongs to another workspace, domain or account")
            except Exception:
                self.db.close()
                raise
            return
        previous = os.umask(0o077)
        try:
            self.db = sqlite3.connect(database, timeout=timeout)
        finally:
            os.umask(previous)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY,repository TEXT,number INTEGER,
                url TEXT,payload TEXT,version TEXT,observed_at TEXT,needs_refresh INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS proposals(id TEXT PRIMARY KEY,event_id TEXT,destination TEXT,
                payload TEXT,version TEXT,status TEXT,approved_at TEXT,updated_at TEXT,snooze_until TEXT);
            CREATE TABLE IF NOT EXISTS receipts(id INTEGER PRIMARY KEY,proposal_id TEXT,version TEXT,
                action TEXT,at TEXT,detail TEXT);
            CREATE TABLE IF NOT EXISTS artifact_events(id TEXT PRIMARY KEY,payload TEXT,
                first_observed TEXT,last_observed TEXT,observations INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS artifact_receipts(id TEXT PRIMARY KEY,event_id TEXT);
        """)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO metadata VALUES ('identity',?)", (identity,))
        if self.db.execute("SELECT value FROM metadata WHERE key='identity'").fetchone()[0] != identity:
            self.db.close()
            raise ReviewError("State directory belongs to another workspace, domain or account")

    def close(self):
        self.db.close()

    def meta(self, key, default=None):
        row = self.db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", (key, encoded(value)))

    def observe(self, url, workspace_roots):
        require_workspace(self.settings, workspace_roots)
        key, number = pr_url(url)
        source_for(self.settings, key)
        canonical = "https://" + key + "/pull/" + str(number)
        identifier = digest(canonical)
        with self.db:
            self.db.execute("""INSERT INTO events(id,repository,number,url,observed_at) VALUES (?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET observed_at=excluded.observed_at,needs_refresh=1""",
                            (identifier, key, number, canonical, now()))
        return identifier

    def record(self, payload):
        key, number = pr_url(payload["url"])
        source_for(self.settings, key)
        identifier = digest("https://" + key + "/pull/" + str(number))
        if not self.db.execute("SELECT 1 FROM events WHERE id=?", (identifier,)).fetchone():
            raise ReviewError("Capture this PR from its originating workspace before refreshing")
        version = source_version(payload)
        with self.db:
            prior = self.db.execute("SELECT version FROM events WHERE id=?", (identifier,)).fetchone()[0]
            if prior != version:
                self.db.execute("UPDATE proposals SET status='stale',approved_at=NULL WHERE event_id=? AND status NOT IN ('applied','applying','uncertain')", (identifier,))
            if prior != version:
                self.db.execute("UPDATE events SET payload=?,version=? WHERE id=?", (encoded(payload), version, identifier))
            self.db.execute("UPDATE events SET needs_refresh=0 WHERE id=?", (identifier,))
        return identifier

    def event(self, identifier):
        row = self.db.execute("SELECT * FROM events WHERE id=?", (identifier,)).fetchone()
        if row is None or row["payload"] is None:
            raise ReviewError("Refresh source metadata before proposing an update")
        return dict(row)

    def proposal(self, identifier):
        row = self.db.execute("SELECT * FROM proposals WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ReviewError("Proposal not found")
        return dict(row)

    def receipt(self, identifier, version, action, detail=""):
        self.db.execute("INSERT INTO receipts(proposal_id,version,action,at,detail) VALUES (?,?,?,?,?)", (identifier, version, action, now(), detail))
