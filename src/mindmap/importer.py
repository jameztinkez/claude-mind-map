"""Backfill: queue past conversations and build digests for Claude to read.

Two sources:

* Claude Code transcripts in ``~/.claude/projects/<project>/<session>.jsonl``
* the claude.ai data export (``conversations.json``, or the export ``.zip``)

Importing creates the chat rows, with the source's own titles, timestamps,
models and links, and puts each conversation in ``import_queue``. Claude then
works through the queue (``/mind-map:backfill``): it reads a digest and records
the entities and relationships itself, so it decides what matters, as it does
for live conversations.

The queue stores only a reference to the source, never transcript text. A
digest is built on demand, has secret-looking strings redacted, and is not
saved.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import time
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import guard
from .repo import Repo, now

CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"
SESSION_FILE_RE = re.compile(r"^[0-9a-fA-F\-]{36}\.jsonl$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

DIGEST_BUDGET = 12_000      # characters of conversation text per digest
MESSAGE_BUDGET = 800        # characters per message
MATCH_WINDOW = timedelta(minutes=15)


# ------------------------------------------------------------------ helpers

def parse_ts(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt else None


_DROP_BLOCKS = re.compile(
    r"<(system-reminder|local-command-stdout|local-command-stderr|local-command-caveat|command-message)\b[^>]*>"
    r".*?</\1>", re.S)
_TAG = re.compile(r"</?[A-Za-z][\w\-]*(?:\s[^<>]*)?>")


def clean_text(text: str) -> str:
    """Strip harness markup (system reminders, command echo) and squash whitespace."""
    text = _DROP_BLOCKS.sub(" ", text)
    text = _TAG.sub(" ", text)
    return " ".join(text.split())


def redact(text: str) -> str:
    """Replace anything that looks like a credential with [redacted]."""
    for _name, rx in guard._KNOWN_RE:
        text = rx.sub("[redacted]", text)
    out = []
    for word in text.split(" "):
        out.append("[redacted]" if guard._token_reason(word.strip(",;()[]{}<>\"'`|")) else word)
    return " ".join(out)


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def build_digest(header: list[str], messages: list[tuple[str, str]]) -> str:
    """Header lines plus the conversation, trimmed to the budget (start and end kept)."""
    lines = [f"{role}: {_truncate(redact(text), MESSAGE_BUDGET)}" for role, text in messages if text]
    total = sum(len(l) + 1 for l in lines)
    if total > DIGEST_BUDGET:
        head, tail, used = [], [], 0
        head_budget = DIGEST_BUDGET * 0.4
        for l in lines:
            if used + len(l) > head_budget:
                break
            head.append(l)
            used += len(l) + 1
        for l in reversed(lines[len(head):]):
            if used + len(l) > DIGEST_BUDGET:
                break
            tail.insert(0, l)
            used += len(l) + 1
        omitted = len(lines) - len(head) - len(tail)
        lines = head + ([f"[… {omitted} messages omitted …]"] if omitted else []) + tail
    return "\n".join([redact(h) for h in header] + ["---"] + lines)


# --------------------------------------------------------- Claude Code side

@dataclass
class Transcript:
    path: Path
    session_id: str
    project: str | None = None
    title: str | None = None
    started: datetime | None = None
    ended: datetime | None = None
    models: list[str] = field(default_factory=list)
    user_messages: int = 0
    messages: list[tuple[str, str]] = field(default_factory=list)
    tools: Counter = field(default_factory=Counter)


def _content_text(content) -> tuple[str, list[str]]:
    """Text and tool names from a message's content (str or list of blocks)."""
    if isinstance(content, str):
        return content, []
    texts, tools = [], []
    if isinstance(content, list):
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and isinstance(b.get("text"), str):
                texts.append(b["text"])
            elif b.get("type") == "tool_use" and isinstance(b.get("name"), str):
                tools.append(b["name"])
    return "\n".join(texts), tools


