"""Repository layer: every read and write of the graph goes through here.

All user-supplied text is passed through :mod:`mindmap.guard` before it is
stored. Mentions and edges are stored against the node that was actually
matched; alias resolution happens at query time so alias merges can be undone.
"""

from __future__ import annotations

import difflib
import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from . import guard
from .config import db_path
from .db import connect

CHAT_ID_RE = re.compile(r"^(cc|desk|ai):[A-Za-z0-9\-]{8,64}$")
# A conversation's own claude.ai link: a chat, or a Claude Code on the web session.
CHAT_URL_RE = re.compile(
    r"^https://claude\.ai/(?:chat/(?P<uuid>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
    r"|code/session_(?P<session>[A-Za-z0-9]{8,60}))/?$"
)


def chat_id_from_url(url: str) -> str:
    """``ai:<id>`` for a claude.ai chat or session URL; ValueError otherwise."""
    m = CHAT_URL_RE.match(url.strip()) if isinstance(url, str) else None
    if not m:
        raise ValueError("chat_url must be this conversation's https://claude.ai/chat/<id> "
                         "or https://claude.ai/code/session_<id> link")
    return f"ai:{m.group('uuid') or m.group('session')}"
SOURCES = {"claude-code", "claude-desktop", "claude-ai"}


def canonical_chat_url(url: str) -> str:
    """The canonical https://claude.ai link for a pasted chat link; ValueError if it isn't one.

    Accepts the link as copied from a browser (with any ?query or #fragment) or
    the claude://claude.ai/... form Claude Desktop uses.
    """
    if not isinstance(url, str):
        raise ValueError("not a link")
    u = url.strip().split("#", 1)[0].split("?", 1)[0].rstrip("/")
    if u.startswith("claude://claude.ai/"):
        u = "https://claude.ai/" + u[len("claude://claude.ai/"):]
    m = CHAT_URL_RE.match(u)
    if not m:
        raise ValueError("that isn't a claude.ai chat link; it should look like "
                         "https://claude.ai/chat/<id> or https://claude.ai/code/session_<id>")
    return (f"https://claude.ai/chat/{m.group('uuid').lower()}" if m.group("uuid")
            else f"https://claude.ai/code/session_{m.group('session')}")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalise(label: str) -> str:
    return " ".join(label.casefold().split()).strip(" .,:;")


@dataclass
class RecordResult:
    chat_id: str
    created: list[str] = field(default_factory=list)
    reused: list[str] = field(default_factory=list)
    relations: int = 0
    rejected: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    missing_links: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        out = {
            "chat_id": self.chat_id,
            "created": self.created,
            "reused": self.reused,
            "relations_recorded": self.relations,
            "rejected": self.rejected,
            "notes": self.notes,
        }
        if self.missing_links:
            out["missing_links"] = self.missing_links
            out["missing_links_hint"] = (
                "These usually have a web page but have no link yet. If this conversation showed or used "
                "their URL (a ticket, PR, repo, docs page you read or fetched), add it with set_link or by "
                "recording the entity again with url. Don't guess URLs.")
        return out


# Types whose entities normally live at a web address: the record result asks for their link.
LINKABLE_TYPES = {
    "jira", "ticket", "issue", "epic", "story", "pr", "pull request", "merge request", "repo", "repository",
    "doc", "docs", "document", "page", "article", "website", "spec", "rfc", "adr", "library", "package",
    "product", "tool", "api", "dataset", "hardware", "device", "confluence", "commit", "release",
}

# JIRA-style keys: once one key's browse link is known, the project's other keys get the same pattern.
JIRA_KEY_RE = re.compile(r"^([A-Z][A-Z0-9]{1,9})-(\d{1,7})$")


class _Trimmed(Exception):
    def __init__(self, label: str, why: str):
        super().__init__(label)
        self.label, self.why = label, why


