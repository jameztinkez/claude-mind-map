"""MCP server: the tools Claude uses to record and query the mind map."""

from __future__ import annotations

import functools
import threading
import uuid

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from . import appctl, importer
from .graphdata import chat_open_links, load_snapshot
from .similarity import similar_chats as _similar_chats
from .repo import CHAT_ID_RE, Repo, canonical_chat_url, chat_id_from_url
from .session import current_session, default_source

INSTRUCTIONS = """\
Mind map: a local knowledge graph of the user's work with Claude.

Record the important things in this conversation as it goes, using `record`:
topics, tickets (e.g. JIRA keys), repositories, PRs, services, libraries,
decisions, bugs, documents and other unique references. Choose each entity's
type yourself and add relationships between entities when the conversation
makes them clear.

Links matter: give an entity its `url` whenever the conversation showed or used
one: a JIRA or other ticket's browse URL (from the JIRA tools or the user), a PR
or repo, a documentation page you read, fetched or cited (e.g. Microsoft Learn),
a product page. The `record` result lists linkable entities still missing a
link; add any you know with `set_link`. Never guess a URL.

Call `search` before inventing a new label so existing nodes are reused.
Use `related` to find past conversations about something.

Never record credentials: no tokens, API keys, passwords, secrets or signed
URLs, as labels, summaries or URLs. The server rejects them anyway.

Outside Claude Code, the first call returns a `chat_id`; pass it to every later
call in the same conversation. If you know this conversation's own claude.ai
link (https://claude.ai/chat/<id> or https://claude.ai/code/session_<id>), pass
it as `chat_url` so the chat can be reopened from the mind map.
"""

server = MCPServer("mind-map", instructions=INSTRUCTIONS)

_repo: Repo | None = None
_lock = threading.Lock()