def read_transcript(path: Path, with_messages: bool = True) -> Transcript:
    t = Transcript(path=path, session_id=path.stem)
    custom_title = ai_title = None
    models: dict[str, None] = {}
    with open(path, errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            kind = d.get("type")
            if kind == "custom-title" and isinstance(d.get("customTitle"), str):
                custom_title = d["customTitle"]
                continue
            if kind == "ai-title" and isinstance(d.get("aiTitle"), str):
                ai_title = d["aiTitle"]
                continue
            if kind not in ("user", "assistant") or d.get("isSidechain"):
                continue
            ts = parse_ts(d.get("timestamp"))
            if ts:
                t.started = min(t.started, ts) if t.started else ts
                t.ended = max(t.ended, ts) if t.ended else ts
            if not t.project and isinstance(d.get("cwd"), str):
                t.project = d["cwd"]
            msg = d.get("message") if isinstance(d.get("message"), dict) else {}
            text, tools = _content_text(msg.get("content"))
            if kind == "assistant":
                if isinstance(msg.get("model"), str) and not msg["model"].startswith("<"):
                    models[msg["model"]] = None
                if d.get("isApiErrorMessage"):
                    continue
                t.tools.update(tools)
                if with_messages and text.strip():
                    t.messages.append(("Assistant", clean_text(text)))
            else:
                if d.get("isMeta"):
                    continue
                cleaned = clean_text(text)
                if not cleaned:
                    continue  # tool results and pure harness messages
                if d.get("isCompactSummary"):
                    if with_messages:
                        t.messages.append(("Earlier summary", cleaned))
                    continue
                t.user_messages += 1
                if with_messages:
                    t.messages.append(("User", cleaned))
    t.title = custom_title or ai_title
    t.models = list(models)
    return t


def find_transcripts(root: Path = CLAUDE_PROJECTS) -> list[Path]:
    """Top-level session transcripts (subagent transcripts are part of their session)."""
    if not root.is_dir():
        return []
    return sorted(p for p in root.glob("*/*.jsonl") if SESSION_FILE_RE.match(p.name))


def claude_code_digest(t: Transcript) -> str:
    header = [f"Conversation: {t.title or '(untitled)'}",
              f"Source: Claude Code session in {t.project or 'unknown project'}"]
    if t.started:
        header.append(f"When: {t.started.date()} to {(t.ended or t.started).date()}")
    if t.models:
        header.append("Models: " + ", ".join(t.models))
    if t.tools:
        header.append("Tools used: " + ", ".join(f"{n} ×{c}" for n, c in t.tools.most_common(15)))
    return build_digest(header, t.messages)


def _has_mentions(repo: Repo, chat_id: str) -> bool:
    return repo.conn.execute("SELECT 1 FROM mentions WHERE chat_id = ? LIMIT 1", (chat_id,)).fetchone() is not None


def _enqueue(repo: Repo, chat_id: str, kind: str, path: str, ref: str | None) -> bool:
    """Queue a chat unless it's already in the queue (any status). True if newly queued."""
    cur = repo.conn.execute(
        """INSERT OR IGNORE INTO import_queue(chat_id, source_kind, source_path, source_ref, queued_at)
           VALUES (?, ?, ?, ?, ?)""",
        (chat_id, kind, path, ref, now()))
    return cur.rowcount == 1


def import_claude_code(repo: Repo, *, root: Path = CLAUDE_PROJECTS, since: datetime | None = None,
                       exclude_session: str | None = None, quiet_minutes: int = 10,
                       min_user_messages: int = 2) -> dict:
    """Create chat rows for past Claude Code sessions and queue them for extraction."""
    report = Counter()
    cutoff = time.time() - quiet_minutes * 60
    for path in find_transcripts(root):
        sid = path.stem
        if sid == exclude_session or path.stat().st_mtime > cutoff:
            report["skipped_active"] += 1
            continue
        t = read_transcript(path, with_messages=False)
        if since and t.ended and t.ended < since:
            report["skipped_old"] += 1
            continue
        if t.user_messages < min_user_messages:
            report["skipped_short"] += 1
            continue
        chat_id = f"cc:{sid}"
        if _has_mentions(repo, chat_id):
            report["already_recorded"] += 1
            continue
        from .session import SessionInfo  # local import: session pulls in procs
        info = SessionInfo(sid, t.project)
        with repo.tx():
            repo.ensure_chat(chat_id, "claude-code", session_id=sid, project=t.project, title=t.title,
                             resume_cmd=info.resume_cmd, started_at=iso(t.started), updated_at=iso(t.ended),
                             models=t.models, imported=True)
            queued = _enqueue(repo, chat_id, "claude-code-transcript", str(path), None)
        report["queued" if queued else "already_queued"] += 1
    return dict(report)


# ---------------------------------------------------------- claude.ai side

_export_cache: dict[tuple[str, float], list[dict]] = {}


def load_export(path: Path) -> list[dict]:
    """Conversations from a claude.ai export: the .zip or its conversations.json."""
    path = Path(path).expanduser()
    if path.suffix.lower() not in {".zip", ".json"}:
        raise ValueError("expected the claude.ai export .zip or its conversations.json")
    key = (str(path), path.stat().st_mtime)
    if key not in _export_cache:
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as z:
                names = [n for n in z.namelist() if n.rsplit("/", 1)[-1] == "conversations.json"]
                if not names:
                    raise ValueError("no conversations.json in that zip")
                data = json.loads(z.read(names[0]))
        else:
            data = json.loads(path.read_text())
        if not isinstance(data, list):
            raise ValueError("conversations.json should contain a list of conversations")
        _export_cache.clear()
        _export_cache[key] = [c for c in data if isinstance(c, dict) and UUID_RE.match(str(c.get("uuid", "")))]
    return _export_cache[key]


def _message_text(m: dict) -> str:
    if isinstance(m.get("text"), str) and m["text"].strip():
        return m["text"]
    text, _ = _content_text(m.get("content"))
    return text


def claude_ai_messages(conv: dict) -> list[tuple[str, str]]:
    out = []
    for m in conv.get("chat_messages") or []:
        if not isinstance(m, dict):
            continue
        role = "User" if m.get("sender") == "human" else "Assistant"
        text = " ".join(_message_text(m).split())
        if text:
            out.append((role, text))
    return out


def claude_ai_digest(conv: dict) -> str:
    header = [f"Conversation: {conv.get('name') or '(untitled)'}", "Source: claude.ai chat"]
    start, end = parse_ts(conv.get("created_at")), parse_ts(conv.get("updated_at"))
    if start:
        header.append(f"When: {start.date()} to {(end or start).date()}")
    return build_digest(header, claude_ai_messages(conv))


def chat_url(uuid: str) -> str:
    return f"https://claude.ai/chat/{uuid}"


def match_desktop_chats(repo: Repo, conversations: list[dict]) -> dict[str, str]:
    """Pair unresolved Desktop chats with export conversations: {desk chat id: conversation uuid}.

    A Desktop chat recorded live has no link, but it has real timestamps and a
    title. A conversation is a candidate when the chat started inside its
    lifetime (± 15 minutes). Ties are broken by title similarity; an ambiguous
    chat (two candidates with no title signal) is left unlinked.
    """
    taken = {r["url"] for r in repo.conn.execute("SELECT url FROM chats WHERE url IS NOT NULL")}
    convs = []
    for c in conversations:
        start, end = parse_ts(c.get("created_at")), parse_ts(c.get("updated_at"))
        if start and chat_url(c["uuid"]) not in taken:
            convs.append((c, start - MATCH_WINDOW, (end or start) + MATCH_WINDOW))
    pairs: list[tuple[float, str, str]] = []
    for row in repo.conn.execute("SELECT id, title, started_at FROM chats WHERE source = 'claude-desktop' AND resolved = 0"):
        started = parse_ts(row["started_at"])
        if not started:
            continue
        cands = [c for c, lo, hi in convs if lo <= started <= hi]
        if not cands:
            continue
        scored = sorted(
            ((difflib.SequenceMatcher(None, (row["title"] or "").casefold(), (c.get("name") or "").casefold()).ratio(), c)
             for c in cands), key=lambda x: -x[0])
        best_score, best = scored[0]
        if len(scored) > 1 and best_score < 0.4:
            continue  # ambiguous
        if len(scored) > 1 and best_score - scored[1][0] < 0.15:
            continue  # two similar candidates
        pairs.append((best_score, row["id"], best["uuid"]))
    result, used = {}, set()
    for _score, desk_id, uuid in sorted(pairs, reverse=True):
        if uuid not in used and desk_id not in result:
            result[desk_id] = uuid
            used.add(uuid)
    return result


def import_claude_ai(repo: Repo, export_path: Path, *, since: datetime | None = None,
                     min_messages: int = 2) -> dict:
    """Link Desktop chats to their URLs, create chats for the rest, and queue them."""
    conversations = load_export(export_path)
    report = Counter()
    links = match_desktop_chats(repo, conversations)
    by_uuid = {c["uuid"]: c for c in conversations}
    with repo.tx():
        for desk_id, uuid in links.items():
            repo.ensure_chat(desk_id, "claude-desktop", url=chat_url(uuid))
            report["desktop_chats_linked"] += 1
    linked = set(links.values())
    for c in conversations:
        uuid = c["uuid"]
        url = chat_url(uuid)
        end = parse_ts(c.get("updated_at")) or parse_ts(c.get("created_at"))
        if since and end and end < since:
            report["skipped_old"] += 1
            continue
        if len(claude_ai_messages(c)) < min_messages:
            report["skipped_short"] += 1
            continue
        existing = repo.conn.execute("SELECT id FROM chats WHERE url = ?", (url,)).fetchone()
        chat_id = existing["id"] if existing else f"ai:{uuid}"
        if uuid in linked or _has_mentions(repo, chat_id):
            report["already_recorded"] += 1
            continue
        with repo.tx():
            repo.ensure_chat(chat_id, "claude-ai", title=c.get("name") or None, url=url,
                             started_at=iso(parse_ts(c.get("created_at"))), updated_at=iso(end),
                             imported=True)
            queued = _enqueue(repo, chat_id, "claude-ai-export", str(Path(export_path).expanduser()), uuid)
        report["queued" if queued else "already_queued"] += 1
    report["conversations_in_export"] = len(conversations)
    return dict(report)


# ------------------------------------------------------------------ queue

def queue_status(repo: Repo) -> dict:
    rows = repo.conn.execute(
        "SELECT source_kind, status, COUNT(*) AS n FROM import_queue GROUP BY source_kind, status").fetchall()
    out: dict[str, dict] = {}
    for r in rows:
        out.setdefault(r["source_kind"], {})[r["status"]] = r["n"]
    return out


def next_items(repo: Repo, limit: int = 3) -> list[dict]:
    """The next pending conversations with their digests (oldest first)."""
    limit = max(1, min(int(limit), 10))
    items = []
    rows = repo.conn.execute(
        """SELECT q.*, c.title, c.source, c.started_at FROM import_queue q JOIN chats c ON c.id = q.chat_id
           WHERE q.status = 'pending' ORDER BY c.started_at LIMIT ?""", (limit,)).fetchall()
    for r in rows:
        try:
            if r["source_kind"] == "claude-code-transcript":
                digest = claude_code_digest(read_transcript(Path(r["source_path"])))
            else:
                conv = next((c for c in load_export(Path(r["source_path"])) if c["uuid"] == r["source_ref"]), None)
                if conv is None:
                    raise FileNotFoundError("conversation not in export")
                digest = claude_ai_digest(conv)
        except (OSError, ValueError) as e:
            finish(repo, r["chat_id"], "skipped")
            items.append({"chat_id": r["chat_id"], "error": f"source unavailable ({e.__class__.__name__}); skipped"})
            continue
        items.append({"chat_id": r["chat_id"], "source": r["source"], "title": r["title"],
                      "started_at": r["started_at"], "digest": digest})
    return items


def finish(repo: Repo, chat_id: str, status: str = "done") -> bool:
    if status not in {"done", "skipped"}:
        raise ValueError("status must be done or skipped")
    cur = repo.conn.execute("UPDATE import_queue SET status = ?, finished_at = ? WHERE chat_id = ?",
                            (status, now(), chat_id))
    return cur.rowcount == 1


def current_session_id() -> str | None:
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
    return sid if sid and re.match(r"^[A-Za-z0-9\-]{8,64}$", sid) else None
