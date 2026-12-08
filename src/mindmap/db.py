"""SQLite connection and schema."""

from __future__ import annotations

import os
import platform
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- One row per conversation (Claude Code session, Desktop chat, claude.ai chat).
CREATE TABLE IF NOT EXISTS chats (
    id          TEXT PRIMARY KEY,          -- cc:<session>, desk:<uuid>, ai:<uuid>
    source      TEXT NOT NULL,             -- claude-code | claude-desktop | claude-ai
    session_id  TEXT,                      -- Claude Code session id, if any
    title       TEXT,
    summary     TEXT,
    url         TEXT,                      -- https://claude.ai/chat/<uuid> when known
    resume_cmd  TEXT,                      -- claude --resume <id> for Claude Code
    project     TEXT,                      -- working directory for Claude Code
    models      TEXT NOT NULL DEFAULT '[]',-- JSON array of model ids seen
    resolved    INTEGER NOT NULL DEFAULT 1,-- 0 = link not yet known (Desktop chat)
    started_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    ended_at    TEXT
);

-- Keywords / entities. Labels are unique after normalisation.
CREATE TABLE IF NOT EXISTS nodes (
    id          INTEGER PRIMARY KEY,
    label       TEXT NOT NULL,
    norm_label  TEXT NOT NULL UNIQUE,
    type        TEXT NOT NULL,
    url         TEXT,
    summary     TEXT,
    alias_of    INTEGER REFERENCES nodes(id) ON DELETE SET NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS nodes_type ON nodes(type);
CREATE INDEX IF NOT EXISTS nodes_alias ON nodes(alias_of);

-- Chat <-> node.
CREATE TABLE IF NOT EXISTS mentions (
    chat_id     TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    node_id     INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    count       INTEGER NOT NULL DEFAULT 1,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    PRIMARY KEY (chat_id, node_id)
);
CREATE INDEX IF NOT EXISTS mentions_node ON mentions(node_id);

-- Node -> node relationships decided by Claude.
CREATE TABLE IF NOT EXISTS edges (
    id          INTEGER PRIMARY KEY,
    src         INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    dst         INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    relation    TEXT NOT NULL,
    weight      REAL NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE (src, dst, relation)
);
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst);

-- Which chats asserted an edge.
CREATE TABLE IF NOT EXISTS edge_chats (
    edge_id     INTEGER NOT NULL REFERENCES edges(id) ON DELETE CASCADE,
    chat_id     TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    PRIMARY KEY (edge_id, chat_id)
);

-- Trimmed nodes may not reconnect to what they were attached to when trimmed:
-- a related entity (kind 'node', ref = its normalised label) or a chat that
-- mentioned them (kind 'chat', ref = chat id). Anywhere else they may come back.
CREATE TABLE IF NOT EXISTS trim_blocks (
    norm_label  TEXT NOT NULL,
    label       TEXT NOT NULL,
    kind        TEXT NOT NULL,             -- node | chat
    ref         TEXT NOT NULL,
    ref_label   TEXT,
    trimmed_at  TEXT NOT NULL,
    PRIMARY KEY (norm_label, kind, ref)
);

-- Every Claude Code session seen by the hooks, recorded or not (used by the
-- importer to find sessions that were never recorded).
CREATE TABLE IF NOT EXISTS sessions (
    session_id      TEXT PRIMARY KEY,
    cwd             TEXT,
    transcript_path TEXT,
    started_at      TEXT NOT NULL,
    ended_at        TEXT,
    end_reason      TEXT
);

-- Conversations waiting for Claude to extract keywords (backfill). Holds only
-- a reference to the source (transcript file or export + conversation id),
-- never transcript text: the digest is built on demand.
CREATE TABLE IF NOT EXISTS import_queue (
    chat_id      TEXT PRIMARY KEY REFERENCES chats(id) ON DELETE CASCADE,
    source_kind  TEXT NOT NULL,            -- claude-code-transcript | claude-ai-export
    source_path  TEXT NOT NULL,
    source_ref   TEXT,                     -- conversation uuid inside an export
    status       TEXT NOT NULL DEFAULT 'pending',  -- pending | done | skipped
    queued_at    TEXT NOT NULL,
    finished_at  TEXT
);
CREATE INDEX IF NOT EXISTS import_queue_status ON import_queue(status);

-- Counts of writes the secret guard rejected. Never stores the rejected value.
CREATE TABLE IF NOT EXISTS guard_log (
    id          INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,
    chat_id     TEXT,
    field       TEXT NOT NULL,
    reason      TEXT NOT NULL
);
"""


class ForeignHostError(RuntimeError):
    """The database belongs to a different operating system (e.g. a Linux VM over a folder mount)."""


def _host_id() -> str:
    return platform.system()


def check_host(path: Path) -> None:
    """Refuse to open the database from a different OS than the one that owns it.

    SQLite WAL coordinates readers and writers through shared memory (the -shm
    file). That does not work across a VM's folder mount, so a Linux VM opening
    a macOS-owned database while the Mac side has it open can corrupt it. The
    owner OS is kept in a sidecar file, checked before SQLite touches anything.
    Set MINDMAP_ALLOW_FOREIGN_HOST=1 to override (only when nothing else has the
    database open).
    """
    marker = path.with_name(path.name + ".host")
    try:
        owner = marker.read_text().strip()
    except FileNotFoundError:
        owner = ""
    if owner and owner != _host_id() and os.environ.get("MINDMAP_ALLOW_FOREIGN_HOST") != "1":
        raise ForeignHostError(
            f"The mind-map database belongs to {owner} and this is {_host_id()}. Opening it across "
            "a VM or network mount can corrupt it. Record through the mind-map MCP server instead."
        )
    if not owner:
        marker.write_text(_host_id() + "\n")
        os.chmod(marker, 0o600)


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring older databases up to SCHEMA_VERSION (additive changes only)."""
    if "imported" not in _columns(conn, "chats"):
        # 1 = created by an importer: its timestamps and models come from the
        # source, so later tool calls don't overwrite them with "now".
        conn.execute("ALTER TABLE chats ADD COLUMN imported INTEGER NOT NULL DEFAULT 0")
    conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version' AND CAST(value AS INTEGER) < ?",
                 (str(SCHEMA_VERSION), SCHEMA_VERSION))


def connect(path: Path) -> sqlite3.Connection:
    """Open (creating if needed) the database with WAL and foreign keys on."""
    path.parent.mkdir(parents=True, exist_ok=True)
    check_host(path)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    # Create the file owner-only before SQLite opens it: the -wal and -shm
    # files inherit the database file's permissions.
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    # The MCP server runs sync tools on worker threads; callers serialise access.
    conn = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    _migrate(conn)
    for f in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
        try:
            if f.exists() and f.stat().st_mode & 0o077:
                os.chmod(f, 0o600)
        except OSError:
            pass
    return conn
