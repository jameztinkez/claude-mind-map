"""Chat-to-chat similarity from shared mentions.

Each chat is a weighted set of the entities it mentions (aliases collapsed to
their shown node):

* **Weight**: ``(1 + log(count)) * idf``. ``idf = log(1 + N / df)``, where N is
  the number of chats and df is the number of chats that mention the entity.
  An entity that only a few chats mention says more about them than one that
  every chat mentions.
* **Related entities**: a second, expanded vector also gives entities joined by
  a relationship to one the chat mentions a fraction (``RELATED``) of that
  entity's weight. So a chat about "OneLake" sits near one about "Fabric
  Lakehouse" when the map says they're related.
* **Score**: ``DIRECT`` x the cosine of the mentioned-entity vectors, plus the
  rest x the cosine of the expanded ones. It runs from 0 (nothing in common) to
  1 (the same entities, weighted the same). Entities both chats mention count
  most; connections through relationships only add to that.

Pure functions over a :class:`~mindmap.graphdata.Snapshot`, used by the app
and the MCP server alike.
"""

from __future__ import annotations

import math
from collections import defaultdict

from .graphdata import Snapshot, chat_label

RELATED = 0.35          # share of an entity's weight that its related entities get
DIRECT = 0.6            # share of the score from entities both chats mention
MIN_SCORE = 0.10        # below this, two chats aren't called similar


def _mentions(snap: Snapshot, chats: set[str] | None) -> dict[str, dict[int, int]]:
    out: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for cid, nid, count in snap.mentions:
        if nid in snap.nodes and cid in snap.chats and (chats is None or cid in chats):
            out[cid][snap.primary(nid)] += count
    return out


def _neighbours(snap: Snapshot) -> dict[int, set[int]]:
    nb: dict[int, set[int]] = defaultdict(set)
    for src, dst, _rel, _w in snap.edges:
        if src in snap.nodes and dst in snap.nodes:
            a, b = snap.primary(src), snap.primary(dst)
            if a != b:
                nb[a].add(b)
                nb[b].add(a)
    return nb


def chat_vectors(snap: Snapshot, chats: set[str] | None = None
                 ) -> tuple[dict[str, dict[int, float]], dict[str, dict[int, float]]]:
    """Per chat: the expanded vector (with related entities) and the mentioned-entity vector."""
    mentions = _mentions(snap, chats)
    n = max(len(mentions), 1)
    df: dict[int, int] = defaultdict(int)
    for ents in mentions.values():
        for pid in ents:
            df[pid] += 1
    nb = _neighbours(snap)
    vectors: dict[str, dict[int, float]] = {}
    direct: dict[str, dict[int, float]] = {}
    for cid, ents in mentions.items():
        vec: dict[int, float] = {}
        for pid, count in ents.items():
            vec[pid] = (1 + math.log(count)) * math.log(1 + n / df[pid])
        spread: dict[int, float] = defaultdict(float)
        for pid, w in vec.items():
            for other in nb.get(pid, ()):
                if other not in vec:
                    spread[other] = max(spread[other], RELATED * w)
        direct[cid] = dict(vec)
        vec.update(spread)
        vectors[cid] = vec
    return vectors, direct


def _cosine(a: dict[int, float], b: dict[int, float]) -> tuple[float, dict[int, float]]:
    if len(a) > len(b):
        a, b = b, a
    parts = {k: v * b[k] for k, v in a.items() if k in b}
    dot = sum(parts.values())
    if dot <= 0:
        return 0.0, {}
    norm = math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values()))
    return dot / norm, parts


def _score(vectors, direct, a: str, b: str) -> tuple[float, dict[int, float]]:
    d, _ = _cosine(direct[a], direct[b])
    e, parts = _cosine(vectors[a], vectors[b])
    return DIRECT * d + (1 - DIRECT) * e, parts


def _explain(snap: Snapshot, parts: dict[int, float], da, db) -> tuple[list[str], list[str]]:
    """Labels of entities both chats mention, then of those linked only through related entities."""
    ranked = sorted(parts, key=lambda k: (-parts[k], snap.nodes[k]["label"].casefold()))
    shared = [snap.nodes[k]["label"] for k in ranked if k in da and k in db]
    related = [snap.nodes[k]["label"] for k in ranked if not (k in da and k in db)]
    return shared, related


def similar_chats(snap: Snapshot, chat_id: str, limit: int = 5, min_score: float = MIN_SCORE,
                  chats: set[str] | None = None) -> list[dict]:
    """The chats most like ``chat_id``, best first."""
    vectors, direct = chat_vectors(snap, chats)
    me = vectors.get(chat_id)
    if not me:
        return []
    out = []
    for cid, vec in vectors.items():
        if cid == chat_id:
            continue
        score, parts = _score(vectors, direct, chat_id, cid)
        if score < min_score or not parts:
            continue
        shared, related = _explain(snap, parts, direct[chat_id], direct[cid])
        c = snap.chats[cid]
        out.append({"chat_id": cid, "title": chat_label(c), "score": round(score, 3),
                    "shared": shared, "via_related": related, "source": c["source"],
                    "started_at": c.get("started_at"), "summary": c.get("summary")})
    out.sort(key=lambda r: (-r["score"], r["title"].casefold()))
    return out[:limit]


def similarity_links(snap: Snapshot, chats: set[str], per_chat: int = 3,
                     min_score: float = MIN_SCORE) -> list[dict]:
    """Each chat's closest few chats as undirected pairs: ``{a, b, score, shared}``."""
    vectors, direct = chat_vectors(snap, chats)
    ids = sorted(vectors)
    best: dict[str, list[tuple[float, str]]] = defaultdict(list)
    scored: dict[tuple[str, str], tuple[float, dict[int, float]]] = {}
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            score, parts = _score(vectors, direct, a, b)
            if score >= min_score and parts:
                scored[(a, b)] = (score, parts)
                best[a].append((score, b))
                best[b].append((score, a))
    keep: set[tuple[str, str]] = set()
    for a, lst in best.items():
        for _s, b in sorted(lst, key=lambda t: (-t[0], t[1]))[:per_chat]:
            keep.add((a, b) if a < b else (b, a))
    out = []
    for a, b in sorted(keep):
        score, parts = scored[(a, b)]
        shared, related = _explain(snap, parts, direct[a], direct[b])
        out.append({"a": a, "b": b, "score": round(score, 3), "shared": shared, "via_related": related})
    return out