def serialised(fn):
    """One tool call at a time against the shared connection; user errors go back to Claude."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _lock:
            try:
                return fn(*args, **kwargs)
            except ValueError as e:
                raise ToolError(str(e)) from e
    return wrapper


def repo() -> Repo:
    global _repo
    if _repo is None:
        _repo = Repo()
    return _repo


class Entity(BaseModel):
    label: str = Field(description="Canonical name, e.g. 'PROJ-123', 'OAuth login', 'payments-service'")
    type: str = Field(description="Your choice of kind, e.g. topic, jira, repo, pr, service, library, decision, bug, doc")
    url: str | None = Field(default=None, description="Link for this entity if known (http/https)")
    summary: str | None = Field(default=None, description="One short sentence on what it is (max 500 chars)")


class Relation(BaseModel):
    source: str = Field(description="Label of the source entity")
    target: str = Field(description="Label of the target entity")
    relation: str = Field(description="Verb phrase, e.g. 'implements', 'blocks', 'depends on', 'fixes', 'part of'")
    weight: float | None = Field(default=None, description="Strength 0.1-10, default 1")


def _resolve_chat(chat_id: str | None, chat_title: str | None, model: str | None,
                  rejected: list[dict], chat_url: str | None = None) -> str:
    """Return the chat id for this call, creating the chat row if needed.

    Order: the Claude Code session; else an explicit ``chat_id`` (a ``chat_url``
    alongside it links that chat); else a ``chat_url`` (``ai:<id>``); else a new
    unresolved Desktop chat.
    """
    r = repo()
    session = current_session()
    if session and not chat_id:
        r.ensure_chat(session.chat_id, "claude-code", session_id=session.session_id,
                      project=session.project, title=chat_title, model=model,
                      resume_cmd=session.resume_cmd, rejected=rejected)
        return session.chat_id
    url_chat_id = chat_id_from_url(chat_url) if chat_url else None
    if chat_id:
        if not CHAT_ID_RE.match(chat_id):
            raise ValueError("chat_id is not valid; omit it to start a new chat record")
        existing = r.get_chat(chat_id)
        source = existing["source"] if existing else default_source()
        r.ensure_chat(chat_id, source, title=chat_title, model=model, url=chat_url,
                      resolved=bool(chat_url) or bool(existing and existing["resolved"]), rejected=rejected)
        return chat_id
    if url_chat_id:
        # A chat already linked to this page (e.g. a Desktop chat the user linked in the app) keeps its id.
        linked = r.chat_by_url(canonical_chat_url(chat_url))
        if linked:
            r.ensure_chat(linked["chat_id"], linked["source"], title=chat_title, model=model, rejected=rejected)
            return linked["chat_id"]
        existing = r.get_chat(url_chat_id)
        r.ensure_chat(url_chat_id, existing["source"] if existing else "claude-ai", title=chat_title,
                      model=model, url=chat_url, resolved=True, rejected=rejected)
        return url_chat_id
    new_id = f"desk:{uuid.uuid4()}"
    r.ensure_chat(new_id, default_source(), title=chat_title, model=model, resolved=False, rejected=rejected)
    return new_id


@server.tool()
@serialised
def record(
    entities: list[Entity],
    relations: list[Relation] | None = None,
    chat_title: str | None = None,
    model: str | None = None,
    chat_id: str | None = None,
    chat_url: str | None = None,
) -> dict:
    """Record entities discussed in this conversation and relationships between them.

    Call whenever something worth remembering comes up (tickets, topics, repos,
    decisions...). Safe to call repeatedly: existing labels are reused and
    mention counts increase. `model` is your model id. `chat_title` is a short
    title for the conversation. Outside Claude Code, pass the `chat_id` returned
    by your first call, and `chat_url` (this conversation's own claude.ai link)
    if you know it.
    """
    rejected: list[dict] = []
    cid = _resolve_chat(chat_id, chat_title, model, rejected, chat_url)
    result = repo().record(
        cid,
        [e.model_dump() for e in entities],
        [r.model_dump() for r in (relations or [])],
    )
    out = result.as_dict()
    out["rejected"] = rejected + out["rejected"]
    return out


@server.tool()
@serialised
def search(query: str, type: str | None = None, limit: int = 20) -> dict:
    """Find existing entities by label or summary (and close spellings).

    Use before recording a new label so existing nodes are reused.
    """
    return repo().search(query, type, limit)


@server.tool()
@serialised
def related(label: str, limit: int = 20) -> dict:
    """Show what is linked to an entity: relationships, past conversations
    (with links to reopen them) and entities often discussed alongside it."""
    found = repo().related(label, limit)
    if found is None:
        return {"found": False, "similar": repo().search(label, limit=5)["similar"]}
    return {"found": True, **found}


@server.tool()
@serialised
def similar_chats(chat_id: str | None = None, chat_url: str | None = None, limit: int = 5) -> dict:
    """Find past conversations most like this one (or another chat), by the entities they share.

    Defaults to the current Claude Code session; outside Claude Code pass the
    `chat_id` that `record` returned, or a chat's claude.ai `chat_url`. Scores run
    from 0 to 1. `shared` lists entities both chats mention; `via_related` lists
    entities that connect them through relationships. Use it when the user asks
    "have we discussed something like this before?", or to point them at an
    earlier chat that covers the same ground.
    """
    r = repo()
    target = None
    if chat_id:
        if not CHAT_ID_RE.match(chat_id):
            raise ValueError("chat_id is not valid")
        target = chat_id
    elif chat_url:
        linked = r.chat_by_url(canonical_chat_url(chat_url))
        target = linked["chat_id"] if linked else chat_id_from_url(chat_url)
    else:
        session = current_session()
        target = session.chat_id if session else None
    if not target:
        raise ValueError("no chat given: pass chat_id or chat_url outside Claude Code")
    if r.get_chat(target) is None:
        return {"chat_id": target, "found": False, "similar": [],
                "note": "this chat isn't in the mind map yet; record something first"}
    limit = max(1, min(int(limit), 20))
    out = []
    snap = load_snapshot(r.conn)
    for row in _similar_chats(snap, target, limit=limit):
        c = snap.chats[row["chat_id"]]
        out.append(row | {"via_related": row["via_related"][:8],
                          "links": [{"label": l["label"], "url": l["url"]} for l in chat_open_links(c)]})
    return {"chat_id": target, "found": True, "similar": out}


@server.tool()
@serialised
def summarise_chat(
    summary: str,
    title: str | None = None,
    model: str | None = None,
    chat_id: str | None = None,
    chat_url: str | None = None,
) -> dict:
    """Set a one or two sentence summary (and optional title) for this conversation.

    Call near the end of a conversation, or when its focus becomes clear.
    """
    rejected: list[dict] = []
    cid = _resolve_chat(chat_id, title, model, rejected, chat_url)
    out = repo().set_chat_summary(cid, summary, title).as_dict()
    out["rejected"] = rejected + out["rejected"]
    return out


@server.tool()
@serialised
def status() -> dict:
    """Show the database location, the detected conversation and graph counts."""
    session = current_session()
    return {
        "database": str(repo().path),
        "claude_code_session": session.session_id if session else None,
        "chat_id": session.chat_id if session else None,
        **repo().stats(),
    }


def _since(value: str | None):
    if not value:
        return None
    from datetime import datetime, timezone
    try:
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError("since must be a date like 2026-11-01") from None


@server.tool()
@serialised
def import_claude_code(since: str | None = None) -> dict:
    """Backfill: queue past Claude Code sessions (from ~/.claude/projects) for keyword extraction.

    Creates chat records with their real titles, dates, models and resume commands.
    Sessions already recorded live, very short ones and the current session are
    skipped. `since` is an optional date (YYYY-MM-DD). Then work through the
    queue with `next_import`.
    """
    session = current_session()
    report = importer.import_claude_code(repo(), since=_since(since),
                                         exclude_session=session.session_id if session else None)
    return {"report": report, "queue": importer.queue_status(repo())}


@server.tool()
@serialised
def import_claude_ai(export_path: str, since: str | None = None) -> dict:
    """Backfill: import the claude.ai data export (the .zip, or its conversations.json).

    Links unrecorded Desktop chats to their claude.ai URLs, creates chats for the
    rest with their links, and queues them for keyword extraction. `since` is an
    optional date (YYYY-MM-DD). Then work through the queue with `next_import`.
    """
    report = importer.import_claude_ai(repo(), importer.Path(export_path), since=_since(since))
    return {"report": report, "queue": importer.queue_status(repo())}


@server.tool()
@serialised
def next_import(limit: int = 3) -> dict:
    """Get the next queued past conversations to record, each with a digest of its text.

    For each one: read the digest, `record` its entities and relationships with
    `chat_id` set to the item's chat_id (don't pass `model`), call `summarise_chat`
    with the same chat_id, then `finish_import`. Secret-looking strings in digests
    are already redacted; never record them anyway.
    """
    items = importer.next_items(repo(), limit)
    pending = repo().conn.execute("SELECT COUNT(*) FROM import_queue WHERE status = 'pending'").fetchone()[0]
    return {"items": items, "pending_after_these": max(0, pending - sum(1 for i in items if "digest" in i))}


@server.tool()
@serialised
def finish_import(chat_id: str, skipped: bool = False) -> dict:
    """Mark a queued conversation as recorded (or skipped, if it had nothing worth recording)."""
    if not importer.finish(repo(), chat_id, "skipped" if skipped else "done"):
        raise ValueError("that chat_id is not in the import queue")
    return {"chat_id": chat_id, "status": "skipped" if skipped else "done", "queue": importer.queue_status(repo())}


@server.tool()
@serialised
def import_status() -> dict:
    """Show how many past conversations are queued, done and skipped, by source."""
    return importer.queue_status(repo())


@server.tool()
@serialised
def set_link(label: str, url: str) -> dict:
    """Add or correct the web link of an existing entity, without counting a new mention.

    Use it when a URL for something already in the mind map comes up: a ticket's
    browse page, a PR, a repo, a documentation page you read or fetched. Only use
    URLs you saw or used in this conversation; don't guess. Setting one JIRA key's
    link also links the project's other keys.
    """
    r = repo()
    row = r.find_node(label)
    if row is None:
        raise ValueError(f"no node called {label!r}; use search to find the exact label")
    clean = r.set_node_url(row["id"], url)
    shown = r._node(r.resolve(row["id"]))
    return {"label": shown["label"], "url": clean}


@server.tool()
@serialised
def trim_node(label: str, allow_again: bool = False) -> dict:
    """Delete an entity from the mind map, with its aliases, mentions and relationships.

    Only when the user asks to trim or remove something. Chats are kept. Unless
    `allow_again` is true, later `record` calls won't reconnect the label to what
    it was linked to (its related entities and its chats); it may still be
    recorded with anything else.
    """
    r = repo()
    row = r.find_node(label)
    if row is None:
        raise ValueError(f"no node called {label!r}; use search to find the exact label")
    removed = r.trim_node(row["id"], block=not allow_again)
    return {"trimmed": removed, "blocked": not allow_again}


@server.tool()
@serialised
def merge_nodes(keep: str, merge: str) -> dict:
    """Merge two nodes that mean the same thing, when the user asks.

    `merge` (and any aliases it has) becomes an alias of `keep`; the graph then
    shows `keep`'s label, with both nodes' chats and relationships. Labels must
    match existing nodes (use `search`). The user can undo it in the app.
    """
    r = repo()
    a, b = r.find_node(keep), r.find_node(merge)
    if a is None or b is None:
        raise ValueError(f"no node called {keep if a is None else merge!r}; use search to find the exact label")
    primary = r.merge_nodes(a["id"], b["id"])
    row = r._node(primary)
    return {"shown_as": row["label"], "aliases": [r._node(i)["label"] for i in r.group_ids(primary) if i != primary]}


@server.tool()
def open_mind_map(port: int | None = None) -> dict:
    """Open the user's mind map app (local Streamlit, http://localhost only) in their browser.

    Use when the user asks to open, show, launch or start the mind map. Starts the
    app if it isn't running; otherwise just opens it again. The first start installs
    Streamlit and can take about a minute.
    """
    try:
        return appctl.open_app(port)
    except RuntimeError as e:
        raise ToolError(str(e)) from None


@server.tool()
def close_mind_map() -> dict:
    """Stop the mind map app. Use when the user asks to close, quit or stop it."""
    return appctl.close_app()


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