class Repo:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else db_path()
        self.conn: sqlite3.Connection = connect(self.path)

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        else:
            self.conn.execute("COMMIT")

    # ------------------------------------------------------------------ chats

    def ensure_chat(
        self,
        chat_id: str,
        source: str,
        *,
        session_id: str | None = None,
        project: str | None = None,
        title: str | None = None,
        model: str | None = None,
        url: str | None = None,
        resume_cmd: str | None = None,
        resolved: bool = True,
        rejected: list[dict] | None = None,
        started_at: str | None = None,
        updated_at: str | None = None,
        models: list[str] | None = None,
        imported: bool = False,
    ) -> None:
        """Create the chat if new; otherwise refresh it. Text fields are guarded.

        Importers pass ``imported=True`` with the source's own timestamps and
        models. For an imported chat, live calls never move ``updated_at`` or
        add the calling model (it is not the model that had the conversation).
        """
        if not CHAT_ID_RE.match(chat_id):
            raise ValueError("invalid chat id")
        if source not in SOURCES:
            raise ValueError("invalid source")
        title = self._guarded(guard.clean_title, title, "chat.title", chat_id, rejected)
        model = self._guarded(guard.clean_model, model, "chat.model", chat_id, rejected)
        url = self._guarded(guard.clean_url, url, "chat.url", chat_id, rejected)
        clean_models = [m for m in (self._guarded(guard.clean_model, m, "chat.models", chat_id, rejected)
                                    for m in (models or [])) if m]
        ts = now()
        row = self.conn.execute("SELECT models, imported FROM chats WHERE id = ?", (chat_id,)).fetchone()
        if row is None:
            initial = list(dict.fromkeys(clean_models + ([model] if model else [])))
            self.conn.execute(
                """INSERT INTO chats(id, source, session_id, title, url, resume_cmd, project,
                                     models, resolved, started_at, updated_at, imported)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (chat_id, source, session_id, title, url, resume_cmd, project,
                 json.dumps(initial), int(resolved or bool(url)), started_at or ts,
                 updated_at or started_at or ts, int(imported)),
            )
            return
        models_now = json.loads(row["models"] or "[]")
        frozen = bool(row["imported"]) and not imported
        for m in clean_models + ([model] if model and not frozen else []):
            if m not in models_now:
                models_now.append(m)
        new_updated = None
        if imported:
            new_updated = updated_at
        elif not frozen:
            new_updated = ts
        self.conn.execute(
            """UPDATE chats SET updated_at = COALESCE(?, updated_at), models = ?,
                   started_at = COALESCE(?, started_at),
                   title = COALESCE(?, title), url = COALESCE(?, url),
                   resolved = CASE WHEN ? IS NOT NULL THEN 1 ELSE resolved END,
                   resume_cmd = COALESCE(?, resume_cmd), project = COALESCE(?, project),
                   session_id = COALESCE(session_id, ?)
               WHERE id = ?""",
            (new_updated, json.dumps(models_now), started_at if imported else None, title, url, url,
             resume_cmd, project, session_id, chat_id),
        )

    def chat_by_url(self, url: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM chats WHERE url = ?", (url,)).fetchone()
        return _chat_dict(row) if row else None

    def set_chat_url(self, chat_id: str, url: str) -> str:
        """Link a chat to its claude.ai page (pasted by the user). Returns the canonical link."""
        chat = self.get_chat(chat_id)
        if chat is None:
            raise ValueError("unknown chat")
        if chat["source"] == "claude-code":
            raise ValueError("Claude Code sessions open by their session id and don't need a link")
        url = canonical_chat_url(url)
        other = self.chat_by_url(url)
        if other and other["chat_id"] != chat_id:
            raise ValueError(f"that link already belongs to another chat in the map: "
                             f"{other.get('title') or other['chat_id']}")
        with self.tx():
            self.conn.execute("UPDATE chats SET url = ?, resolved = 1 WHERE id = ?", (url, chat_id))
        return url

    def set_chat_summary(self, chat_id: str, summary: str, title: str | None = None) -> RecordResult:
        result = RecordResult(chat_id)
        clean_summary = self._guarded(guard.clean_summary, summary, "summary", chat_id, result.rejected)
        clean_title = self._guarded(guard.clean_title, title, "title", chat_id, result.rejected)
        with self.tx():
            self.conn.execute(
                """UPDATE chats SET summary = COALESCE(?, summary), title = COALESCE(?, title),
                       updated_at = CASE WHEN imported = 1 THEN updated_at ELSE ? END WHERE id = ?""",
                (clean_summary, clean_title, now(), chat_id),
            )
        return result

    def get_chat(self, chat_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        return _chat_dict(row) if row else None

    # ------------------------------------------------------------------ nodes

    def resolve(self, node_id: int) -> int:
        """Follow alias_of to the primary node."""
        seen = set()
        while node_id not in seen:
            seen.add(node_id)
            row = self.conn.execute("SELECT alias_of FROM nodes WHERE id = ?", (node_id,)).fetchone()
            if row is None or row["alias_of"] is None:
                return node_id
            node_id = row["alias_of"]
        return node_id

    def group_ids(self, primary_id: int) -> list[int]:
        """The primary node and every node that resolves to it."""
        ids = [primary_id]
        frontier = [primary_id]
        while frontier:
            q = ",".join("?" * len(frontier))
            rows = self.conn.execute(f"SELECT id FROM nodes WHERE alias_of IN ({q})", frontier).fetchall()
            frontier = [r["id"] for r in rows if r["id"] not in ids]
            ids.extend(frontier)
        return ids

    def find_node(self, label: str) -> sqlite3.Row | None:
        row = self.conn.execute("SELECT * FROM nodes WHERE norm_label = ?", (normalise(label),)).fetchone()
        if row is None:
            return None
        primary = self.resolve(row["id"])
        if primary != row["id"]:
            return self.conn.execute("SELECT * FROM nodes WHERE id = ?", (primary,)).fetchone()
        return row

    def _upsert_node(self, label: str, type_: str, url: str | None, summary: str | None,
                     result: RecordResult) -> int:
        norm = normalise(label)
        ts = now()
        if url:
            self._learn_link_rule(label, url)
        else:
            url = self._link_from_rule(label)
        row = self.conn.execute("SELECT * FROM nodes WHERE norm_label = ?", (norm,)).fetchone()
        if row is None:
            cur = self.conn.execute(
                """INSERT INTO nodes(label, norm_label, type, url, summary, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (label, norm, type_, url, summary, ts, ts),
            )
            result.created.append(label)
            return cur.lastrowid
        self.conn.execute(
            """UPDATE nodes SET updated_at = ?, url = COALESCE(url, ?), summary = COALESCE(summary, ?)
               WHERE id = ?""",
            (ts, url, summary, row["id"]),
        )
        primary_id = self.resolve(row["id"])
        if primary_id != row["id"]:
            primary = self.conn.execute("SELECT label FROM nodes WHERE id = ?", (primary_id,)).fetchone()
            result.notes.append(f"'{label}' is an alias of '{primary['label']}'")
        if row["type"] != type_:
            result.notes.append(f"'{row['label']}' already exists with type '{row['type']}' (kept)")
        result.reused.append(row["label"])
        return row["id"]

    def _mention(self, chat_id: str, node_id: int) -> None:
        ts = now()
        self.conn.execute(
            """INSERT INTO mentions(chat_id, node_id, count, first_seen, last_seen) VALUES (?, ?, 1, ?, ?)
               ON CONFLICT(chat_id, node_id) DO UPDATE SET count = count + 1, last_seen = excluded.last_seen""",
            (chat_id, node_id, ts, ts),
        )

    def _edge(self, chat_id: str, src: int, dst: int, relation: str, weight: float) -> None:
        ts = now()
        self.conn.execute(
            """INSERT INTO edges(src, dst, relation, weight, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(src, dst, relation) DO UPDATE SET weight = weight + excluded.weight,
                   updated_at = excluded.updated_at""",
            (src, dst, relation, weight, ts, ts),
        )
        edge_id = self.conn.execute(
            "SELECT id FROM edges WHERE src = ? AND dst = ? AND relation = ?", (src, dst, relation)
        ).fetchone()["id"]
        self.conn.execute("INSERT OR IGNORE INTO edge_chats(edge_id, chat_id) VALUES (?, ?)", (edge_id, chat_id))

    # ----------------------------------------------------------------- record

    def record(self, chat_id: str, entities: list[dict], relations: list[dict] | None = None) -> RecordResult:
        """Record entities mentioned in a chat and relationships between them.

        ``entities``: ``{label, type, url?, summary?}``.
        ``relations``: ``{source, target, relation, weight?}`` (labels). A label not
        in ``entities`` and not already in the graph is created with type ``topic``.
        """
        result = RecordResult(chat_id)
        if self.conn.execute("SELECT 1 FROM chats WHERE id = ?", (chat_id,)).fetchone() is None:
            raise ValueError("unknown chat id")
        relations = relations or []
        with self.tx():
            ids: dict[str, int] = {}
            for i, ent in enumerate(entities):
                where = f"entities[{i}]"
                try:
                    type_ = guard.clean_type(ent.get("type") or "topic")
                    label = guard.clean_label(ent.get("label", ""), type_)
                except guard.Rejected as e:
                    self._reject(chat_id, where, e.reason, result)
                    continue
                if self._blocked_in_chat(normalise(label), chat_id):
                    result.notes.append(f"'{label}' was trimmed from this chat by the user; not recorded")
                    continue
                url = self._guarded(guard.clean_url, ent.get("url"), f"{where}.url", chat_id, result.rejected)
                summary = self._guarded(guard.clean_summary, ent.get("summary"), f"{where}.summary",
                                        chat_id, result.rejected)
                node_id = self._upsert_node(label, type_, url, summary, result)
                ids[normalise(label)] = node_id
                self._mention(chat_id, node_id)

            for i, rel in enumerate(relations):
                where = f"relations[{i}]"
                try:
                    relation = guard.clean_relation(rel.get("relation", ""))
                    blocked = self._blocked_labels(rel.get("source", ""), rel.get("target", ""), ids)
                    if blocked:
                        raise _Trimmed(blocked[0], f"was trimmed away from '{blocked[1]}' by the user; "
                                                   f"it can connect to other things")
                    ends = []
                    for key in ("source", "target"):
                        raw = rel.get(key, "")
                        norm = normalise(raw) if isinstance(raw, str) else ""
                        if norm and norm not in ids and self._blocked_in_chat(norm, chat_id):
                            raise _Trimmed(raw, "was trimmed from this chat by the user")
                        if norm not in ids:
                            # Already-stored nodes passed the guard when created
                            # (with their type), so reuse them as-is.
                            existing = self.conn.execute(
                                "SELECT id FROM nodes WHERE norm_label = ?", (norm,)).fetchone()
                            if existing:
                                ids[norm] = existing["id"]
                            else:
                                lbl = guard.clean_label(raw)
                                ids[norm] = self._upsert_node(lbl, "topic", None, None, result)
                                result.notes.append(f"'{lbl}' was not in entities; created as type 'topic'")
                            self._mention(chat_id, ids[norm])
                        ends.append(ids[norm])
                except guard.Rejected as e:
                    self._reject(chat_id, where, e.reason, result)
                    continue
                except _Trimmed as e:
                    result.notes.append(f"{where}: skipped, '{e.label}' {e.why}")
                    continue
                if self.resolve(ends[0]) == self.resolve(ends[1]):
                    result.notes.append(f"{where}: skipped, source and target are the same node")
                    continue
                weight = rel.get("weight") or 1.0
                try:
                    weight = max(0.1, min(float(weight), 10.0))
                except (TypeError, ValueError):
                    weight = 1.0
                self._edge(chat_id, ends[0], ends[1], relation, weight)
                result.relations += 1
            self.conn.execute("UPDATE chats SET updated_at = ? WHERE id = ? AND imported = 0", (now(), chat_id))
        result.missing_links = self.missing_links(list(ids.values()))
        # Dedupe created/reused lists while keeping order.
        result.created = list(dict.fromkeys(result.created))
        result.reused = [r for r in dict.fromkeys(result.reused) if r not in result.created]
        return result

    # --------------------------------------------------------------- trimming
    # A trimmed node is kept away only from what it was attached to: its related
    # entities and the chats that mentioned it. It may come back elsewhere.

    def _group_norms(self, node_id: int) -> list[str]:
        pid = self.resolve(node_id)
        rows = self.conn.execute("SELECT norm_label FROM nodes WHERE id = ? OR alias_of = ?", (pid, pid))
        return [r["norm_label"] for r in rows]

    def _blocked_in_chat(self, norm: str, chat_id: str) -> bool:
        return self.conn.execute("SELECT 1 FROM trim_blocks WHERE norm_label = ? AND kind = 'chat' AND ref = ?",
                                 (norm, chat_id)).fetchone() is not None

    def _names(self, raw, ids: dict[str, int]) -> list[str]:
        """Every normalised name a relationship end goes by: its own, plus its alias group's if it exists."""
        norm = normalise(raw) if isinstance(raw, str) else ""
        if not norm:
            return []
        node_id = ids.get(norm)
        if node_id is None:
            row = self.conn.execute("SELECT id FROM nodes WHERE norm_label = ?", (norm,)).fetchone()
            node_id = row["id"] if row else None
        return list(dict.fromkeys([norm] + (self._group_norms(node_id) if node_id else [])))

    def _blocked_labels(self, src, dst, ids: dict[str, int]) -> tuple[str, str] | None:
        """(trimmed label, former neighbour) if a relationship between src and dst was trimmed away."""
        na, nb = self._names(src, ids), self._names(dst, ids)
        for x, y in ((na, nb), (nb, na)):
            if not x or not y:
                continue
            row = self.conn.execute(
                f"SELECT label, ref_label FROM trim_blocks WHERE kind = 'node' "
                f"AND norm_label IN ({','.join('?' * len(x))}) AND ref IN ({','.join('?' * len(y))}) LIMIT 1",
                (*x, *y)).fetchone()
            if row:
                return row["label"], row["ref_label"]
        return None

    def trim_node(self, node_id: int, block: bool = True) -> list[str]:
        """Delete a node, with its aliases, mentions and relationships. Returns the labels removed.

        With ``block``, each removed label is kept from reconnecting to what it was
        attached to (its related entities and its chats); it may still be recorded
        with anything else. Chats are kept.
        """
        pid = self.resolve(self._node(node_id)["id"])
        rows = self.conn.execute("SELECT id, label, norm_label FROM nodes WHERE id = ? OR alias_of = ?",
                                 (pid, pid)).fetchall()
        ids = [r["id"] for r in rows]
        marks = ",".join("?" * len(ids))
        neighbours: dict[str, str] = {}
        for e in self.conn.execute(f"SELECT src, dst FROM edges WHERE src IN ({marks}) OR dst IN ({marks})",
                                   (*ids, *ids)).fetchall():
            other = e["dst"] if e["src"] in ids else e["src"]
            if other in ids:
                continue
            shown = self._node(self.resolve(other))["label"]
            for norm in self._group_norms(other):
                neighbours[norm] = shown
        chats = {r["chat_id"]: r["title"] for r in self.conn.execute(
            f"SELECT DISTINCT m.chat_id, c.title FROM mentions m JOIN chats c ON c.id = m.chat_id "
            f"WHERE m.node_id IN ({marks})", ids).fetchall()}
        ts = now()
        with self.tx():
            if block:
                for r in rows:
                    for norm, shown in neighbours.items():
                        self.conn.execute("INSERT OR REPLACE INTO trim_blocks VALUES (?, ?, 'node', ?, ?, ?)",
                                          (r["norm_label"], r["label"], norm, shown, ts))
                    for cid, title in chats.items():
                        self.conn.execute("INSERT OR REPLACE INTO trim_blocks VALUES (?, ?, 'chat', ?, ?, ?)",
                                          (r["norm_label"], r["label"], cid, title, ts))
            self.conn.execute(f"DELETE FROM nodes WHERE id IN ({marks})", ids)
        return [r["label"] for r in rows]

    def trimmed(self) -> list[dict]:
        """Trimmed labels with what they're kept away from, A to Z."""
        out: dict[str, dict] = {}
        for r in self.conn.execute("SELECT * FROM trim_blocks ORDER BY trimmed_at"):
            t = out.setdefault(r["norm_label"], {"label": r["label"], "nodes": [], "chats": []})
            name = r["ref_label"] or r["ref"]
            if r["kind"] == "node" and name not in t["nodes"]:
                t["nodes"].append(name)
            elif r["kind"] == "chat" and name not in t["chats"]:
                t["chats"].append(name)
        return sorted(out.values(), key=lambda t: t["label"].casefold())

    def untrim(self, label: str) -> bool:
        """Let a trimmed label reconnect to its former neighbours (what was trimmed stays deleted)."""
        with self.tx():
            cur = self.conn.execute("DELETE FROM trim_blocks WHERE norm_label = ?", (normalise(label),))
        return cur.rowcount > 0

    # --------------------------------------------------------------- editing
    # Used by the app (and the merge_nodes tool). Alias groups are kept flat:
    # every alias points straight at its group's primary node.

    def _node(self, node_id: int) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM nodes WHERE id = ?", (node_id,)).fetchone()
        if row is None:
            raise ValueError("unknown node")
        return row

    def _fill_blanks(self, primary: int, group: list[int]) -> None:
        """Give the primary node a URL or summary from its aliases if it has none."""
        for col in ("url", "summary"):
            if self._node(primary)[col]:
                continue
            for nid in group:
                value = self._node(nid)[col]
                if nid != primary and value:
                    self.conn.execute(f"UPDATE nodes SET {col} = ?, updated_at = ? WHERE id = ?",
                                      (value, now(), primary))
                    break

    def merge_nodes(self, keep_id: int, merge_id: int) -> int:
        """Make ``merge_id`` (and its aliases) aliases of ``keep_id``'s group. Returns the primary id."""
        self._node(keep_id), self._node(merge_id)
        keep, other = self.resolve(keep_id), self.resolve(merge_id)
        if keep == other:
            raise ValueError("those are already the same node")
        with self.tx():
            moved = self.group_ids(other)
            q = ",".join("?" * len(moved))
            self.conn.execute(f"UPDATE nodes SET alias_of = ?, updated_at = ? WHERE id IN ({q})",
                              [keep, now(), *moved])
            self._fill_blanks(keep, self.group_ids(keep))
        return keep

    def set_primary(self, node_id: int) -> int:
        """Make this node the one shown for its alias group."""
        self._node(node_id)
        old = self.resolve(node_id)
        if old == node_id:
            return node_id
        with self.tx():
            group = self.group_ids(old)
            others = [n for n in group if n != node_id]
            q = ",".join("?" * len(others))
            self.conn.execute(f"UPDATE nodes SET alias_of = ?, updated_at = ? WHERE id IN ({q})",
                              [node_id, now(), *others])
            self.conn.execute("UPDATE nodes SET alias_of = NULL, updated_at = ? WHERE id = ?", (now(), node_id))
            self._fill_blanks(node_id, group)
        return node_id

    def split_alias(self, node_id: int) -> None:
        """Make an alias a node of its own again."""
        if self._node(node_id)["alias_of"] is None:
            raise ValueError("that node is not an alias")
        with self.tx():
            self.conn.execute("UPDATE nodes SET alias_of = NULL, updated_at = ? WHERE id = ?", (now(), node_id))

    def add_relation(self, src_id: int, dst_id: int, relation: str) -> bool:
        """Add a relationship by hand (no chat). Returns False if it already existed."""
        self._node(src_id), self._node(dst_id)
        try:
            relation = guard.clean_relation(relation)
        except guard.Rejected as e:
            raise ValueError(f"relationship not saved ({e.reason})") from None
        src, dst = self.resolve(src_id), self.resolve(dst_id)
        if src == dst:
            raise ValueError("a relationship needs two different nodes")
        group_src, group_dst = self.group_ids(src), self.group_ids(dst)
        qs, qd = ",".join("?" * len(group_src)), ",".join("?" * len(group_dst))
        exists = self.conn.execute(
            f"SELECT 1 FROM edges WHERE relation = ? AND src IN ({qs}) AND dst IN ({qd})",
            [relation, *group_src, *group_dst]).fetchone()
        if exists:
            return False
        with self.tx():
            ts = now()
            self.conn.execute(
                "INSERT INTO edges(src, dst, relation, weight, created_at, updated_at) VALUES (?, ?, ?, 1.0, ?, ?)",
                (src, dst, relation, ts, ts))
        return True

    def remove_relation(self, src_id: int, dst_id: int, relation: str) -> int:
        """Remove a relationship between two nodes (across their aliases). Returns how many edges went."""
        src, dst = self.resolve(src_id), self.resolve(dst_id)
        group_src, group_dst = self.group_ids(src), self.group_ids(dst)
        qs, qd = ",".join("?" * len(group_src)), ",".join("?" * len(group_dst))
        with self.tx():
            cur = self.conn.execute(
                f"DELETE FROM edges WHERE relation = ? AND src IN ({qs}) AND dst IN ({qd})",
                [relation, *group_src, *group_dst])
        return cur.rowcount

    # ----------------------------------------------------------------- links

    def _link_from_rule(self, label: str) -> str | None:
        m = JIRA_KEY_RE.match(label.strip())
        if not m:
            return None
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (f"link_rule:jira:{m.group(1)}",)).fetchone()
        return row["value"].replace("{key}", label.strip()) if row else None

    def _learn_link_rule(self, label: str, url: str) -> None:
        """From PROJ-12 at https://host/browse/PROJ-12, learn the PROJ link pattern and fill in its other keys."""
        key = label.strip()
        m = JIRA_KEY_RE.match(key)
        if not m or not re.search(rf"/browse/{re.escape(key)}/?$", url.split("?", 1)[0].split("#", 1)[0]):
            return
        template = url.split("?", 1)[0].split("#", 1)[0].rstrip("/")
        template = template[: -len(key)] + "{key}"
        self.conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                          (f"link_rule:jira:{m.group(1)}", template))
        for row in self.conn.execute("SELECT id, label FROM nodes WHERE url IS NULL").fetchall():
            km = JIRA_KEY_RE.match(row["label"].strip())
            if km and km.group(1) == m.group(1):
                self.conn.execute("UPDATE nodes SET url = ?, updated_at = ? WHERE id = ?",
                                  (template.replace("{key}", row["label"].strip()), now(), row["id"]))

    def set_node_url(self, node_id: int, url: str | None) -> str | None:
        """Add, replace or (with an empty url) remove an entity's link. Applied to the shown node."""
        self._node(node_id)
        pid = self.resolve(node_id)
        clean = None
        if url and url.strip():
            try:
                clean = guard.clean_url(url.strip())
            except guard.Rejected as e:
                raise ValueError(f"link not saved ({e.reason})") from None
            if not clean:
                raise ValueError("link not saved (only http and https links are allowed)")
        with self.tx():
            self.conn.execute("UPDATE nodes SET url = ?, updated_at = ? WHERE id = ?", (clean, now(), pid))
            if clean:
                self._learn_link_rule(self._node(pid)["label"], clean)
        return clean

    def missing_links(self, node_ids: list[int]) -> list[str]:
        out = []
        for nid in dict.fromkeys(self.resolve(n) for n in node_ids):
            row = self._node(nid)
            if not row["url"] and row["type"] in LINKABLE_TYPES:
                out.append(row["label"])
        return out

    # ------------------------------------------------------------------ query

    def search(self, query: str, type_: str | None = None, limit: int = 20) -> dict:
        """Find nodes by label or summary, plus close spellings, for reuse."""
        limit = max(1, min(int(limit), 100))
        norm = normalise(query)
        esc = norm.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{esc}%"
        params: list = [like, like]
        sql = """SELECT n.*, COALESCE(m.mentions, 0) AS mentions, COALESCE(m.chats, 0) AS chats
                 FROM nodes n
                 LEFT JOIN (SELECT node_id, SUM(count) AS mentions, COUNT(*) AS chats
                            FROM mentions GROUP BY node_id) m ON m.node_id = n.id
                 WHERE (n.norm_label LIKE ? ESCAPE '\\' OR lower(COALESCE(n.summary, '')) LIKE ? ESCAPE '\\')"""
        if type_:
            sql += " AND n.type = ?"
            params.append(type_.strip().lower())
        sql += " ORDER BY (n.norm_label = ?) DESC, mentions DESC, n.label LIMIT ?"
        params += [norm, limit * 3]
        matches = self._collapse_aliases(self.conn.execute(sql, params).fetchall())[:limit]

        similar: list[dict] = []
        if len(matches) < limit:
            labels = {r["norm_label"]: r for r in self.conn.execute("SELECT * FROM nodes WHERE alias_of IS NULL")}
            found = {m["label"].casefold() for m in matches}
            for close in difflib.get_close_matches(norm, list(labels), n=5, cutoff=0.75):
                row = labels[close]
                if row["label"].casefold() not in found:
                    similar.append({"label": row["label"], "type": row["type"]})
        return {"matches": matches, "similar": similar}

    def _collapse_aliases(self, rows: list[sqlite3.Row]) -> list[dict]:
        out: dict[int, dict] = {}
        for r in rows:
            primary_id = self.resolve(r["id"])
            if primary_id in out:
                continue
            p = r if primary_id == r["id"] else self.conn.execute(
                "SELECT * FROM nodes WHERE id = ?", (primary_id,)).fetchone()
            ids = self.group_ids(primary_id)
            q = ",".join("?" * len(ids))
            stats = self.conn.execute(
                f"SELECT COALESCE(SUM(count),0) AS mentions, COUNT(DISTINCT chat_id) AS chats FROM mentions WHERE node_id IN ({q})",
                ids).fetchone()
            aliases = [a["label"] for a in self.conn.execute(
                f"SELECT label FROM nodes WHERE id IN ({q}) AND id != ?", [*ids, primary_id])]
            out[primary_id] = {
                "label": p["label"], "type": p["type"], "url": p["url"], "summary": p["summary"],
                "mentions": stats["mentions"], "chats": stats["chats"], "aliases": aliases,
            }
        return list(out.values())

    def related(self, label: str, limit: int = 20) -> dict | None:
        """Everything linked to ``label``: relationships, chats and co-mentioned nodes."""
        limit = max(1, min(int(limit), 100))
        node = self.find_node(label)
        if node is None:
            return None
        ids = self.group_ids(node["id"])
        q = ",".join("?" * len(ids))

        rels = []
        for r in self.conn.execute(
            f"""SELECT e.relation, e.weight, e.src, e.dst FROM edges e
                WHERE e.src IN ({q}) OR e.dst IN ({q}) ORDER BY e.weight DESC LIMIT ?""",
            [*ids, *ids, limit * 2],
        ):
            outgoing = r["src"] in ids
            other_id = self.resolve(r["dst"] if outgoing else r["src"])
            if other_id in ids:
                continue
            other = self.conn.execute("SELECT label, type, url FROM nodes WHERE id = ?", (other_id,)).fetchone()
            rels.append({
                "direction": "out" if outgoing else "in", "relation": r["relation"],
                "label": other["label"], "type": other["type"], "url": other["url"], "weight": r["weight"],
            })

        chats = [
            _chat_dict(r) | {"last_seen": r["last_seen"]}
            for r in self.conn.execute(
                f"""SELECT c.*, MAX(m.last_seen) AS last_seen FROM mentions m JOIN chats c ON c.id = m.chat_id
                    WHERE m.node_id IN ({q}) GROUP BY c.id ORDER BY last_seen DESC LIMIT ?""",
                [*ids, limit],
            )
        ]

        co: dict[int, dict] = {}
        for r in self.conn.execute(
            f"""SELECT m2.node_id, COUNT(DISTINCT m2.chat_id) AS shared FROM mentions m1
                JOIN mentions m2 ON m1.chat_id = m2.chat_id
                WHERE m1.node_id IN ({q}) AND m2.node_id NOT IN ({q})
                GROUP BY m2.node_id ORDER BY shared DESC LIMIT ?""",
            [*ids, *ids, limit * 2],
        ):
            pid = self.resolve(r["node_id"])
            if pid in ids:
                continue
            if pid not in co:
                n = self.conn.execute("SELECT label, type FROM nodes WHERE id = ?", (pid,)).fetchone()
                co[pid] = {"label": n["label"], "type": n["type"], "shared_chats": 0}
            co[pid]["shared_chats"] += r["shared"]

        aliases = [a["label"] for a in self.conn.execute(
            f"SELECT label FROM nodes WHERE id IN ({q}) AND id != ?", [*ids, node["id"]])]
        return {
            "node": {"label": node["label"], "type": node["type"], "url": node["url"],
                     "summary": node["summary"], "aliases": aliases},
            "relations": rels[:limit],
            "chats": chats,
            "co_mentioned": sorted(co.values(), key=lambda x: -x["shared_chats"])[:limit],
        }

    def stats(self) -> dict:
        one = lambda sql: self.conn.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "chats": one("SELECT COUNT(*) FROM chats"),
            "nodes": one("SELECT COUNT(*) FROM nodes WHERE alias_of IS NULL"),
            "aliases": one("SELECT COUNT(*) FROM nodes WHERE alias_of IS NOT NULL"),
            "edges": one("SELECT COUNT(*) FROM edges"),
            "guard_rejections": one("SELECT COUNT(*) FROM guard_log"),
        }

    # ---------------------------------------------------------------- helpers

    def _reject(self, chat_id: str | None, where: str, reason: str, result: RecordResult) -> None:
        result.rejected.append({"where": where, "reason": reason})
        self.conn.execute(
            "INSERT INTO guard_log(at, chat_id, field, reason) VALUES (?, ?, ?, ?)",
            (now(), chat_id, where, reason),
        )

    def _guarded(self, fn, value, where: str, chat_id: str | None, rejected: list[dict] | None):
        """Run a guard function; on rejection, log it and return None."""
        try:
            return fn(value)
        except guard.Rejected as e:
            if rejected is not None:
                rejected.append({"where": where, "reason": e.reason})
            # guard_log has no FK on chat_id, so this is safe before the chat exists.
            self.conn.execute(
                "INSERT INTO guard_log(at, chat_id, field, reason) VALUES (?, ?, ?, ?)",
                (now(), chat_id, where, e.reason),
            )
            return None


def _chat_dict(row: sqlite3.Row) -> dict:
    return {
        "chat_id": row["id"], "source": row["source"], "title": row["title"], "summary": row["summary"],
        "url": row["url"], "resume_cmd": row["resume_cmd"], "project": row["project"],
        "models": json.loads(row["models"] or "[]"), "started_at": row["started_at"],
        "updated_at": row["updated_at"], "resolved": bool(row["resolved"]),
        "imported": bool(row["imported"]) if "imported" in row.keys() else False,
        "session_id": row["session_id"],
    }
