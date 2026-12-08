"""Turn the database into graph data for the UI: filtering, alias collapse, colours.

Pure functions over a :class:`Snapshot`, so they are easy to test and the UI
stays thin.

Colour: a network graph puts any two nodes next to each other, so colours must
be distinguishable across *all* pairs, not just neighbours. Only three hues of
the validated categorical palette pass that on the dark surface (validator,
``--pairs all --mode dark``), so colour encodes a type *family*, with neutral
grey for everything else. The exact type is always carried by the label,
tooltip, legend and table, so identity never depends on colour alone.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

# Dark-mode steps of the validated palette (slots 1-3) plus neutral inks.
FAMILIES: dict[str, dict] = {
    "work": {
        "label": "Work items", "color": "#e68000",
        "types": {"jira", "issue", "ticket", "story", "epic", "task", "pr", "bug", "incident", "commit"},
    },
    "systems": {
        "label": "Systems & code", "color": "#5b7cff",
        "types": {"repo", "service", "library", "environment", "doc", "api", "database", "dataset",
                  "file", "tool", "device", "platform", "infrastructure"},
    },
    "ideas": {
        "label": "Topics & decisions", "color": "#d05090",
        "types": {"topic", "decision", "feature", "concept", "project", "requirement", "question"},
    },
    "other": {"label": "Other types", "color": "#9c9c9c", "types": set()},
}
CHAT_COLOR = "#ffcc99"
TYPE_TO_FAMILY = {t: fam for fam, spec in FAMILIES.items() for t in spec["types"]}

SOURCE_LABELS = {"claude-code": "Claude Code", "claude-desktop": "Claude Desktop", "claude-ai": "claude.ai"}


def family_of(type_: str) -> str:
    return TYPE_TO_FAMILY.get(type_, "other")


@dataclass
class Snapshot:
    nodes: dict[int, dict]          # id -> node row
    chats: dict[str, dict]          # id -> chat row
    mentions: list[tuple[str, int, int]]   # (chat_id, node_id, count)
    edges: list[tuple[int, int, str, float]]  # (src, dst, relation, weight)

    def primary(self, node_id: int) -> int:
        seen = set()
        while node_id not in seen:
            seen.add(node_id)
            parent = self.nodes.get(node_id, {}).get("alias_of")
            if parent is None or parent not in self.nodes:
                return node_id
            node_id = parent
        return node_id

    def aliases_of(self, primary_id: int) -> list[str]:
        return sorted(n["label"] for nid, n in self.nodes.items()
                      if nid != primary_id and self.primary(nid) == primary_id)


def load_snapshot(conn: sqlite3.Connection) -> Snapshot:
    conn.row_factory = sqlite3.Row
    nodes = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM nodes")}
    chats = {}
    for r in conn.execute("SELECT * FROM chats"):
        c = dict(r)
        c["models"] = json.loads(c.get("models") or "[]")
        chats[c["id"]] = c
    mentions = [(r["chat_id"], r["node_id"], r["count"]) for r in conn.execute("SELECT * FROM mentions")]
    edges = [(r["src"], r["dst"], r["relation"], r["weight"]) for r in conn.execute("SELECT * FROM edges")]
    return Snapshot(nodes, chats, mentions, edges)


@dataclass
class Filters:
    sources: set[str] | None = None
    projects: set[str] | None = None
    models: set[str] | None = None
    types: set[str] | None = None
    since: date | None = None
    until: date | None = None
    min_mentions: int = 1
    show_chats: bool = True
    show_similar: bool = True


@dataclass
class Options:
    """Values that the filter widgets offer, derived from the data."""
    sources: list[str] = field(default_factory=list)
    projects: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    types: list[str] = field(default_factory=list)
    first: date | None = None
    last: date | None = None


def options(snap: Snapshot) -> Options:
    days = [_day(c["updated_at"]) for c in snap.chats.values()] + [_day(c["started_at"]) for c in snap.chats.values()]
    days = [d for d in days if d]
    return Options(
        sources=sorted({c["source"] for c in snap.chats.values()}),
        projects=sorted({c["project"] for c in snap.chats.values() if c.get("project")}),
        models=sorted({m for c in snap.chats.values() for m in c["models"]}),
        types=sorted({n["type"] for nid, n in snap.nodes.items() if snap.primary(nid) == nid}),
        first=min(days) if days else None,
        last=max(days) if days else None,
    )


def _day(ts: str | None) -> date | None:
    try:
        return date.fromisoformat(ts[:10]) if ts else None
    except ValueError:
        return None


def _chat_passes(c: dict, f: Filters) -> bool:
    if f.sources is not None and c["source"] not in f.sources:
        return False
    if f.projects is not None and c.get("project") not in f.projects:
        return False
    if f.models is not None and not (set(c["models"]) & f.models):
        return False
    started, updated = _day(c["started_at"]), _day(c["updated_at"]) or _day(c["started_at"])
    if f.since and updated and updated < f.since:
        return False
    if f.until and started and started > f.until:
        return False
    return True


def chat_label(c: dict) -> str:
    if c.get("title"):
        return c["title"]
    d = _day(c.get("started_at"))
    return f"Untitled chat · {d.isoformat()}" if d else "Untitled chat"


def node_size(mentions: int) -> float:
    return round(1.0 + 2.5 * math.log2(1 + mentions), 2)


def build_graph(snap: Snapshot, f: Filters) -> dict:
    """Nodes and links for the graph component, after filters and alias collapse."""
    kept_chats = {cid for cid, c in snap.chats.items() if _chat_passes(c, f)}

    # Mentions aggregated onto primary nodes, for kept chats only.
    chat_entity: dict[tuple[str, int], int] = defaultdict(int)
    for chat_id, node_id, count in snap.mentions:
        if chat_id in kept_chats and node_id in snap.nodes:
            chat_entity[(chat_id, snap.primary(node_id))] += count
    totals: dict[int, int] = defaultdict(int)
    chats_per_entity: dict[int, set[str]] = defaultdict(set)
    for (chat_id, pid), count in chat_entity.items():
        totals[pid] += count
        chats_per_entity[pid].add(chat_id)

    kept_entities = {
        pid for pid, total in totals.items()
        if total >= f.min_mentions and (f.types is None or snap.nodes[pid]["type"] in f.types)
    }

    nodes: list[dict] = []
    for pid in sorted(kept_entities):
        n = snap.nodes[pid]
        fam = family_of(n["type"])
        nodes.append({
            "id": f"n:{pid}", "kind": "entity", "label": n["label"], "type": n["type"],
            "family": fam, "color": FAMILIES[fam]["color"], "val": node_size(totals[pid]),
            "url": n["url"], "summary": n["summary"], "mentions": totals[pid],
            "chats": len(chats_per_entity[pid]),
        })

    links: list[dict] = []
    # Relationships between kept entities, merged across aliases.
    merged: dict[tuple[int, int], dict] = {}
    for src, dst, relation, weight in snap.edges:
        if src not in snap.nodes or dst not in snap.nodes:
            continue
        a, b = snap.primary(src), snap.primary(dst)
        if a == b or a not in kept_entities or b not in kept_entities:
            continue
        m = merged.setdefault((a, b), {"relations": [], "weight": 0.0})
        if relation not in m["relations"]:
            m["relations"].append(relation)
        m["weight"] += weight
    for (a, b), m in merged.items():
        links.append({"source": f"n:{a}", "target": f"n:{b}", "kind": "relation",
                      "label": ", ".join(m["relations"]), "weight": round(m["weight"], 2)})

    if f.show_chats:
        used_chats = {cid for (cid, pid) in chat_entity if pid in kept_entities}
        for cid in sorted(used_chats):
            c = snap.chats[cid]
            n_entities = sum(1 for (ch, pid) in chat_entity if ch == cid and pid in kept_entities)
            nodes.append({
                "id": f"c:{cid}", "kind": "chat", "label": chat_label(c), "type": "chat",
                "family": "chat", "color": CHAT_COLOR, "val": node_size(n_entities) * 0.6,
                "url": c.get("url"), "source": c["source"], "summary": c.get("summary"),
            })
        for (cid, pid), count in sorted(chat_entity.items()):
            if pid in kept_entities:
                links.append({"source": f"c:{cid}", "target": f"n:{pid}", "kind": "mention",
                              "label": "", "weight": count})
        if f.show_similar and len(used_chats) > 1:
            from .similarity import similarity_links   # imports this module
            for s in similarity_links(snap, used_chats):
                why = s["shared"][:3] or s["via_related"][:3]
                note = ("shared: " if s["shared"] else "linked through: ") + ", ".join(why)
                links.append({"source": f"c:{s['a']}", "target": f"c:{s['b']}", "kind": "similar",
                              "label": f"{round(s['score'] * 100)}% similar · {note}", "weight": s["score"]})
    else:
        # Without chat nodes, link entities discussed in the same chats.
        related = {frozenset(k) for k in merged}
        by_chat: dict[str, list[int]] = defaultdict(list)
        for (cid, pid) in chat_entity:
            if pid in kept_entities:
                by_chat[cid].append(pid)
        shared: dict[frozenset, int] = defaultdict(int)
        for members in by_chat.values():
            members = sorted(set(members))
            for i, a in enumerate(members):
                for b in members[i + 1:]:
                    shared[frozenset((a, b))] += 1
        for pair, count in sorted(shared.items(), key=lambda kv: sorted(kv[0])):
            if pair in related:
                continue
            a, b = sorted(pair)
            links.append({"source": f"n:{a}", "target": f"n:{b}", "kind": "co",
                          "label": f"{count} shared chat{'s' if count > 1 else ''}", "weight": count})

    return {"nodes": nodes, "links": links}


def entity_detail(snap: Snapshot, node_id: int) -> dict | None:
    """Everything the detail panel shows for one entity (by any id in its alias group)."""
    if node_id not in snap.nodes:
        return None
    pid = snap.primary(node_id)
    group = {nid for nid in snap.nodes if snap.primary(nid) == pid}
    n = snap.nodes[pid]
    per_chat: dict[str, int] = defaultdict(int)
    for chat_id, nid, count in snap.mentions:
        if nid in group:
            per_chat[chat_id] += count
    chats = sorted((snap.chats[c] | {"mentions": k} for c, k in per_chat.items() if c in snap.chats),
                   key=lambda c: c["updated_at"], reverse=True)
    relations = []
    for src, dst, relation, weight in snap.edges:
        if src in group and snap.primary(dst) != pid:
            other = snap.nodes[snap.primary(dst)]
            relations.append({"direction": "out", "relation": relation, "label": other["label"],
                              "type": other["type"], "id": snap.primary(dst)})
        elif dst in group and snap.primary(src) != pid:
            other = snap.nodes[snap.primary(src)]
            relations.append({"direction": "in", "relation": relation, "label": other["label"],
                              "type": other["type"], "id": snap.primary(src)})
    return {"id": pid, "label": n["label"], "type": n["type"], "family": family_of(n["type"]),
            "url": n["url"], "summary": n["summary"], "aliases": snap.aliases_of(pid),
            "chats": chats, "relations": relations,
            "mentions": sum(per_chat.values())}


def chat_detail(snap: Snapshot, chat_id: str) -> dict | None:
    c = snap.chats.get(chat_id)
    if c is None:
        return None
    per_entity: dict[int, int] = defaultdict(int)
    for cid, nid, count in snap.mentions:
        if cid == chat_id and nid in snap.nodes:
            per_entity[snap.primary(nid)] += count
    entities = sorted(({"id": pid, "label": snap.nodes[pid]["label"], "type": snap.nodes[pid]["type"],
                        "mentions": k} for pid, k in per_entity.items()),
                      key=lambda e: (-e["mentions"], e["label"].casefold()))
    return c | {"label": chat_label(c), "entities": entities}


def entity_table(snap: Snapshot, graph: dict) -> list[dict]:
    """Rows for the table view of the entities currently shown."""
    rows = []
    for n in graph["nodes"]:
        if n["kind"] != "entity":
            continue
        rows.append({"id": n["id"], "Label": n["label"], "Type": n["type"], "Family": FAMILIES[n["family"]]["label"],
                     "Mentions": n["mentions"], "Chats": n["chats"], "URL": n["url"] or "",
                     "Summary": n["summary"] or ""})
    return sorted(rows, key=lambda r: (-r["Mentions"], r["Label"].casefold()))


# ------------------------------------------------------------------- links

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def chat_open_links(c: dict) -> list[dict]:
    """Ways to reopen a chat: in Claude Desktop (claude:// deep links) and on the claude.ai website.

    - claude.ai chats and web Code sessions: ``claude://claude.ai/<path>`` opens them in Desktop.
    - Local Claude Code sessions: ``claude://resume?session=<uuid>`` opens (importing if
      needed) the session in Desktop's Code tab. There's no web version of those.
    """
    from .repo import CHAT_URL_RE
    links = []
    url = c.get("url") or ""
    m = CHAT_URL_RE.match(url)
    if m:
        path = f"chat/{m.group('uuid')}" if m.group("uuid") else f"code/session_{m.group('session')}"
        links.append({"label": "Open in Claude Desktop", "url": f"claude://claude.ai/{path}", "kind": "desktop"})
        links.append({"label": "Open on claude.ai", "url": f"https://claude.ai/{path}", "kind": "web"})
    elif c.get("source") == "claude-code" and _UUID_RE.match(c.get("session_id") or ""):
        links.append({"label": "Open in Claude Desktop", "url": f"claude://resume?session={c['session_id']}",
                      "kind": "desktop"})
    return links


def references(snap: Snapshot, entity: dict | None = None, chat: dict | None = None) -> list[dict]:
    """External web links worth following from a node: its own URL, its neighbours' URLs and
    the claude.ai pages of its conversations. Each is {label, url, note}; de-duplicated."""
    out: list[dict] = []
    seen: set[str] = set()

    def add(label: str, url: str | None, note: str) -> None:
        if url and url.startswith(("https://", "http://")) and url not in seen:
            seen.add(url)
            out.append({"label": label, "url": url, "note": note})

    if entity:
        add(entity["label"], entity.get("url"), entity["type"])
        for r in entity["relations"]:
            add(r["label"], snap.nodes[r["id"]]["url"], f"{r['relation']} · {r['type']}")
        for c in entity["chats"]:
            for link in chat_open_links(c):
                if link["kind"] == "web":
                    add(chat_label(c), link["url"], "claude.ai conversation")
    if chat:
        for link in chat_open_links(chat):
            if link["kind"] == "web":
                add(chat_label(chat), link["url"], "this conversation on claude.ai")
        for e in chat["entities"]:
            add(e["label"], snap.nodes[e["id"]]["url"], e["type"])
    return out
